"""Synthetic vacancies exercise daily reading and evidence grouping without live sources."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from app.briefing import (
    acknowledge,
    add_watches,
    daily_brief,
    group_jobs,
    related_sources,
    remove_watch,
    watchlist,
)
from app.config import ROOT, Settings, SourceSpec
from app.db import utcnow
from app.models import (
    BriefCheckpoint,
    CompanyWatch,
    Match,
    Observation,
    Vacancy,
    VacancyHistory,
    Verification,
)
from app.profile import delete_candidate
from app.ranking import GREECE_BASED
from app.registry import employer_for, save_source
from dashboard.briefing import card, mobile_brief


def make_job(
    session,
    sid="board-one",
    employer="Test Marine",
    title="Technical Manager",
    published=None,
    matched=True,
    city="Athens",
    identifier="123",
    **kwargs,
):
    if sid not in session.info.setdefault("seeded", set()):
        save_source(session, SourceSpec(source_id=sid, name=f"Fixture {sid}", category="job_board"))
        session.info["seeded"].add(sid)
    company = employer_for(session, employer)
    now = published or utcnow() - timedelta(minutes=5)
    mail = sid == "local-job-alerts"
    url = f"https://{sid}.example.org/jobs/{identifier}"
    values = dict(
        employer_id=company.id,
        source_id=sid,
        company_name=employer,
        title=title,
        normalized_title=title.lower(),
        description="Synthetic description. " * 14,
        description_hash="x",
        eligibility=GREECE_BASED,
        source_url=url,
        canonical_url=url,
        match_score=71,
        location=city,
        published_at=now,
        first_seen=now,
        last_seen=now,
        verification_status="indexed_only",
        requisition_id=("linkedin:" if mail else "") + identifier,
    )
    job = Vacancy(**(values | kwargs))
    session.add(job)
    session.flush()
    session.add(
        Match(
            vacancy_id=job.id,
            profile_version="test",
            criteria={"profile_relevant": matched},
            lower=70,
            upper=74,
            tier="strong",
            gate="eligible",
        )
    )
    session.add(
        Observation(
            vacancy_id=job.id,
            source_id=sid,
            identity=identifier,
            payload_hash=identifier,
            evidence={"url": url},
            retrieved_at=now,
            last_seen=now,
        )
    )
    session.flush()
    return job


def test_watchlist_priorities_scope_and_clear(session):
    outside = make_job(session, employer="Target Example", matched=False)
    role = make_job(session, employer="Other Example", identifier="789")
    make_job(session, employer="Target Example", identifier="456", eligibility="greece_excluded")
    make_job(session, employer="Target Example", identifier="7890", status="superseded")
    assert watchlist(session)["suggested"] == [role.employer_id]
    assert [r["id"] for r in daily_brief(session)["rows"]] == [role.id]
    with pytest.raises(ValueError):
        add_watches(session, {outside.employer_id, 9876543})
    assert not session.scalar(select(CompanyWatch))
    add_watches(session, {outside.employer_id})
    add_watches(session, {outside.employer_id})
    brief = daily_brief(session)
    assert brief["watch_count"] == 1 and len(brief["rows"]) == 2
    first = brief["rows"][0]
    assert first["id"] == outside.id and first["watched"] and not first["profile_match"]
    assert session.get(Match, outside.id).criteria["profile_relevant"] is False
    remove_watch(session, outside.employer_id)
    assert daily_brief(session)["watch_count"] == 0
    add_watches(session, {role.employer_id})
    acknowledge(session, utcnow())
    delete_candidate(session)
    assert not session.get(CompanyWatch, role.employer_id) and not session.get(BriefCheckpoint, 1)


def test_since_review_only_advances_for_displayed_snapshot(session):
    initial = make_job(session)
    shown = daily_brief(session)
    cutoff = shown["as_of_utc"]
    assert not session.get(BriefCheckpoint, 1)
    later = make_job(session, identifier="456", published=cutoff + timedelta(seconds=1))
    acknowledge(session, cutoff.replace(tzinfo=UTC))
    acknowledge(session, cutoff - timedelta(days=1))
    with pytest.raises(ValueError):
        acknowledge(session, utcnow() + timedelta(hours=1))
    later_brief = daily_brief(session, now=cutoff + timedelta(seconds=4))
    assert later_brief["last_review_utc"] == cutoff and [r["id"] for r in later_brief["rows"]] == [
        later.id
    ]
    assert initial.status == "active" and not initial.previously_reported


def test_grouping_is_reversible_and_never_promotes_alerts(session):
    job = make_job(session, verification_status="verified_active")
    copy = make_job(session, "second-board")
    email = make_job(session, "local-job-alerts", description="")
    (item,) = daily_brief(session)["rows"]
    assert item["id"] == job.id and item["possible_email_copy"] and len(item["links"]) == 3
    assert item["links"][-1]["email"] and item["links"][-1]["verification"] is None
    html = card(item, "Europe/Athens", expandable=True)
    assert "Compare 3 listings" in html and "LinkedIn email lead" in html
    assert all(v.source_url in html for v in (job, copy, email))
    assert copy.verification_status == email.verification_status == "indexed_only"
    assert len(related_sources(session, job)) == 3
    assert len(session.scalars(select(Vacancy)).all()) == 3
    different = make_job(session, identifier="222")
    assert len(group_jobs([job, different, email])) == 3
    different.location = "Piraeus"
    assert len(group_jobs([different, copy])) == 2
    different.location = "Athens"
    different.description = "Unrelated tasks. " * 16
    different.description_hash = "different"
    different.application_url = copy.application_url = "https://apply.example.org/form"
    assert len(group_jobs([different, copy])) == 2


def test_grouping_keeps_competing_listings_separate_regardless_of_arrival(session):
    a = make_job(session, identifier="1")
    b = make_job(session, sid="another", identifier="2")
    c = make_job(session, identifier="3")
    assert len(group_jobs([a, b, c])) == len(group_jobs([b, c, a])) == 3
    first = make_job(session, sid="local-job-alerts", identifier="4")
    second = make_job(session, sid="local-job-alerts", identifier="5")
    assert sorted(len(g) for g in group_jobs([a, b, first, second])) == [1, 1, 2]
    b.source_url = a.source_url + "-another"
    assert len(group_jobs([a, b])) == 2


def test_old_alert_cannot_refresh_an_active_role(session):
    when = utcnow() - timedelta(days=5)
    make_job(session, "local-job-alerts", published=when)
    assert daily_brief(session, "week")["rows"] == []


def test_extra_board_path_is_not_an_extra_publication(session):
    now = utcnow()
    first = now - timedelta(days=8)
    job = make_job(session, published=first)
    save_source(session, SourceSpec(source_id="account", name="Filtered account"))
    item = Observation(
        vacancy_id=job.id,
        source_id="account",
        identity="public",
        payload_hash="abc",
        evidence={"url": job.source_url + "?utm_campaign=x"},
        retrieved_at=now,
        last_seen=now,
    )
    session.add(item)
    assert not daily_brief(session, now=now)["rows"]
    item.evidence = {"url": "https://other.example.org/123"}
    (result,) = daily_brief(session, now=now)["rows"]
    assert result["events"] == ["another listing"] and len(result["links"]) == 2


def test_athens_day_and_deadline_and_repost_events(session):
    now = datetime(2026, 3, 29, 18)
    midnight = datetime(2026, 3, 28, 22)
    job = make_job(session, published=midnight - timedelta(seconds=1))
    assert not daily_brief(session, "today", now=now)["rows"]
    job.closing_at = now + timedelta(hours=72)
    session.add(VacancyHistory(vacancy_id=job.id, at=midnight, event="reposted", changes={}))
    session.add(VacancyHistory(vacancy_id=job.id, at=now, event="updated", changes={"match_score": {}}))
    session.add(
        Verification(
            vacancy_id=job.id, at=now, status="verified_active", evidence={}, url=job.source_url
        )
    )
    job.verification_status = "verified_active"
    (row,) = daily_brief(session, "today", now=now)["rows"]
    assert row["events"] == ["first verified", "reposted"] and row["reposts"] == 1 and row["due_soon"]
    job.status = "withdrawn"
    session.add(VacancyHistory(vacancy_id=job.id, at=now, event="withdrawn", changes={}))
    (row,) = daily_brief(session, "today", now=now)["rows"]
    assert not row["active"] and not row["due_soon"] and row["events"] == ["withdrawn"]


def test_mobile_export_escapes_vacancy_and_invalid_links(session):
    job = make_job(session, title="<script>bad()</script>", employer="Marine <b>GROUP</b>")
    job.source_url = "javascript:bad()"
    data = daily_brief(session)
    html = mobile_brief(data, data["rows"])
    assert "viewport" in html and "&lt;script&gt;" in html and "<script>" not in html
    assert "javascript:" not in html and "&lt;b&gt;" in html


def test_watchlist_api_rejects_invalid_selection_and_cross_origin(engine, session, monkeypatch):
    from app import main

    job = make_job(session)
    session.commit()
    token = "fake-local-test-api-token"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    with TestClient(main.api) as client:
        for path in ("/api/brief", "/api/watchlist"):
            assert client.get(path).status_code == 401
        client.auth = ("ecia", token)
        assert client.get("/api/brief?window=any").status_code == 422
        body = {"employer_ids": [job.employer_id]}
        assert (
            client.post(
                "/api/watchlist", json=body, headers={"Origin": "http://example.org"}
            ).status_code
            == 403
        )
        assert (
            client.post("/api/watchlist", json={"employer_ids": [-1, job.employer_id]}).status_code
            == 422
        )
        assert client.post("/api/watchlist", json=body).status_code == 200
        assert client.get("/api/watchlist").json()["companies"][0]["added_utc"]
        snapshot = client.get("/api/brief").json()
        assert snapshot["rows"][0]["watched"]
        assert (
            client.put("/api/brief/reviewed", json={"through_utc": snapshot["as_of_utc"]}).status_code
            == 200
        )
        assert not client.get("/api/brief").json()["rows"]
        assert client.delete(f"/api/watchlist/{job.employer_id}").status_code == 200
        assert not client.get("/api/watchlist").json()["companies"][0]["added_utc"]


def test_dashboard_review_uses_snapshot_from_before_rerun(monkeypatch, session):
    from fastapi.encoders import jsonable_encoder

    make_job(session)
    data = jsonable_encoder(daily_brief(session))
    writes = []

    def api(client, method, url, **kwargs):
        if method == "GET":
            assert url.endswith("/brief")
            payload = data
        else:
            assert method == "PUT" and url.endswith("/brief/reviewed")
            writes.append(kwargs["json"])
            payload = {}
        return httpx.Response(200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=payload)

    monkeypatch.setattr(httpx.Client, "request", api)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=30)
    app.session_state["current_page"] = "Opportunities"
    app.session_state["opportunity_view"] = "Daily brief"
    app.run()
    assert not app.exception and not writes
    old = data["as_of_utc"]
    data["as_of_utc"] = (utcnow() + timedelta(minutes=1)).isoformat()
    next(b for b in app.button if b.label == "Mark brief reviewed").click().run()
    assert not app.exception and writes == [{"through_utc": old}]


def test_watchlist_screen_select_add_and_remove(monkeypatch, session):
    from fastapi.encoders import jsonable_encoder

    job = make_job(session)
    make_job(session, identifier="222", employer="Other Company", matched=False)
    data = jsonable_encoder(watchlist(session)) | {"timezone": "Europe/Athens"}
    company = next(c for c in data["companies"] if c["id"] == job.employer_id)
    actions = []

    def api(client, method, url, **kwargs):
        if method == "POST":
            assert url.endswith("/watchlist") and kwargs["json"] == {"employer_ids": [company["id"]]}
            actions.append(method)
            company["added_utc"] = utcnow().isoformat()
            data["suggested"] = []
        elif method == "DELETE":
            assert url.endswith(f"/watchlist/{company['id']}")
            actions.append(method)
            company["added_utc"] = None
        else:
            assert method == "GET" and url.endswith("/watchlist")
        return httpx.Response(200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=data)

    monkeypatch.setattr(httpx.Client, "request", api)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=30)
    app.session_state["current_page"] = "Opportunities"
    app.session_state["opportunity_view"] = "Watchlist"
    app.run()
    app.button(key="suggest-watches").click().run()
    assert not app.exception and not actions and app.multiselect[0].value == [job.employer_id]
    next(b for b in app.button if b.label == "Watch selected companies").click().run()
    assert not app.exception and actions == ["POST"] and not app.multiselect[0].value
    app.selectbox[0].set_value(job.employer_id).run()
    next(b for b in app.button if b.label == "Stop watching").click().run()
    assert not app.exception and actions == ["POST", "DELETE"]
