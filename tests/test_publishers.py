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
from app.orchestration import collect_one, enqueue, queue_executive_search, reverify, run_collection
from app.performance import publisher_performance
from app.publisher_discovery import discovery_rows, named_company, platform, stage_lead
from app.publisher_metrics import weekly_publishers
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


def executive_fixture(session, source, key, *, tier="strong", level="executive"):
    spec = source.model_copy(
        update={
            "source_id": key,
            "name": key.title(),
            "collection_method": "GET the public vacancy board",
            "career_url": f"https://careers.example.com/{key}",
        }
    )
    src = save_source(session, spec)
    src.operational_at = utcnow()
    src.verification_status = "validated"
    job = vacancy(session, spec, company=key.title(), url=f"{spec.career_url}/1")
    job.seniority = level
    score = session.get(Match, job.id)
    score.tier = tier
    session.flush()
    return src, job, score


def test_executive_sources_keep_full_coverage_and_require_eligible_first_credit(session, source):
    a, job, _ = executive_fixture(session, source, "first")
    b, _, _ = executive_fixture(session, source, "other-exec", tier="exploratory")
    c, _, _ = executive_fixture(session, source, "senior", tier="priority", level="senior")
    _, _, gated = executive_fixture(session, source, "gated")
    gated.gate = "mandatory_evidence_required"
    _, _, off_profile = executive_fixture(session, source, "irrelevant")
    off_profile.criteria = {"profile_relevant": False}
    executive_fixture(session, source, "unclassified", level="unclassified")
    _, archived, _ = executive_fixture(session, source, "archived")
    archived.status = "superseded"
    _, overseas, _ = executive_fixture(session, source, "abroad")
    overseas.eligibility = "relocation_required"
    job.source_id = b.id
    session.add(
        Observation(vacancy_id=job.id, source_id=b.id, identity="copy", payload_hash="copy", evidence={})
    )
    expected = [a.id, b.id, c.id]
    data = publisher_performance(session, 30)
    ranked = sorted((r for r in data["rows"] if r["executive_rank"]), key=lambda r: r["executive_rank"])
    assert [r["id"] for r in ranked] == expected
    assert [(r["executive"], r["strong_senior"]) for r in ranked] == [(1, 0), (1, 0), (0, 1)]
    assert ranked[0]["executive_top"] == 1 and ranked[1]["executive_top"] == 0
    assert ranked[2]["leadership_pct"] == 100
    full = enqueue(session, full_registry=True, mode="manual_registry")
    assert full.selected[:3] == expected
    assert sorted(full.selected) == sorted(session.scalars(select(Source.id)))
    assert enqueue(session, source_id="irrelevant").selected == ["irrelevant"]
    with pytest.raises(ValueError, match="pending"):
        queue_executive_search(session, Settings(), 30, expected)


async def test_executive_queue_rechecks_access_and_cannot_expand_selection(
    session, engine, source, monkeypatch
):
    from app import main, orchestration
    from collectors.base_collector import Collected

    a, _, _ = executive_fixture(session, source, "leader")
    b, _, _ = executive_fixture(session, source, "second", level="senior")
    c, _, _ = executive_fixture(session, source, "third")
    c.circuit_until = utcnow() + timedelta(days=1)
    session.commit()
    settings = Settings(environment="production", auth_token="test-token")
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", settings)
    auth = ("ecia", "test-token")
    body = {"days": 30, "ids": [b.id, a.id]}
    path = "/api/publishers/executive"
    with TestClient(main.api) as client:
        assert client.post(path, json=body).status_code == 401
        assert client.post(path, auth=auth, json=body | {"days": 14}).status_code == 422
        for ids in ([a.id, c.id], [a.id, "unknown"], [a.id, a.id]):
            assert client.post(path, auth=auth, json=body | {"ids": ids}).status_code == 409
        response = client.post(path, auth=auth, json=body)
        assert response.status_code == 202
        rid = response.json()["run_id"]
        assert client.post(path, auth=auth, json=body).status_code == 409
        assert "_executive_routes" not in client.get("/api/runs", auth=auth).json()[0]
    assert session.get(SearchRun, rid).selected == [a.id, b.id]
    a.settings = {**a.settings, "career_url": "https://careers.example.com/replaced"}
    session.get(SourcePolicy, b.id).access = "restricted"
    session.commit()
    visited = []

    async def collect(client, spec):
        visited.append(spec)
        return Collected()

    monkeypatch.setattr(orchestration.ADAPTERS["greenhouse"], "collect", collect)
    await run_collection(engine, settings, rid)
    assert not visited
    assert list(session.scalars(select(Execution.outcome))) == ["not_attempted", "not_attempted"]
    session.expire_all()
    c.circuit_until = None
    run = queue_executive_search(session, settings, 30, [c.id])
    session.commit()
    await run_collection(engine, settings, run.id)
    assert len(visited) == 1 and visited[0].source_id == c.id
    assert visited[0].options["registered_redirects_only"]


def test_executive_search_dashboard_submits_only_filtered_ranks(session, source):
    from streamlit.testing.v1 import AppTest

    a, _, _ = executive_fixture(session, source, "leader")
    executive_fixture(session, source, "second", level="senior")
    for role, category in (("agency", "recruiter"), ("account", "indexed"), ("jobs", "job_board")):
        executive_fixture(session, source.model_copy(update={"category": category}), f"leader-{role}")
    executive_fixture(session, source.model_copy(update={"category": "energy_employer"}), "power")
    app = AppTest.from_string(
        """
import streamlit as st
from dashboard.publishers import performance_view
def request(method,path,**kwargs):
    st.session_state["submitted"]=(method,path,kwargs)
    return {"run_id":42,"selected":len(kwargs["json"]["ids"])}
performance_view(lambda *args,**kwargs:st.session_state["payload"],request)
""",
        default_timeout=30,
    )
    app.session_state["payload"] = publisher_performance(session, 30)
    assert {r["id"] for r in app.session_state["payload"]["rows"] if r["direct_employer"]} == {
        source.source_id,
        "leader",
        "second",
        "power",
    }
    app.run()
    assert not app.exception and "submitted" not in app.session_state
    next(c for c in app.checkbox if c.label == "Direct employers only").check().run()
    app.text_input[0].set_value("leader").run()
    next(b for b in app.button if b.label == "Search ranked publishers").click().run()
    assert not app.exception
    assert app.session_state["submitted"] == (
        "POST",
        "/publishers/executive",
        {"json": {"days": 30, "ids": [a.id]}},
    )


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
    assert a["exclusive"] == b["exclusive"] == 0
    week = weekly_publishers(session, "Europe/Athens", result["as_of_utc"])
    assert week["publishers"] == week["strong"] == week["matches"] == week["new"] == 1
    assert week["priority"] == week["activated"] == 0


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


def test_recent_earlier_account_has_traceable_evidence_and_no_approval(session):
    from app.models import OnboardingAttempt

    board = "marine-careernet-jobs"
    listing = SourceSpec(
        source_id=board,
        name="Synthetic directory",
        enabled=True,
        category="job_board",
        career_url=DIRECTORIES[board],
        access_policy="approved_public",
        adapter="html",
        allowed_hosts=["marine.careernet.gr"],
    )
    save_source(session, listing)
    urls = [f"{listing.career_url}?customer={n}" for n in range(94001, 94006)]

    def snapshot(*links):
        run = enqueue(session)
        record_advertisers(session, run.id, listing, set(links))
        return session.scalar(
            select(OnboardingAttempt).filter_by(run_id=run.id, phase="directory_accounts")
        )

    stale = snapshot(("outdated example", urls[4]))
    stale.checked_at = utcnow() - timedelta(days=15)
    first = snapshot(
        ("synthetic freight", urls[0]),
        ("original identity", urls[1]),
        ("ambiguous identity", urls[2]),
    )
    second = snapshot(("different identity", urls[1]), ("ambiguous identity", urls[3]))
    (lead,) = discovery_rows(session)
    assert not lead["directory_current"] and lead["directory_run"] == first.run_id
    assert lead["evidence"] == urls[0]
    assert stage_lead(session, lead["key"], lead["name"]) == "feed_review"
    entry = session.get(SourceOnboarding, lead["key"])
    source = session.get(Source, lead["key"])
    obs = pending_advertiser(source, entry)["observation"]
    assert obs["state"] == "not_seen" and obs["run_id"] == second.run_id
    assert obs["last_seen_run"] == first.run_id
    assert not entry.feed_approval and not source.enabled
    assert not session.scalar(select(Execution.id))


def test_account_name_change_is_visible_without_reassigning_the_publisher(session):
    from app.onboarding import approve_feed, board_spec
    from app.publisher_plan import expansion_rows

    board = "marine-careernet-jobs"
    listing = SourceSpec(
        source_id=board,
        name="Synthetic board",
        enabled=True,
        category="job_board",
        career_url=DIRECTORIES[board],
        access_policy="approved_public",
        adapter="html",
        allowed_hosts=["marine.careernet.gr"],
    )
    save_source(session, listing)
    url = f"{listing.career_url}?customer=976444"
    record_advertisers(session, enqueue(session).id, listing, {("original shipyard", url)})
    (lead,) = discovery_rows(session)
    sid = lead["key"]
    stage_lead(session, sid, lead["name"])
    src = session.get(Source, sid)
    entry = approve_feed(session, src, url, listing.career_url)
    save_source(session, board_spec(src, url, listing.career_url))
    approval = entry.feed_approval.copy()
    run = enqueue(session, source_id=sid)
    run.status = "completed"
    session.add(
        Execution(run_id=run.id, source_id=sid, outcome="temporarily_unavailable", finished_at=utcnow())
    )
    record_advertisers(session, enqueue(session).id, listing, {("different shipyard", url)})
    row = next(r for r in expansion_rows(session, "local") if r["id"] == sid)
    assert row["directory_conflict"] == "different shipyard" and not row["action"]
    assert entry.feed_approval == approval and src.name == "original shipyard"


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
