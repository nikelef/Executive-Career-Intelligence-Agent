import asyncio
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app import vacancies
from app.cli import migrate, sqlite_backup
from app.config import Settings, SourceSpec
from app.db import engine_for, utcnow
from app.intelligence import career_candidates, ingest_item, validate_employer
from app.models import (
    Candidate,
    CandidateDocument,
    Discovery,
    Employer,
    Execution,
    Intelligence,
    Match,
    Observation,
    SearchRun,
    Source,
    SourceOnboarding,
    SourcePolicy,
    Vacancy,
    VacancyHistory,
)
from app.operations import record_application, store_alerts
from app.orchestration import acquire, enqueue, release, run_collection
from app.profile import Profile, delete_candidate, save_profile, store_document
from app.registry import import_registry, refresh_listing_selectors, registry_specs, save_source
from app.reporting import coverage, export_table, generate, local_day, source_rows
from app.vacancies import canonical, ingest, rescore
from app.verification import apply_verification, check, inspect_response
from collectors import http as safe_http
from collectors.base_collector import Posting
from collectors.http import PublicHTTP


def posting(**overrides):
    data = {
        "company": "Fixture Ship Management",
        "title": "Technical Director",
        "url": "https://careers.example.com/jobs/123",
        "requisition": "123",
        "location": "Athens",
        "description": "Marine technical management and fleet engineering. " * 7,
    }
    return Posting.model_validate(data | overrides)


def test_migration_and_registry(tmp_path):
    instance = engine_for(Settings(database_url=f"sqlite:///{(tmp_path / 'migration.db').as_posix()}"))
    migrate(instance)
    assert "vacancy_observations" in inspect(instance).get_table_names()
    assert "source_onboarding_attempts" in inspect(instance).get_table_names()
    specs, membership = registry_specs()
    assert len(specs) > 1200
    assert "ai_recruiter" in membership["mercor"]
    with Session(instance) as session, session.begin():
        restricted = next(s for s in specs if s.source_id == "seed-wherewework")
        previous = restricted.model_copy(
            update={
                "enabled": True,
                "access_policy": "approved_public",
                "allowed_hosts": ["www.wherewework.gr"],
                "options": {"website_research": {"kind": "directory"}},
            }
        )
        save_source(session, previous)
        session.flush()
        assert import_registry(session) == len(specs)
        assert import_registry(session) == len(specs)
        paused = session.get(Source, restricted.source_id)
        assert not paused.enabled and paused.settings["options"]["website_research"]
        assert session.get(SourcePolicy, paused.id).access == "restricted"
        assert session.get(SourcePolicy, paused.id).allowed_hosts == []
        assert session.get(Source, "seed-linkedin").enabled is False
        assert session.get(Source, "anthropic-board").operational_at is None
    target = tmp_path / "backup.db"
    sqlite_backup(instance, target)
    assert target.is_file()
    with pytest.raises(ValueError, match="new backup"):
        sqlite_backup(instance, target)
    instance.dispose()


async def test_withdrawn_approval_blocks_stale_collection_before_network(engine, session, source):
    session.get(SourcePolicy, source.source_id).access = "restricted"
    session.commit()

    def unexpected(request):
        pytest.fail("No network request is permitted after policy withdrawal")

    async with PublicHTTP(Settings(), engine, httpx.MockTransport(unexpected)) as client:
        with pytest.raises(safe_http.CollectionError, match="withdrawn") as error:
            await client.get(source.career_url, source)
    assert error.value.outcome == "access_prohibited"


def test_selector_refresh_preserves_local_policy_and_custom_options(session):
    spec = next(s for s in registry_specs()[0] if s.source_id == "seed-infinite-orbits")
    options = {k: v for k, v in spec.options.items() if not k.startswith("detail_")}
    options.update(title_selector="h3", custom="unchanged")
    previous = spec.model_copy(update={"options": options, "enabled": False, "access_policy": "pending"})
    stored = save_source(session, previous)
    session.flush()
    refresh_listing_selectors(stored, spec)
    assert not stored.enabled and session.get(SourcePolicy, spec.source_id).access == "pending"
    assert stored.settings["options"]["title_selector"] == "h3 a[href]"
    assert stored.settings["options"]["custom"] == "unchanged"
    assert stored.settings["options"]["detail_greek_location_only"]
    stored.operational_at = utcnow()
    refresh_listing_selectors(stored, spec)
    assert stored.operational_at is not None
    custom = {**options, "title_selector": "h3 .custom"}
    stored.settings = {**stored.settings, "options": custom}
    refresh_listing_selectors(stored, spec)
    assert stored.settings["options"] == custom


def test_source_validation(session):
    with pytest.raises(ValueError, match="explicit host"):
        save_source(
            session,
            SourceSpec(
                source_id="invalid", name="Invalid", enabled=True, access_policy="approved_public"
            ),
        )
    with pytest.raises(ValueError, match="HTTP"):
        SourceSpec(source_id="invalid", name="Invalid", career_url="file:///C:/Windows")


def test_dedup_and_distinct_requisitions(session, source):
    first, event = ingest(session, posting(), source, {})
    assert event == "new"
    same, event = ingest(session, posting(), source, {})
    assert same.id == first.id and event == "unchanged"
    assert (
        canonical("https://example.com/job?utm_source=x&gh_jid=2#top")
        == "https://example.com/job?gh_jid=2"
    )
    distinct, event = ingest(
        session, posting(requisition="456", url="https://careers.example.com/jobs/456"), source, {}
    )
    assert distinct.id != first.id and event == "new"
    third = SourceSpec(source_id="other", name="An independent recruiter", category="recruiter")
    save_source(session, third)
    duplicate, event = ingest(
        session, posting(requisition=None, url=first.source_url + "?utm_source=alert"), third, {}
    )
    assert duplicate.id == first.id and event == "duplicate_advertisement"
    assert len(session.scalars(select(Observation)).all()) == 3


def test_shared_form_does_not_merge_different_jobs(session, source):
    form = "https://careers.example.com/apply"
    one, _ = ingest(session, posting(requisition=None, application_url=form), source, {})
    two, event = ingest(
        session,
        posting(
            title="Design Lead",
            requisition=None,
            url="https://careers.example.com/jobs/99",
            application_url=form,
        ),
        source,
        {},
    )
    assert event == "new" and two.id != one.id
    assert canonical("https://ergazomenos.gr/el/job/33/first") == canonical(
        "https://ergazomenos.gr/job/33/new"
    )
    assert canonical("https://ergazomenos.gr/job/4/a") != canonical("https://ergazomenos.gr/job/5/a")


def test_greek_application_is_specific_to_careernet_ad(session, source):
    url = "https://www.careernet.gr/aggelia/301/technical-director"
    job, _ = ingest(session, posting(url=url, requisition=None), source, {})
    for href, expected in (
        ("/apply/applyexternal/301?", "verified_active"),
        ("/apply/applyexternal/302?", "employer_listed"),
        ("https://elsewhere.invalid/apply/applyexternal/301", "employer_listed"),
        ("/login", "employer_listed"),
    ):
        page = httpx.Response(
            200,
            request=httpx.Request("GET", url),
            text=f'<h1>Technical Director</h1><a href="{href}">Αίτηση μέσω εξωτερικής πλατφόρμας</a>',
        )
        assert inspect_response(job, page)[0] == expected


@pytest.mark.parametrize("maritime_first", [False, True])
def test_careernet_boards_keep_the_date_and_prefer_the_maritime_copy(session, maritime_first):
    general = SourceSpec(source_id="seed-careernet-gr", name="CareerNet", category="recruiter")
    maritime = SourceSpec(
        source_id="marine-careernet-jobs",
        name="Marine CareerNet",
        category="recruiter",
        sector="maritime",
    )
    save_source(session, general)
    save_source(session, maritime)
    published = datetime(2026, 12, 13, 22)
    dated = posting(
        url="https://www.careernet.gr/aggelia/100/director",
        requisition=None,
        location="Αθήνα",
        published_at=published,
    )
    undated = posting(url="https://marine.careernet.gr/job/100/director", requisition=None)
    copies = [(dated, general), (undated, maritime)]
    if maritime_first:
        copies.reverse()
    first, _ = ingest(session, *copies[0], {})
    second, _ = ingest(session, *copies[1], {})
    distinct, event = ingest(
        session,
        posting(url="https://marine.careernet.gr/job/101/director", requisition=None),
        maritime,
        {},
    )
    assert first.id == second.id and second.industry == "maritime"
    assert second.source_url == undated.url
    assert second.published_at == published
    assert distinct.id != first.id and event == "new"
    assert distinct.published_at is None
    assert len(session.scalars(select(Observation).where(Observation.vacancy_id == first.id)).all()) == 2
    second.published_at = None
    restored, _ = ingest(session, dated, general, {})
    assert restored.id == second.id and restored.published_at == published
    assert restored.source_url == undated.url


@pytest.fixture
def marine_ad(session):
    spec = SourceSpec(
        source_id="marine-careernet-jobs", name="Marine", category="recruiter", sector="maritime"
    )
    save_source(session, spec)
    prefix = "Lead the inspection group and supervise the coastal survey programme"
    full = posting(
        url="https://marine.careernet.gr/job/153/survey",
        requisition=None,
        published_at=datetime(2026, 3, 1),
        description=prefix + " using hydrographic instruments.",
    )
    card = full.model_copy(update={"description": prefix + "...", "evidence": {"listing_only": True}})
    return spec, full, card


def test_marine_card_saves_raw_observation_without_replacing_detail(session, marine_ad):
    spec, full, card = marine_ad
    profile = {"experience": [{"skills": ["hydrographic instruments"]}]}
    job, _ = ingest(session, full, spec, profile)
    before = job.match_score
    job.last_verified = utcnow()
    job.verification_status = "verified_active"
    updated, event = ingest(session, card, spec, profile)
    assert event == "unchanged" and updated.id == job.id and updated.match_score == before
    assert updated.description == full.description and updated.verification_status == "verified_active"
    observations = session.scalars(select(Observation).order_by(Observation.id)).all()
    assert [o.evidence["description"] for o in observations] == [full.description, card.description]
    edited = card.model_copy(update={"evidence": {"listing_only": False}})
    updated, event = ingest(session, edited, spec, profile)
    assert event == "updated" and updated.description == card.description
    assert not vacancies.restore_marine_details(session, profile)


@pytest.mark.parametrize(
    "changes",
    [
        {"published_at": datetime(2026, 4, 1)},
        {"location": "Patras"},
        {"title": "Project Director"},
        {"description": "A new project with completely different duties and operational needs..."},
    ],
)
def test_changed_marine_card_does_not_inherit_details(session, marine_ad, changes):
    spec, full, card = marine_ad
    ingest(session, full, spec, {})
    changed = card.model_copy(update=changes)
    job, event = ingest(session, changed, spec, {})
    assert event == ("reposted" if "published_at" in changes else "updated")
    assert job.description == changed.description
    assert not vacancies.restore_marine_details(session, {})


def test_recover_marine_description_from_legacy_observation_once(session, marine_ad):
    spec, full, card = marine_ad
    profile = {"experience": [{"skills": ["hydrographic instruments"]}]}
    job, _ = ingest(session, full, spec, profile)
    full_score = job.match_score
    ingest(session, card.model_copy(update={"evidence": {}}), spec, profile)
    assert job.description == card.description and job.match_score < full_score
    snapshot = (job.first_seen, job.last_seen, job.published_at, job.last_verified, job.status)
    assert vacancies.restore_marine_details(session, profile) == {job.id}
    assert job.description == full.description and job.match_score == full_score
    assert snapshot == (job.first_seen, job.last_seen, job.published_at, job.last_verified, job.status)
    assert not vacancies.restore_marine_details(session, profile)
    assert len(session.scalars(select(Observation)).all()) == 2
    event = session.scalars(select(VacancyHistory).filter_by(event="description_restored")).one()
    assert (
        session.get(Observation, event.changes["observation_id"]).evidence["description"]
        == full.description
    )


def test_careernet_reconciliation_preserves_the_tracked_vacancy_and_observations(session, monkeypatch):
    mirror = SourceSpec(source_id="seed-careernet-gr", name="CareerNet", category="recruiter")
    original = SourceSpec(
        source_id="marine-careernet-jobs",
        name="Marine CareerNet",
        category="recruiter",
        sector="maritime",
    )
    save_source(session, mirror)
    save_source(session, original)
    with monkeypatch.context() as legacy:
        legacy.setattr(vacancies, "careernet_ad_id", lambda _: None)
        first, _ = ingest(
            session,
            posting(url="https://marine.careernet.gr/job/100/director", requisition=None),
            original,
            {},
        )
        tracked, _ = ingest(
            session,
            posting(
                url="https://www.careernet.gr/aggelia/100/director", requisition=None, location="Αθήνα"
            ),
            mirror,
            {},
        )
    record_application(session, tracked.id, "interested", "Kept on the original vacancy")

    assert vacancies.reconcile_careernet_vacancies(session) == 1
    assert vacancies.reconcile_careernet_vacancies(session) == 0
    assert first.status == "superseded" and tracked.application_status == "interested"
    assert (
        len(session.scalars(select(Observation).where(Observation.vacancy_id == tracked.id)).all()) == 2
    )


def test_position_panel_ids_do_not_duplicate_employer_codes(session, source):
    source = source.model_copy(update={"source_id": "messaritis-renewables-careers"})
    save_source(session, source)
    title = "Example position (Κωδικός θέσης: XY1)"
    base = "https://careers.example.com/jobs"
    ids = []
    for token in ("#acceluid123ab", "#acceluid456cd"):
        job, _ = ingest(
            session,
            posting(title=title, requisition=token, url=base + token + ":~:text=Example"),
            source,
            {},
        )
        ids.append(job.id)
    assert ids[0] != ids[1]
    assert vacancies.reconcile_position_panels(session) == 1
    assert vacancies.reconcile_position_panels(session) == 0
    job, event = ingest(
        session, posting(title=title, requisition="XY1", url=base + "#:~:text=Example"), source, {}
    )
    assert job.id == ids[0] and event != "new"
    assert session.get(Vacancy, ids[1]).status == "superseded"
    assert len(session.scalars(select(Observation).where(Observation.vacancy_id == job.id)).all()) == 3


def test_same_employer_board_url_tracks_a_corrected_company(session, source):
    first, _ = ingest(session, posting(), source, {})
    original_employer = first.employer_id
    corrected, event = ingest(session, posting(company="Fixture Subsidiary"), source, {})

    assert corrected.id == first.id and event == "updated"
    assert corrected.company_name == "Fixture Subsidiary"
    assert corrected.employer_id != original_employer


def test_vacancy_update_and_reopen(session, source):
    first, _ = ingest(session, posting(), source, {})
    update, event = ingest(
        session, posting(description="Expanded commissioning requirements"), source, {}
    )
    assert update.id == first.id and event == "updated"
    response = httpx.Response(
        200, text="<h1>This job is closed</h1>", request=httpx.Request("GET", first.source_url)
    )
    status, evidence = inspect_response(first, response)
    assert status == "expired"
    from app.models import Verification

    history = apply_verification(
        first, Verification(vacancy_id=first.id, status=status, evidence=evidence, url=first.source_url)
    )
    assert history.event == "expired"
    reopened, event = ingest(
        session, posting(description="Expanded commissioning requirements"), source, {}
    )
    assert reopened.id == first.id and event == "reopened"
    assert reopened.status == "active"
    assert {row.event for row in session.scalars(select(VacancyHistory))} == {
        "new",
        "updated",
        "reopened",
    }
    assert rescore(session, {"experience": []}) == 1


def test_unchanged_listing_expires_at_its_published_deadline(session, source, monkeypatch):
    observed = utcnow()
    deadline = observed + timedelta(hours=1)
    advert = posting(closing_at=deadline)
    vacancy, event = ingest(session, advert, source, {})
    assert event == "new" and vacancy.status == "active"

    monkeypatch.setattr(vacancies, "utcnow", lambda: deadline + timedelta(seconds=1))
    vacancy, event = ingest(session, advert, source, {})
    assert event == "expired"
    assert vacancy.status == vacancy.verification_status == "expired"

    _, event = ingest(session, advert, source, {})
    assert event == "unchanged"
    _, event = ingest(session, posting(closing_at=deadline + timedelta(days=1)), source, {})
    assert event == "reopened"


@pytest.mark.parametrize(
    ("http_status", "html", "expected"),
    [
        (200, "<h1>Technical Director</h1><a href='/jobs/123/apply'>Apply now</a>", "verified_active"),
        (200, "<h1>Technical Director</h1><p>Job listed</p>", "employer_listed"),
        (200, "<h1>All careers</h1><a href='/careers'>Apply now</a>", "verification_pending"),
        (200, "<h1>Technical Director</h1><p>Sign in to apply</p>", "requires_authentication"),
        (200, "<h1>The vacancy is no longer available</h1>", "expired"),
        (404, "", "verification_pending"),
        (410, "", "withdrawn"),
        (401, "", "requires_authentication"),
        (403, "", "temporarily_inaccessible"),
        (503, "", "temporarily_inaccessible"),
    ],
)
def test_verification_states(session, source, http_status, html, expected):
    vacancy, _ = ingest(session, posting(), source, {})
    status, _ = inspect_response(
        vacancy, httpx.Response(http_status, text=html, request=httpx.Request("GET", vacancy.source_url))
    )
    assert status == expected
    assert vacancy.status == "active"


def test_smartcv_requires_same_job_url_heading_and_breadcrumb(session, source):
    url = "https://apply.smartcv.co/example/job/abc123"
    vacancy, _ = ingest(session, posting(url=url), source, {})
    html = (
        "<title>Technical Director - Example</title>"
        '<a class="breadcrumb-item active">Technical Director</a>'
        '<h3 class="mb-0">Technical Director</h3>'
    )
    link = '<a href="/example/apply/abc123">Apply for this job</a>'

    def status(page, destination=url):
        response = httpx.Response(200, text=page, request=httpx.Request("GET", destination))
        return inspect_response(vacancy, response)[0]

    assert status(html) == "employer_listed"
    assert status(html + link) == "verified_active"
    assert status(html + link.replace("Apply for this job", "Αίτηση")) == "verified_active"
    assert status(html + link.replace("abc123", "abc456")) == "employer_listed"
    assert status(html + link.replace("/example/", "/another/")) == "employer_listed"
    assert (
        status(html + link.replace("/example/", "https://other.invalid/example/")) == "employer_listed"
    )
    assert status(html + link, url.replace("abc123", "different")) == "verification_pending"
    assert status(html + link, "https://apply.smartcv.co/example/") == "verification_pending"
    assert status(html.replace("Technical Director -", "General Manager -")) == "verification_pending"
    assert status(html.replace("breadcrumb-item active", "breadcrumb-item")) == "verification_pending"
    assert status(html.replace("mb-0", "job-card")) == "verification_pending"
    assert status(html + link + "Applications are closed") == "expired"


def test_workable_page_metadata_verifies_the_publisher_job_identity(session, source):
    url = "https://apply.workable.com/employer/j/784F3"
    vacancy, _ = ingest(session, posting(url=url, requisition="784F3"), source, {})
    html = (
        f'<meta property="og:url" content="{url}">'
        '<meta property="og:title" content="Technical Director - Employer">'
        '<meta property="og:description" content="Direct fleet operations and project delivery.">'
    )
    assert (
        inspect_response(vacancy, httpx.Response(200, text=html, request=httpx.Request("GET", url)))[0]
        == "employer_listed"
    )
    assert (
        inspect_response(
            vacancy,
            httpx.Response(
                200, text=html, request=httpx.Request("GET", "https://apply.workable.com/employer/")
            ),
        )[0]
        == "verification_pending"
    )


async def test_temporary_failure_and_closed_by_date(session, source):
    vacancy, _ = ingest(session, posting(), source, {})
    async with PublicHTTP(
        Settings(http_retries=1), transport=httpx.MockTransport(lambda request: httpx.Response(503))
    ) as client:
        record = await check(client, vacancy, source)
        assert record.status == "temporarily_inaccessible"
        assert apply_verification(vacancy, record) is None
        vacancy.closing_at = utcnow() - timedelta(days=1)
        assert (await check(client, vacancy, source)).status == "expired"
    assert vacancy.status == "active"


@pytest.mark.parametrize(
    ("category", "application", "expected"),
    [
        ("recruiter", "<a href='/jobs/123/apply'>Apply now</a>", "verified_active"),
        ("recruiter", "", "recruiter_listed"),
        ("job_board", "<a href='/jobs/123/apply'>Apply now</a>", "indexed_only"),
    ],
)
async def test_job_verification_respects_publisher_authority(
    session, source, monkeypatch, category, application, expected
):
    async def public_address(host, port):
        return "93.184.215.14"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=f"<h1>Technical Director</h1>{application}")

    monkeypatch.setattr(safe_http, "public_address", public_address)
    vacancy, _ = ingest(session, posting(), source, {})
    spec = source.model_copy(update={"category": category})
    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handler)) as client:
        result = await check(client, vacancy, spec)
    assert result.status == expected


def test_exclusive_lease(engine):
    assert acquire(engine, "test", "worker-a") is True
    assert acquire(engine, "test", "worker-b") is False
    release(engine, "test", "worker-b")
    assert acquire(engine, "test", "worker-b") is False
    release(engine, "test", "worker-a")
    assert acquire(engine, "test", "worker-b") is True


async def test_collection_pipeline_and_reports(engine, session, source, monkeypatch):
    async def address(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 123,
                        "title": "Technical Director",
                        "absolute_url": "https://careers.example.com/jobs/123",
                        "location": {"name": "Athens"},
                        "first_published": utcnow().isoformat(),
                        "content": "<p>Fleet engineering</p>",
                    },
                    {
                        "id": 456,
                        "title": "Programme Director",
                        "absolute_url": "https://careers.example.com/jobs/456",
                        "location": {"name": "London"},
                    },
                ]
            },
        )

    new_source = SourceSpec(source_id="never-searched", name="Never searched", enabled=True)
    save_source(session, new_source)
    session.commit()
    run = enqueue(session, due_only=True, source_id=source.source_id)
    session.commit()

    def factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(handler))

    first, second = await asyncio.gather(
        run_collection(engine, Settings(), run.id, client_factory=factory),
        run_collection(engine, Settings(), run.id, client_factory=factory),
    )
    assert {first, second} == {run.id, None}
    session.expire_all()
    execution = session.scalar(select(Execution).filter_by(run_id=run.id))
    assert execution.outcome == "successful_with_vacancies"
    assert execution.inserted == 1
    assert execution.discovered == 1
    assert execution.stats["postings_fetched"] == 2
    assert execution.stats["postings_outside_scope"] == 1
    sources = {row["id"]: row for row in source_rows(session)}
    assert sources[source.source_id]["postings_fetched"] == 2
    assert sources[source.source_id]["postings_outside_scope"] == 1
    assert sources[source.source_id]["greece_based_vacancies"] == 1
    assert sources["never-searched"]["postings_fetched"] is None
    assert session.get(Source, source.source_id).operational_at
    start, end, _ = local_day("Europe/Athens")
    audit = coverage(session, start, end)
    assert audit["coverage_due_pct"] == 100
    assert audit["coverage_enabled_pct"] == 50
    assert audit["not_attempted_total"] == 1
    report = generate(session, "Europe/Athens")
    assert "Technical Director" in report.markdown
    assert "Programme Director" not in report.markdown
    assert "Detailed source coverage audit" in report.markdown
    assert "<h1>" in report.html
    assert "'=SUM" in export_table([{"column": "=SUM(A1:A5)"}], "csv").decode("utf-8-sig")
    assert export_table([{"column": "ok"}], "xlsx").startswith(b"PK")


def test_source_location_change_withdraws_vacancy_from_greece_scope(session, source):
    from app.main import vacancy_query

    published = utcnow()
    original, event = ingest(session, posting(published_at=published), source, {})
    assert event == "new"
    moved, event = ingest(session, posting(location="London", country="GB"), source, {})
    assert moved.id == original.id and event == "updated"
    assert session.execute(vacancy_query()).all() == []
    returned, event = ingest(session, posting(published_at=published), source, {})
    assert returned.id == original.id and event == "updated"
    assert len(session.execute(vacancy_query()).all()) == 1


def test_publisher_coverage_separates_supporting_sources_and_shared_routes(session, source):
    source = source.model_copy(update={"country": "GR"})
    save_source(session, source)
    for source_id, category, enabled in (
        ("pending-gr", "maritime_employer", False),
        ("shared-gr", "recruiter", False),
        ("directory-gr", "maritime_directory", True),
        ("vendor", "ats_provider", False),
        ("international", "job_board", True),
    ):
        save_source(
            session,
            SourceSpec(
                source_id=source_id,
                name=source_id,
                category=category,
                country="GR" if source_id.endswith("-gr") else None,
                enabled=enabled,
            ),
        )
    session.flush()
    session.add(
        SourceOnboarding(
            source_id="shared-gr",
            status="shared_feed",
            reason="Uses the employer board",
            shared_source_id=source.source_id,
        )
    )
    run = enqueue(session)
    for source_id in (source.source_id, "directory-gr"):
        session.add(
            Execution(
                run_id=run.id,
                source_id=source_id,
                outcome="successful_with_no_vacancies",
                finished_at=utcnow(),
            )
        )
    session.flush()

    start, end, _ = local_day("Europe/Athens")
    audit = coverage(session, start, end)
    assert audit["successful"] == 2
    publishers = audit["vacancy_publisher_coverage"]
    assert publishers["all"] == {
        "registered": 3,
        "enabled": 2,
        "completed": 1,
        "reliability_pct": 50.0,
        "operational": 0,
        "operational_pct": 0.0,
        "indexed_operational": 0,
        "failed_after_success": 0,
        "outside_daily_search": 1,
        "coverage_pct": 33.33,
    }
    assert publishers["greece"]["registered"] == 2
    assert publishers["greece"]["completed"] == 1
    assert publishers["directories"] == publishers["ats_vendors"] == publishers["shared_entries"] == 1
    assert publishers["target"] == publishers["remaining"] == 2
    assert publishers["goals"]["greece"]["minimum_new"] == 1
    assert publishers["goals"]["greece"]["registrations_needed"] == 18
    assert sum(publishers["outside_by_status"].values()) == 1
    stored = session.get(Source, source.source_id)
    stored.operational_at = utcnow() - timedelta(days=1)
    stored.verification_status = "validated"
    prior = coverage(session, start, end)["vacancy_publisher_coverage"]
    assert prior["all"]["operational"] == 1 and prior["remaining"] == 1
    stored.last_failure = utcnow()
    failed = coverage(session, start, end)["vacancy_publisher_coverage"]
    assert failed["all"]["operational"] == 0 and failed["all"]["completed"] == 1
    shared = next(row for row in source_rows(session) if row["id"] == "shared-gr")
    assert shared["audit_status"] == "separately_configured_feed"
    assert shared["related_feed_ids"] == [source.source_id]
    for outcome, expected in (("temporarily_unavailable", 1), ("successful_with_vacancies", 0)):
        session.add(
            Execution(
                run_id=enqueue(session).id,
                source_id=source.source_id,
                outcome=outcome,
                finished_at=utcnow(),
            )
        )
        session.flush()
        greece = coverage(session, start, end)["vacancy_publisher_coverage"]["greece"]
        assert greece["completed"] == 1
        assert greece["failed_after_success"] == expected


def test_publisher_issue_keeps_history_after_recovery(session, source):
    from app.main import onboarding_queue, run_issues

    save_source(session, source)
    session.flush()
    current = session.get(Source, source.source_id)
    current.last_failure = utcnow()
    current.circuit_until = utcnow() + timedelta(hours=1)
    session.add(
        SourceOnboarding(source_id=current.id, status="daily_operational", reason="Earlier success")
    )
    run = enqueue(session)
    session.add(
        Execution(
            run_id=run.id,
            source_id=current.id,
            outcome="temporarily_unavailable",
            finished_at=current.last_failure,
        )
    )
    session.flush()
    assert onboarding_queue(session)[0]["status"] == "daily_failed"
    assert not run_issues(session, run.id)[0]["can_retry"]
    current.circuit_until = None
    assert run_issues(session, run.id)[0]["can_retry"]
    current.operational_at = current.last_failure + timedelta(seconds=1)
    current.verification_status = "validated"
    assert onboarding_queue(session)[0]["status"] == "daily_operational"
    issue = run_issues(session, run.id)[0]
    assert issue["outcome"] == "temporarily_unavailable" and issue["operational_now"]
    assert not issue["can_retry"]


def test_excluded_regional_source_stays_out_of_search_and_coverage(session, source):
    excluded = source.model_copy(update={"source_id": "xt-group-shore", "name": "Regional board"})
    save_source(session, excluded)
    old_run = SearchRun(selected=[excluded.source_id], scope={}, status="completed")
    session.add(old_run)
    session.flush()
    session.add(
        Execution(
            run_id=old_run.id,
            source_id=excluded.source_id,
            outcome="successful_with_no_vacancies",
            finished_at=utcnow(),
        )
    )
    session.flush()

    assert enqueue(session, full_registry=True).selected == [source.source_id]
    assert enqueue(session, source_id=excluded.source_id).selected == []
    start, end, _ = local_day("Europe/Athens")
    assert coverage(session, start, end)["vacancy_publisher_coverage"]["all"]["completed"] == 0
    assert [row["id"] for row in source_rows(session)] == [source.source_id]
    assert session.get(Source, excluded.source_id).enabled


def test_shipping_directory_verifies_only_complete_greek_member_evidence(session):
    spec = SourceSpec(
        source_id="seed-intercargo",
        name="Member directory",
        adapter="directory",
        sector="maritime",
        options={"verify_greek_shipping_members": True},
    )
    save_source(session, spec)
    correct = {
        "name": "Sample Ship Management",
        "url": "https://directory.example.com/members",
        "listed_url": "https://shipping.example.com/",
        "country": "GR",
        "evidence": "101 Example Street, Piraeus, Greece",
    }
    assert ingest_item(session, spec, correct) == 1
    assert ingest_item(session, spec, correct, complete=True) == 0
    ingest_item(
        session,
        spec,
        {**correct, "name": "Foreign Member", "evidence": "Example, Cyprus"},
        complete=True,
    )
    company = session.scalar(select(Employer).where(Employer.name == correct["name"]))
    other = session.scalar(select(Employer).where(Employer.name == "Foreign Member"))
    assert company.country == "GR" and company.validated_at and company.website == correct["listed_url"]
    assert other.validated_at is None
    assert (
        session.scalar(select(Discovery).where(Discovery.employer_id == company.id)).status == "reviewed"
    )


def test_undated_window_never_restarts_after_rediscovery(session, source, monkeypatch):
    from app import reporting
    from app.main import vacancy_query

    original = posting()
    job, _ = ingest(session, original, source, {})
    session.flush()
    first = job.first_seen
    now = first + timedelta(hours=72) - timedelta(microseconds=1)
    monkeypatch.setattr(reporting, "utcnow", lambda: now)
    monkeypatch.setattr(vacancies, "utcnow", lambda: now)

    def visible(days=3):
        return list(session.scalars(vacancy_query(undated=True, days=days)))

    assert visible() == [job]
    assert reporting.summary(session, "Europe/Athens")["undated_matches"] == 1
    now = first + timedelta(hours=72)
    assert visible() == []
    now += timedelta(days=1)
    repeated, event = ingest(session, original, source, {})
    assert repeated is job and event == "unchanged" and job.last_seen == now
    assert visible(7) == []
    edited = original.model_copy(update={"description": "Updated duties. " + original.description})
    assert ingest(session, edited, source, {})[0] is job
    job.verification_status = "verified_active"
    job.last_verified = now
    session.flush()
    assert job.first_seen == first and job.status == "active"
    assert visible(30) == []
    assert reporting.summary(session, "Europe/Athens")["undated_matches"] == 0

    # A different opening with the same title gets its own discovery window.
    new, _ = ingest(
        session, posting(requisition="456", url="https://careers.example.com/jobs/456"), source, {}
    )
    assert new is not job and new.first_seen == now and visible() == [new]
    dated, _ = ingest(session, edited.model_copy(update={"published_at": now}), source, {})
    assert dated is job and visible() == [new]
    assert list(session.scalars(vacancy_query())) == [job]


def test_vacancy_window_requires_recent_publication_and_active_evidence(session, source):
    from app.main import vacancy_query

    now = utcnow()
    fixtures = {
        "recent": (now - timedelta(days=2), None),
        "old": (now - timedelta(days=4), None),
        "undated": (None, None),
        "closed": (now - timedelta(days=1), now - timedelta(hours=1)),
    }
    for label, (published, closing) in fixtures.items():
        ingest(
            session,
            posting(
                title=f"Technical Director {label}",
                requisition=label,
                url=f"https://careers.example.com/jobs/{label}",
                published_at=published,
                closing_at=closing,
            ),
            source,
            {},
        )
    assert [row.Vacancy.requisition_id for row in session.execute(vacancy_query())] == ["recent"]
    undated = vacancy_query(undated=True, days=7)
    assert [row.Vacancy.requisition_id for row in session.execute(undated)] == ["undated"]
    report = generate(session, "Europe/Athens")
    assert "Investigate" in report.markdown
    assert "Technical Director recent" in report.markdown
    assert "seven-day view in Opportunities contains 2 active matches" in report.markdown
    for label in ("old", "undated", "closed"):
        assert f"Technical Director {label}" not in report.markdown

    run = enqueue(session)
    session.add(
        Execution(
            run_id=run.id,
            source_id=source.source_id,
            outcome="successful_with_no_vacancies",
            finished_at=utcnow(),
        )
    )
    assert session.execute(vacancy_query()).all() == []
    assert session.execute(undated).all() == []
    assert session.scalar(select(Vacancy).where(Vacancy.requisition_id == "recent")).status == "active"


async def test_full_registry_run_audits_source_that_cannot_be_searched(
    engine, session, source, monkeypatch
):
    async def address(host, port):
        assert host == "careers.example.com"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)
    save_source(session, SourceSpec(source_id="seed-unreviewed", name="Unreviewed source"))
    session.commit()
    run = enqueue(session, full_registry=True, mode="daily_registry")
    session.commit()

    def factory(settings, database):
        return PublicHTTP(
            settings,
            database,
            httpx.MockTransport(
                lambda request: (
                    httpx.Response(404)
                    if request.url.path == "/robots.txt"
                    else httpx.Response(200, json={"jobs": []})
                )
            ),
        )

    assert await run_collection(engine, Settings(), run.id, client_factory=factory) == run.id
    outcomes = {
        r.source_id: r for r in session.scalars(select(Execution).where(Execution.run_id == run.id))
    }
    assert outcomes["seed-unreviewed"].outcome == "not_attempted"
    assert outcomes[source.source_id].outcome == "successful_with_no_vacancies"
    assert session.get(Source, "seed-unreviewed").last_attempt is None
    start, end, _ = local_day("Europe/Athens")
    audit = coverage(session, start, end)
    assert audit["attempted"] == 1
    assert audit["coverage_registry_pct"] == 50
    assert enqueue(session, retry_run=run.id).selected == []


async def test_rate_limited_collection_persists_publisher_retry_after(
    engine, session, source, monkeypatch
):
    async def address(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)
    run = enqueue(session, full_registry=True)
    session.commit()

    def factory(settings, database):
        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(429, headers={"Retry-After": "3600"})

        return PublicHTTP(settings, database, httpx.MockTransport(respond))

    before = utcnow()
    await run_collection(engine, Settings(), run.id, client_factory=factory)
    session.expire_all()
    stored = session.get(Source, source.source_id)
    assert stored.circuit_until >= before + timedelta(hours=1)
    assert stored.next_due == stored.circuit_until
    retry = enqueue(session, retry_run=run.id)
    session.commit()
    await run_collection(engine, Settings(), retry.id, client_factory=factory)
    outcome = session.scalar(select(Execution).filter_by(run_id=retry.id))
    assert outcome.error == "Circuit breaker cooling down"


async def test_collection_fills_free_worker_slots_without_waiting_for_a_slow_source(
    engine, session, monkeypatch
):
    from app import orchestration

    for source_id, priority in (("slow", 100), ("first-fast", 80), ("second-fast", 60)):
        save_source(
            session, SourceSpec(source_id=source_id, name=source_id, enabled=True, priority=priority)
        )
    run = enqueue(session)
    session.commit()
    release_slow = asyncio.Event()
    later_source_started = asyncio.Event()

    async def simulate_collection(engine, client, run_id, source_id):
        if source_id == "slow":
            await release_slow.wait()
        if source_id == "second-fast":
            later_source_started.set()
        return True

    monkeypatch.setattr(orchestration, "collect_one", simulate_collection)
    task = asyncio.create_task(run_collection(engine, Settings(http_concurrency=2), run.id))
    try:
        await asyncio.wait_for(later_source_started.wait(), timeout=5)
        assert not task.done()
    finally:
        release_slow.set()
        await task


async def test_idle_worker_does_not_search_or_retry_when_reporting_day_changes(
    engine, session, source, monkeypatch
):
    from app import operations
    from app.orchestration import RETRY_DELAY

    now = datetime(2026, 1, 1, 21, 50)
    past = enqueue(session, full_registry=True, mode="daily_registry")
    past.created_at = now
    past.finished_at = now
    past.status = "completed"
    session.get(Source, source.source_id).next_due = now + RETRY_DELAY
    session.add(
        Execution(
            run_id=past.id,
            source_id=source.source_id,
            outcome="temporarily_unavailable",
            started_at=now,
            finished_at=now,
        )
    )
    past_id = past.id
    session.commit()

    def unexpected(*args, **kwargs):
        pytest.fail("An idle worker must only inspect the local queue")

    monkeypatch.setattr(operations, "utcnow", lambda: now)
    for action in (
        "acquire",
        "run_collection",
        "reverify",
        "review_shortlist",
        "alert_priority",
        "generate",
    ):
        monkeypatch.setattr(operations, action, unexpected)
    settings = Settings(notification_enabled=True, local_evidence_model="fixture")
    await operations.tick(engine, settings)
    now += timedelta(days=1, minutes=30)
    await operations.tick(engine, settings)
    assert session.scalars(select(SearchRun.id)).all() == [past_id]


async def test_worker_processes_search_now_and_retires_old_automatic_jobs(
    engine, session, source, monkeypatch
):
    from app import operations
    from app.main import search_now

    legacy = enqueue(session, full_registry=True, mode="daily_registry")
    retry = enqueue(session, source_ids={source.source_id}, mode="daily_registry_retry")
    retry.status = "running"
    session.add(Execution(run_id=retry.id, source_id=source.source_id, outcome="running"))
    legacy_id, retry_id = legacy.id, retry.id
    session.commit()

    search_id = search_now(session)["run_id"]
    assert search_id not in {legacy_id, retry_id}
    assert search_now(session)["run_id"] == search_id

    requests = []
    followups = []

    async def address(host, port):
        return "93.184.215.14"

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        assert request.url.path == "/jobs"
        return httpx.Response(200, json={"jobs": []})

    def factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(handler))

    async def process_request(database, settings):
        return await run_collection(database, settings, client_factory=factory)

    async def verify(database, settings):
        followups.append("verification")

    monkeypatch.setattr(safe_http, "public_address", address)
    monkeypatch.setattr(operations, "run_collection", process_request)
    monkeypatch.setattr(operations, "reverify", verify)

    settings = Settings(notification_enabled=False, local_evidence_model="")
    await operations.tick(engine, settings)
    await operations.tick(engine, settings)
    session.expire_all()

    assert requests == ["/robots.txt", "/jobs"]
    assert followups == ["verification"]
    assert session.get(SearchRun, search_id).status == "completed"
    assert session.get(SearchRun, search_id).selected == [source.source_id]
    assert session.get(SearchRun, search_id).scope["onboarding"]["registry_reviewed"] == 1
    assert session.get(SearchRun, legacy_id).status == "cancelled"
    assert session.get(SearchRun, retry_id).status == "cancelled"
    assert session.scalar(select(Execution).filter_by(run_id=retry_id)).outcome == "interrupted"
    assert session.scalar(select(Execution).filter_by(run_id=search_id)).outcome == (
        "successful_with_no_vacancies"
    )


def test_publisher_completion_uses_finish_time_across_midnight(session, source):
    start, end, _ = local_day("Europe/Athens", datetime(2026, 1, 2))
    run = enqueue(session, full_registry=True)
    session.add(
        Execution(
            run_id=run.id,
            source_id=source.source_id,
            outcome="successful_with_no_vacancies",
            started_at=start - timedelta(minutes=2),
            finished_at=start + timedelta(minutes=2),
        )
    )
    session.flush()
    assert coverage(session, start, end)["vacancy_publisher_coverage"]["all"]["completed"] == 1
    assert (
        coverage(session, start - timedelta(days=1), start)["vacancy_publisher_coverage"]["all"][
            "completed"
        ]
        == 0
    )


def test_registry_retires_helmepa_membership_queue(session):
    from app.models import SourcePolicy
    from app.reporting import visible_employer

    source = SourceSpec(
        source_id="helmepa-corporate-directory", name="HELMEPA", adapter="directory", enabled=True
    )
    save_source(session, source)
    ingest_item(
        session, source, {"name": "Directory-only Fixture", "url": "https://example.org/members"}
    )
    discovery = session.scalar(select(Discovery))
    import_registry(session)
    assert discovery.status == "ignored"
    assert not session.get(Source, source.source_id).enabled
    assert session.get(SourcePolicy, source.source_id).access == "manual"
    assert (
        session.scalar(select(Employer).where(Employer.id == discovery.employer_id, visible_employer()))
        is None
    )


def test_directory_and_intelligence_separate(session):
    directory = SourceSpec(
        source_id="directory", name="Directory", adapter="directory", sector="maritime"
    )
    news = SourceSpec(source_id="news", name="News", adapter="news_rss", sector="energy")
    save_source(session, directory)
    save_source(session, news)
    item = {
        "name": "Example Ship Management",
        "url": "https://example.org/members",
        "listed_url": "https://example.com",
        "country": "GR",
        "sector": "maritime",
    }
    assert ingest_item(session, directory, item) == 1
    assert ingest_item(session, directory, item) == 0
    assert (
        ingest_item(
            session,
            news,
            {
                "title": "Engineering contract award",
                "company": "News Example",
                "url": "https://example.org/news/1",
            },
        )
        == 1
    )
    record = session.scalar(select(Discovery))
    assert record.status == "pending"
    validate_employer(session, record.employer_id, "https://example.com", None, "GR", "maritime")
    assert record.status == "reviewed"
    assert session.scalar(select(Intelligence)).inference["potential_future_roles"] == []
    assert session.scalar(select(Vacancy)) is None
    assert career_candidates(
        '<a href="/careers">Careers</a><a href="/contact">Contact</a>', "https://example.com"
    ) == ["https://example.com/careers"]


def test_profile_application_and_email(engine, session, source):
    profile = Profile(
        headline="Engineering Director", location="Athens", confirmed_qualifications=["Fixture"]
    )
    save_profile(session, profile)
    item = store_document(session, "fixture.txt", b"Private CV", "cv")
    assert item.content == b"Private CV"
    for filename, data in [
        ("../fixture.txt", b"x"),
        ("fake.pdf", b"no signature"),
        ("bad.docx", b"not zip"),
    ]:
        with pytest.raises(ValueError):
            store_document(session, filename, data, "portfolio")
    job, _ = ingest(session, posting(), source, {})
    assert record_application(session, job.id, "interested", "notes").status == "interested"
    assert record_application(session, job.id, "applied", "").status == "applied"
    delete_candidate(session)
    session.commit()
    assert session.get(Candidate, 1) is None
    assert session.scalar(select(CandidateDocument)) is None
    assert session.get(Match, job.id) is None
    raw = Path("tests/fixtures/job-alert.eml.fixture").read_bytes()
    assert store_alerts(engine, [raw]) == (1, 1)
    assert store_alerts(engine, [raw]) == (1, 0)
    assert session.scalar(select(SearchRun)) is None
