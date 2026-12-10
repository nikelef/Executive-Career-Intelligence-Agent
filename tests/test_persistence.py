import asyncio
from datetime import timedelta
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
    Vacancy,
    VacancyHistory,
)
from app.operations import record_application, store_alerts
from app.orchestration import acquire, enqueue, release, run_collection
from app.profile import Profile, delete_candidate, save_profile, store_document
from app.registry import import_registry, registry_specs, save_source
from app.reporting import coverage, export_table, generate, local_day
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
        assert import_registry(session) == len(specs)
        assert import_registry(session) == len(specs)
        assert session.get(Source, "seed-linkedin").enabled is False
        assert session.get(Source, "anthropic-board").operational_at is None
    target = tmp_path / "backup.db"
    sqlite_backup(instance, target)
    assert target.is_file()
    with pytest.raises(ValueError, match="new backup"):
        sqlite_backup(instance, target)
    instance.dispose()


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


def test_careernet_boards_share_publisher_ids_and_keep_distinct_ads(session):
    general = SourceSpec(source_id="seed-careernet-gr", name="CareerNet", category="recruiter")
    maritime = SourceSpec(
        source_id="marine-careernet-jobs",
        name="Marine CareerNet",
        category="recruiter",
        sector="maritime",
    )
    save_source(session, general)
    save_source(session, maritime)
    first, _ = ingest(
        session,
        posting(url="https://www.careernet.gr/aggelia/100/director", requisition=None, location="Αθήνα"),
        general,
        {},
    )
    second, _ = ingest(
        session,
        posting(url="https://marine.careernet.gr/job/100/director", requisition=None),
        maritime,
        {},
    )
    distinct, event = ingest(
        session,
        posting(url="https://marine.careernet.gr/job/101/director", requisition=None),
        maritime,
        {},
    )
    assert first.id == second.id and second.industry == "maritime"
    assert distinct.id != first.id and event == "new"
    assert len(session.scalars(select(Observation).where(Observation.vacancy_id == first.id)).all()) == 2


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
            Execution(run_id=run.id, source_id=source_id, outcome="successful_with_no_vacancies")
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
        "outside_daily_search": 1,
        "coverage_pct": 33.33,
    }
    assert publishers["greece"]["registered"] == 2
    assert publishers["greece"]["completed"] == 1
    assert publishers["directories"] == publishers["ats_vendors"] == publishers["shared_entries"] == 1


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
    report = generate(session, "Europe/Athens")
    assert "Technical Director recent" in report.markdown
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


async def test_worker_starts_full_registry_search_every_24_hours(engine, session, source, monkeypatch):
    from app import operations
    from app.models import ScheduledAction

    now = utcnow()
    discovery_runs = []
    verification_runs = []
    monkeypatch.setattr(operations, "utcnow", lambda: now)

    async def finish_queued_run(engine, settings):
        with Session(engine) as db, db.begin():
            run = db.scalar(select(SearchRun).where(SearchRun.status == "queued"))
            if run:
                run.status = "completed"
                return run.id

    async def mock_verification(engine, settings):
        verification_runs.append(now)
        return 0

    async def record_discovery(engine, settings):
        discovery_runs.append(now)
        with Session(engine) as db, db.begin():
            db.merge(ScheduledAction(name=operations.DISCOVERY_ACTION, last_completed=now))

    monkeypatch.setattr(operations, "run_collection", finish_queued_run)
    monkeypatch.setattr(operations, "reverify", mock_verification)
    monkeypatch.setattr(operations, "discover_career_pages", record_discovery)
    settings = Settings(notification_enabled=False)
    await operations.tick(engine, settings)
    now += timedelta(hours=23)
    with Session(engine) as db, db.begin():
        enqueue(db, full_registry=True, mode="manual_registry")
    await operations.tick(engine, settings)
    assert len(discovery_runs) == 1
    now += timedelta(hours=1)
    await operations.tick(engine, settings)

    runs = session.scalars(select(SearchRun).order_by(SearchRun.id)).all()
    assert [r.scope["mode"] for r in runs] == ["daily_registry", "manual_registry", "daily_registry"]
    assert all(r.selected == [source.source_id] for r in runs)
    assert verification_runs == [now - timedelta(days=1), now - timedelta(hours=1), now]
    assert len(discovery_runs) == 2
    assert discovery_runs[1] - discovery_runs[0] == timedelta(days=1)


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
