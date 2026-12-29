"""Synthetic publisher evidence, with no external requests."""

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.advertisers import DIRECTORIES, catalogue, pending_advertiser
from app.config import Settings, SourceSpec
from app.db import utcnow
from app.models import (
    Discovery,
    Execution,
    Match,
    Observation,
    SearchRun,
    Source,
    SourceOnboarding,
    SourcePolicy,
    Verification,
)
from app.onboarding import pending_checks, record_advertisers, sync_registry
from app.orchestration import collect_one, enqueue, reverify
from app.performance import publisher_performance
from app.publisher_discovery import discovery_rows, named_company, platform, stage_lead
from app.registry import employer_for, registry_specs, save_source
from app.vacancies import ingest
from collectors.base_collector import Posting


def vacancy(session, spec, company="Example Marine Ltd", **overrides):
    fields = dict(
        company=company,
        title="Fleet director",
        url="https://careers.example.com/jobs/123",
        location="Athens",
        published_at=utcnow(),
    )
    job, _ = ingest(session, Posting(**(fields | overrides)), spec, {})
    session.flush()
    score = session.get(Match, job.id)
    score.criteria = {"profile_relevant": True}
    score.tier = "strong"
    session.flush()
    return job


def test_performance_credits_first_publisher_and_counts_unique_checks(session, source):
    second = source.model_copy(update={"name": "Example alternative", "source_id": "other"})
    save_source(session, second)
    job = vacancy(session, source)
    first = session.scalar(select(Observation))
    job.source_id = "other"
    job.status = "expired"
    # Both origins republished this role. The preferred source changed.
    for sid, ident in [("other", "copy"), (source.source_id, "revision")]:
        session.add(
            Observation(
                vacancy_id=job.id,
                source_id=sid,
                identity=ident,
                payload_hash=ident,
                evidence={},
                retrieved_at=first.retrieved_at,
                last_seen=first.last_seen,
            )
        )
    for sid, status, url in [
        (source.source_id, "verified_active", "https://careers.example.com/old"),
        (source.source_id, "expired", "https://careers.example.com/old"),
        (None, "expired", "https://careers.example.com/unattributable"),
        (None, "verified_active", job.source_url),
    ]:
        session.add(
            Verification(
                vacancy_id=job.id, url=url, status=status, evidence={"source_id": sid} if sid else {}
            )
        )
    session.add(
        Verification(
            vacancy_id=job.id,
            status="expired",
            url=job.source_url,
            evidence={"closing_date": "2026-03-19", "source_id": "other"},
        )
    )
    run = enqueue(session)
    now = utcnow()
    for outcome in (
        "not_attempted",
        "successful_with_no_vacancies",
        "temporarily_unavailable",
        "interrupted",
    ):
        session.add(
            Execution(
                run_id=run.id,
                source_id=source.source_id,
                outcome=outcome,
                started_at=now - timedelta(seconds=3),
                finished_at=now,
            )
        )
    session.flush()
    result = publisher_performance(session, 7)
    a, b = result["rows"]
    assert a["id"] == source.source_id and a["matches"] == a["new"] == a["strong"] == 1
    assert b["matches"] == b["new"] == 0 and b["reliability_pct"] is None
    assert a["distinct"] == b["distinct"] == result["distinct"] == 1
    assert a["overlap_pct"] == b["overlap_pct"] == 100
    assert a["checked"] == b["checked"] == 1 and a["verified"] == 0 and b["verified"] == 1
    assert a["attempts"] == 2 and a["reliability_pct"] == 50 and a["mean_seconds"] == 3
    assert a["last_outcome"] == "temporarily_unavailable"


def test_performance_uses_athens_midnight_across_dst(session, source):
    job = vacancy(session, source)
    obs = session.scalar(select(Observation))
    now = datetime(2026, 3, 31, 20)
    midnight = datetime(2026, 3, 24, 22)
    job.first_seen = obs.retrieved_at = midnight - timedelta(seconds=1)
    obs.last_seen = midnight
    result = publisher_performance(session, 7, now=now)
    assert result["from_date"] == "2026-03-25"
    assert result["rows"][0]["new"] == 0 and result["distinct"] == 1
    job.first_seen = obs.retrieved_at = midnight
    assert publisher_performance(session, 7, now=now)["rows"][0]["new"] == 1
    job.status = "superseded"
    assert publisher_performance(session, 30, now=now)["distinct"] == 0
    with pytest.raises(ValueError):
        publisher_performance(session, 14)


def test_discovery_uses_public_evidence_and_never_grants_access(session, source):
    spec = source.model_copy(update={"category": "job_board", "sector": "general"})
    save_source(session, spec)
    job = vacancy(session, spec, application_url="https://jobs.lever.co/example/123?token=hidden")
    private = spec.model_copy(update={"source_id": "local-job-alerts", "name": "Alerts"})
    save_source(session, private)
    vacancy(session, private, "Private Example", url="https://careers.example.com/alert")
    (row,) = discovery_rows(session)
    assert row["key"] == f"employer-lead-{job.employer_id}"
    assert row["matches"] == row["vacancies"] == 1 and row["origin"] == "Vacancy"
    assert row["platform"] == "Lever" and row["sector"] == "maritime" and "hidden" not in str(row)
    assert not row["has_review_link"] and not row["market"]
    with pytest.raises(ValueError):
        stage_lead(session, row["key"], "Wrong name")
    assert stage_lead(session, row["key"], row["name"]) == "find_website"
    assert not session.get(Source, row["key"]).enabled
    policy = session.get(SourcePolicy, row["key"])
    assert policy.access == "pending" and not policy.allowed_hosts and not policy.reviewed_at
    assert discovery_rows(session)[0]["origin"] == "Registry"
    with pytest.raises(ValueError):
        stage_lead(session, row["key"], row["name"])
    assert not session.scalar(select(SearchRun.id))


def test_reviewed_directory_entry_is_an_employer_only(session, source):
    employer = employer_for(session, "Fixture Maritime Ltd", "maritime")
    employer.country = "GR"
    employer.validated_at = utcnow()
    employer.website = "https://fixture.example.org"
    found = Discovery(
        source_id=source.source_id,
        employer_id=employer.id,
        source_url_hash="x",
        source_url=source.career_url,
        status="pending",
        evidence={},
    )
    session.add(found)
    assert not discovery_rows(session)
    found.status = "reviewed"
    (lead,) = discovery_rows(session)
    assert lead["origin"] == "Directory" and not lead["vacancies"]
    assert lead["has_review_link"] and lead["market"] == "GR"
    assert stage_lead(session, lead["key"], lead["name"]) == "review_website"
    assert session.get(SourceOnboarding, lead["key"]).homepage_approval is None
    assert not pending_checks(session, enqueue(session, full_registry=True))[1]


@pytest.mark.parametrize(
    "name",
    [
        "A reputable shipping company",
        "An established company",
        "Ναυτιλιακή εταιρεία",
        "ΤΕΧΝΙΚΗ - ΚΑΤΑΣΚΕΥΑΣΤΙΚΗ ΕΤΑΙΡΕΙΑ",
        "Confidential",
        "<img src=x>",
        "Our client",
        "Bulk carriers company",
    ],
)
def test_skip_anonymous_and_unsafe_names(name):
    assert not named_company(name)


def test_platform_hints_respect_hostname_boundaries():
    assert platform("https://test.icims.com/jobs") == "iCIMS"
    assert platform("https://apply.workable.com/fixture") == "Workable"
    assert not platform("https://apply.workable.com.invalid/")
    assert not platform("https://user@jobs.lever.co/")
    assert not platform("https://pretendicims.com/")


def test_new_directory_accounts_require_separate_review(session):
    board = "marine-careernet-jobs"
    listing = SourceSpec(
        source_id=board,
        name="Example board",
        enabled=True,
        category="job_board",
        career_url=DIRECTORIES[board],
        access_policy="approved_public",
        adapter="html",
        allowed_hosts=["marine.careernet.gr"],
    )
    save_source(session, listing)
    run = enqueue(session)
    url = listing.career_url + "?customer=9999988"
    record_advertisers(
        session,
        run.id,
        listing,
        {
            ("example shipyard", url),
            ("bad", url + "&extra=1"),
            ("other", "https://other.invalid/?customer=123"),
            ("one", url + "1"),
            ("different name", url + "1"),
        },
    )
    (row,) = discovery_rows(session)
    assert row["origin"] == "Board" and row["evidence"] == url
    assert stage_lead(session, row["key"], row["name"]) == "feed_review"
    s = session.get(Source, row["key"])
    entry = session.get(SourceOnboarding, s.id)
    assert pending_advertiser(s, entry)["url"] == url
    assert not s.enabled and not entry.feed_approval and not entry.homepage_approval
    assert pending_checks(session, enqueue(session, onboarding_ids={s.id}))[1] == []
    record_advertisers(session, enqueue(session).id, listing, {("renamed", url)})
    assert pending_advertiser(s, entry)["observation"]["state"] == "conflict"


def test_approval_is_atomic_and_validation_scoped(session, engine, monkeypatch):
    from app import main

    token = "fixture-only-authorisation"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    first, second, untouched = "careernet-gr-826", "careernet-gr-2526", "careernet-gr-383"
    for spec in registry_specs()[0]:
        if spec.source_id in {first, second, untouched}:
            save_source(session, spec)
    sync_registry(session)
    session.commit()
    body = [
        dict(
            source_id=sid,
            url=catalogue()[sid].url,
            evidence_url=DIRECTORIES[catalogue()[sid].board],
            confirmed=True,
        )
        for sid in (first, second)
    ]
    path = "/api/onboarding/advertisers/"
    with TestClient(main.api) as client:
        assert client.get("/api/publishers/discovery").status_code == 401
        client.auth = ("ecia", token)
        unreviewed = session.get(Source, first).settings
        assert (
            client.put(f"/api/sources/{first}", json={**unreviewed, "enabled": True}).status_code == 409
        )
        assert client.get("/api/publishers/performance", params={"days": 28}).status_code == 422
        assert client.get("/api/publishers/performance", params={"days": 90}).json()["rows"] == []
        assert len(client.get("/api/publishers/discovery").json()) == 3
        assert client.post(path + "validate").json()["selected"] == 0
        assert client.post(path + "approve", json=[body[0], body[0]]).status_code == 422
        assert (
            client.post(path + "approve", json=[body[0], body[1] | {"confirmed": False}]).status_code
            == 422
        )
        assert (
            client.post(path + "approve", json=[body[0], body[1] | {"url": body[0]["url"]}]).status_code
            == 409
        )
        assert client.post(path + "validate").json()["selected"] == 0
        assert client.post(path + "approve", json=body).json()["approved"] == 2
        result = client.post(path + "validate").json()
        assert client.post(path + "validate").json()["selected"] == 0
    run = session.get(SearchRun, result["run_id"])
    assert set(run.selected) == {first, second}
    assert {c.spec.source_id for c in pending_checks(session, run)[1]} == {first, second}
    assert not session.get(SourceOnboarding, untouched).feed_approval
    assert not session.scalar(select(Source.id).where(Source.enabled))


async def test_paused_or_waiting_sources_do_not_make_requests(engine, session, source):
    vacancy(session, source)
    s = session.get(Source, source.source_id)
    s.verification_status = "awaiting_advertisements"
    s.next_due = utcnow() + timedelta(days=1)
    run = enqueue(session)
    session.commit()
    await collect_one(engine, None, run.id, s.id)
    assert session.scalar(select(Execution)).outcome == "not_attempted"
    s.circuit_until = s.next_due
    session.commit()
    assert await reverify(engine, Settings(), force=True) == 0
    s.circuit_until = None
    s.enabled = False
    single = enqueue(session, source_id=s.id)
    session.commit()
    await collect_one(engine, None, single.id, s.id)
    assert session.scalar(select(Execution).filter_by(run_id=single.id)).outcome == "not_attempted"
    assert await reverify(engine, Settings(), force=True) == 0
