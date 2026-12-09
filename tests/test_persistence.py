import asyncio
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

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

    original, event = ingest(session, posting(), source, {})
    assert event == "new"
    moved, event = ingest(session, posting(location="London", country="GB"), source, {})
    assert moved.id == original.id and event == "updated"
    assert session.execute(vacancy_query()).all() == []
    returned, event = ingest(session, posting(), source, {})
    assert returned.id == original.id and event == "updated"
    assert len(session.execute(vacancy_query()).all()) == 1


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
