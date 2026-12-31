"""Offline checks with synthetic publishers and HTTP responses."""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.config import Settings, SourceSpec
from app.db import utcnow
from app.models import Execution, OnboardingAttempt, Source, SourceOnboarding, SourcePolicy
from app.onboarding import sync_registry
from app.orchestration import run_collection
from app.registry import save_source
from app.site_review import queue_reviews
from collectors.http import PublicHTTP


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    async def address(host, port):
        assert host.endswith(".example.org")
        return host

    monkeypatch.setattr("collectors.http.public_address", address)


def pending(session, key="example-marine"):
    spec = SourceSpec(
        source_id=key,
        name="Example Marine",
        country="GR",
        category="employer",
        sector="maritime",
        base_url=f"https://{key}.example.org/",
    )
    save_source(session, spec)
    sync_registry(session, {key})
    session.commit()
    return spec


async def test_review_checks_exact_sites_only_and_cannot_activate(session, engine):
    spec = pending(session)
    other = pending(session, "other")
    url = spec.base_url
    with pytest.raises(ValueError):
        queue_reviews(session, {spec.source_id: url, other.source_id: url})
    run = queue_reviews(session, {spec.source_id: url, other.source_id: other.base_url})
    session.commit()
    with pytest.raises(ValueError):
        queue_reviews(session, {spec.source_id: url})
    session.get(SourcePolicy, other.source_id).access = "restricted"
    session.commit()
    seen = []

    def respond(req):
        seen.append(str(req.url))
        if str(req.url) == url + "robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /jobs\n")
        if str(req.url) == url:
            return httpx.Response(
                200,
                text='<title>Example Marine</title><a href="/jobs">Jobs</a>'
                '<a href="https://other.example.org/terms">Terms</a><a href="/terms">Terms of Use</a>',
            )
        assert str(req.url) == url + "terms"
        return httpx.Response(200, text="Restrictions on automated access. " * 6)

    def factory(settings, engine):
        return PublicHTTP(settings, engine, transport=httpx.MockTransport(respond))

    await run_collection(engine, Settings(), run.id, client_factory=factory)
    session.expire_all()
    assert seen == [url + "robots.txt", url, url + "terms"]
    assert run.status == "completed" and run.scope["sites_checked"] == 1
    assert not session.scalar(select(Execution))
    results = {r.source_id: r for r in session.scalars(select(OnboardingAttempt))}
    assert results[other.source_id].outcome == "skipped"
    info = results[spec.source_id].details
    assert info["terms"] == "Check automation language" and info["name_in_text"]
    assert info["leads"][0]["url"] == url + "jobs"
    assert not session.get(Source, spec.source_id).enabled
    assert session.get(SourcePolicy, spec.source_id).access == "pending"
    assert not session.get(SourceOnboarding, spec.source_id).homepage_approval


def test_greek_terms_link_stays_on_the_approved_origin():
    from bs4 import BeautifulSoup

    from app.site_review import terms_link

    page = BeautifulSoup(
        '<a href="https://elsewhere.example.org/el/oroi/">Όροι χρήσης</a>'
        '<a href="/el/oroi-proypotheseis-xrisis/">Όροι &amp; Προϋποθέσεις Χρήσης</a>',
        "lxml",
    )
    assert (
        terms_link(page, "https://example.org/el/")
        == "https://example.org/el/oroi-proypotheseis-xrisis/"
    )


async def test_review_stops_at_unregistered_redirect(session, engine):
    spec = pending(session)
    run = queue_reviews(session, {spec.source_id: spec.base_url})
    session.commit()

    def respond(req):
        assert req.url.host == "example-marine.example.org"
        return httpx.Response(301, headers={"Location": "https://www.example-marine.example.org/"})

    await run_collection(
        engine,
        Settings(),
        run.id,
        client_factory=lambda settings, engine: PublicHTTP(
            settings, engine, transport=httpx.MockTransport(respond)
        ),
    )
    assert session.scalar(select(OnboardingAttempt.outcome)) == "access_prohibited"
    entry = session.get(SourceOnboarding, spec.source_id)
    entry.next_check_at = utcnow() + timedelta(days=1)
    with pytest.raises(ValueError):
        queue_reviews(session, {spec.source_id: spec.base_url})


def test_legacy_account_needs_both_filter_and_explicit_empty_on_approved_page():
    from app.config import careernet_accounts
    from collectors.base_collector import Collected
    from collectors.web import WebCollector

    url = "https://www.careernet.gr/aggelies?customer=12345678"
    opts = dict(careernet_accounts()["www.careernet.gr"], employer="Synthetic")
    opts.pop("empty_selector")
    spec = SourceSpec(
        source_id="old-account",
        name="Synthetic",
        adapter="html",
        category="indexed",
        career_url=url,
        options=opts,
    )
    heading = '<div class="clear-filters"><p class="list-group-item-text">Synthetic</p></div>'
    notice = '<div class="list-body"><p class="alert">Δεν βρέθηκαν θέσεις εργασίας με τα κριτήρια που επιλέξατε!</p></div>'

    def parse(html, route=url):
        return WebCollector().parse(
            httpx.Response(200, text=html, request=httpx.Request("GET", route)), spec, Collected(), 0
        )

    assert parse(heading + notice) is None
    assert "empty_selector" not in spec.options
    for invalid in [
        heading,
        notice,
        heading.replace("Synthetic", "Other") + notice,
        heading + notice + '<ul class="pagination"><a><span class="glyphicon-forward"></span></a></ul>',
    ]:
        with pytest.raises(ValueError):
            parse(invalid)
    with pytest.raises(ValueError):
        parse(heading + notice, url + "1")


@pytest.mark.parametrize(
    "registered,operational,percent,needed",
    [(615, 545, 90, 85), (615, 544, 90, 95), (615, 554, 90, 0), (11, 6, 60, 2), (0, 0, 90, 0)],
)
def test_new_registrations_raise_the_denominator(registered, operational, percent, needed):
    from app.publisher_metrics import registrations_needed

    assert registrations_needed(registered, operational, percent) == needed
    assert (operational + needed) * 100 >= (registered + needed) * percent
    if needed:
        assert (operational + needed - 1) * 100 < (registered + needed - 1) * percent


def test_dynamic_goals_and_publisher_points():
    from collections import Counter

    from app.publisher_metrics import goal, publisher_points

    assert goal(1385, 683, 692, 60) == dict(percent=60, target=831, remaining=148, minimum_new=139)
    assert goal(615, 543, 549, 90) == dict(percent=90, target=554, remaining=11, minimum_new=5)
    assert goal(0, 0, 0, 90)["remaining"] == 0
    assert goal(5, 5, 5, 60)["minimum_new"] == goal(5, 5, 5, 60)["remaining"] == 0
    counts = Counter(
        matches=20, strong=3, priority=2, verified=8, distinct=10, shared=2, attempts=8, completed=8
    )
    assert sum(publisher_points(counts, True).values()) == 100
    counts.update(shared=8)
    assert publisher_points(counts, True)["Exclusive listings"] == 0
    assert sum(publisher_points(Counter(), False).values()) == 0
    assert publisher_points(Counter(completed=1, attempts=1), False)["Reliability"] == 3.3


def test_expansion_guards_due_checks_and_excludes_shared_entries(session, source):
    from app.onboarding import approve_homepage
    from app.orchestration import enqueue
    from app.publisher_plan import expansion_rows, queue_due

    spec = pending(session)
    shared = pending(session, "other")
    alias = session.get(SourceOnboarding, shared.source_id)
    alias.status = "shared_feed"
    alias.shared_source_id = source.source_id
    name = source.source_id
    current = save_source(
        session, source.model_copy(update={"collection_method": "GET public listings"})
    )
    run = enqueue(session, source_id=name)
    run.status = "completed"
    current.next_due = utcnow() - timedelta(seconds=5)
    current.circuit_until = utcnow() + timedelta(hours=1)
    session.add(
        Execution(source_id=name, run_id=run.id, finished_at=utcnow(), outcome="temporarily_unavailable")
    )
    session.commit()
    assert {r["id"]: r["action"] for r in expansion_rows(session, "local")} == {
        name: None,
        spec.source_id: "site_review",
    }
    with pytest.raises(ValueError):
        queue_due(session, "local", "retry", {name})
    current.circuit_until = None
    with pytest.raises(ValueError):
        queue_due(session, "local", "retry", {name, spec.source_id})
    assert queue_due(session, "local", "retry", {name}).selected == [name]
    with pytest.raises(ValueError):
        queue_due(session, "local", "retry", {name})
    entry = approve_homepage(session, session.get(Source, spec.source_id), spec.base_url, spec.base_url)
    entry.next_check_at = utcnow() + timedelta(days=1)
    with pytest.raises(ValueError):
        queue_due(session, "local", "onboarding", {spec.source_id})
    entry.next_check_at = None
    check = queue_due(session, "local", "onboarding", {spec.source_id})
    assert check.scope["mode"] == "publisher_onboarding" and check.selected == [spec.source_id]


async def test_resume_only_operator_pauses_and_keep_completed_sources(session, engine, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    from app.models import SearchRun

    spec = pending(session)
    scope = {"mode": "manual_registry", "_paused_by": "operator", "full_registry": True}
    run = SearchRun(scope=scope, selected=[spec.source_id], status="paused", started_at=utcnow())
    batch = SearchRun(scope=scope | {"mode": "advertiser_onboarding"}, selected=[], status="paused")
    unrelated = SearchRun(scope={"mode": "manual_registry"}, selected=[], status="paused")
    session.add_all([run, batch, unrelated])
    session.flush()
    session.add(
        Execution(run_id=run.id, source_id=spec.source_id, outcome="not_attempted", finished_at=utcnow())
    )
    session.commit()
    settings = Settings(environment="production", auth_token="synthetic-key", linkedin_auto_import=False)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", settings)
    signals = []
    monkeypatch.setattr(main, "notify_worker", signals.append)
    assert await run_collection(engine, settings) is None
    with TestClient(main.api) as client:
        url = "/api/runs/resume"
        auth = ("ecia", "synthetic-key")
        ids = [run.id, batch.id]
        assert client.post(url, json=ids).status_code == 401
        assert client.post(url, auth=auth, json=[]).status_code == 422
        assert client.post(url, auth=auth, json=ids * 2).status_code == 422
        assert client.post(url, auth=auth, json=[run.id, unrelated.id]).status_code == 409
        assert not signals
        assert client.post(url, auth=auth, json=ids).status_code == 202
        assert client.post(url, auth=auth, json=ids).status_code == 409
        assert signals == [engine]
    session.expire_all()
    assert run.scope == scope and run.selected == [spec.source_id]
    assert run.status == batch.status == "queued" and unrelated.status == "paused"
    assert await run_collection(engine, settings) == run.id
    session.expire_all()
    assert run.status == "completed"
    assert session.scalars(select(Execution)).one().outcome == "not_attempted"


def test_overview_resumes_only_the_displayed_paused_runs_after_click(session, monkeypatch):
    from fastapi.encoders import jsonable_encoder
    from streamlit.testing.v1 import AppTest

    from app.config import ROOT
    from app.main import overview

    data = jsonable_encoder(overview(session))
    runs = [
        dict(id=i, status=status, sources=5, completed=2, failed_or_partial=0)
        for i, status in [(4, "completed"), (3, "paused"), (2, "running"), (1, "paused")]
    ]
    submitted = []

    def api(client, method, url, **kwargs):
        if method == "POST":
            assert url.endswith("/runs/resume")
            submitted.append(kwargs["json"])
            for row in runs:
                if row["id"] in kwargs["json"]:
                    row["status"] = "queued"
            payload = {}
        else:
            assert method == "GET" and url.endswith(("/runs", "/overview"))
            payload = runs if url.endswith("/runs") else data
        return httpx.Response(200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=payload)

    monkeypatch.setattr(httpx.Client, "request", api)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=30).run()
    assert not app.exception and not submitted
    next(b for b in app.button if b.label == "Resume paused searches").click().run()
    assert not app.exception and submitted == [[3, 1]]
    assert not any(b.label == "Resume paused searches" for b in app.button)


def test_website_selection_requires_individual_consent_and_same_url(session, engine, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    spec = pending(session)
    token = "synthetic-key"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    with TestClient(main.api) as client:
        url = "/api/publishers/review"
        auth = ("ecia", token)
        row = dict(source_id=spec.source_id, url=spec.base_url, confirmed=True)
        assert client.get("/api/publishers/expansion").status_code == 401
        assert (
            client.get("/api/publishers/expansion", auth=auth).json()["rows"][0]["id"] == spec.source_id
        )
        for changes, code in [
            ({"confirmed": False}, 422),
            ({"url": "https://unrelated.example.org/"}, 409),
        ]:
            assert client.post(url, auth=auth, json=[row | changes]).status_code == code
        assert client.post(url, auth=auth, json=[row, row]).status_code == 422
        assert (
            client.post(
                url, auth=auth, json=[row], headers={"Origin": "https://outside.example.org"}
            ).status_code
            == 403
        )
        assert client.post(url, auth=auth, json=[row]).status_code == 202
        assert client.post(url, auth=auth, json=[row]).status_code == 409
        assert (
            client.post(
                "/api/publishers/check", json={"action": "retry", "ids": [spec.source_id]}, auth=auth
            ).status_code
            == 409
        )
    assert not session.get(SourceOnboarding, spec.source_id).homepage_approval


def test_lead_score_separates_hiring_evidence_ai_and_identity(session, monkeypatch):
    from app import insights
    from app.registry import employer_for

    employer = employer_for(session, "Synthetic Marine Works", "maritime")
    session.flush()
    lead = dict(
        key="prospect",
        name=employer.name,
        has_review_link=True,
        origin="Directory",
        sector="maritime",
        matches=1,
        vacancies=3,
        status="unregistered",
        possible_overlap=None,
        market="GR",
    )
    monkeypatch.setattr(
        insights,
        "discovery_rows",
        lambda session: [lead.copy(), lead | dict(key="other", possible_overlap="existing")],
    )
    event = dict(event="expansion", attribution="Possible headline match", follow_up="Check source")
    company = dict(
        employer_id=employer.id,
        momentum="Rising",
        recent=5,
        previous=2,
        comparable=4,
        listings=[],
        announcements=[event],
    )
    monkeypatch.setattr(insights, "radar", lambda *a, **kw: {"rows": [company]})
    signal = dict(
        id=42,
        employer_id=employer.id,
        field="Example",
        basis="Second chance",
        url="https://example.org/42",
    )
    monkeypatch.setattr(insights, "role_signals", lambda *a: [signal])
    settings = Settings(
        local_discovery=True,
        local_profile_review=True,
        local_evidence_model="synthetic",
        environment="local",
    )
    first, held = insights.prospect_rows(session, settings)
    assert first["review_score"] == 56 and first["local_signals"] == 1 and not first["developments"]
    assert not held["points"] and held["identity_review"] and held["employer_id"] is None
    assert not held["local_signals"] and not held["momentum"]
    remote = insights.prospect_rows(session, settings.model_copy(update={"environment": "production"}))[
        0
    ]
    assert remote["review_score"] == first["review_score"] and not remote["local_examples"]
    event["attribution"] = "Operator link"
    updated = insights.prospect_rows(session, settings)[0]
    assert updated["review_score"] == 71 and updated["developments"] == [event]
    assert updated["matches"] == first["matches"] and not session.scalar(select(Execution))


def test_feed_review_identifies_supported_method_without_permission(session):
    from app.publisher_plan import expansion_rows

    spec = pending(session)
    entry = session.get(SourceOnboarding, spec.source_id)
    entry.candidate_url = "https://jobs.lever.co/synthetic"
    entry.status = "feed_review"
    (row,) = expansion_rows(session, "local")
    assert row["feed_method"] == "lever" and not row["action"]
    entry.candidate_url = "https://example.org/careers"
    (row,) = expansion_rows(session, "local")
    assert row["feed_method"] == "Needs a supported route"
    assert not entry.feed_approval and session.get(SourcePolicy, spec.source_id).access == "pending"


def test_expansion_dashboard_is_read_only_until_selection(session):
    from streamlit.testing.v1 import AppTest

    from app.publisher_plan import expansion_rows

    spec = pending(session)
    data = {"timezone": "Europe/Athens", "rows": expansion_rows(session, "local")}
    app = AppTest.from_string(
        """
import streamlit as st
from dashboard.publishers import expansion_view
def request(method,path,**kwargs):
    st.session_state["submitted"]=(method,path,kwargs)
    return {"run_id":42,"selected":1}
expansion_view(lambda path:st.session_state["payload"],request)
""",
        default_timeout=30,
    )
    app.session_state["payload"] = data
    app.run()
    assert not app.exception and "submitted" not in app.session_state
    app.multiselect[0].select(spec.source_id).run()
    assert not app.exception and "submitted" not in app.session_state
    next(b for b in app.button if b.label == "Check website evidence once").click().run()
    assert not app.exception
    assert app.session_state["submitted"] == (
        "POST",
        "/publishers/review",
        {"json": [dict(source_id=spec.source_id, url=spec.base_url, confirmed=True)]},
    )
