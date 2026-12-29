import socket
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest
import streamlit as st
from fastapi.testclient import TestClient
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from app.advertisers import DIRECTORIES, Advertiser, catalogue, pending_advertiser
from app.config import ROOT, Settings, SourceSpec
from app.db import utcnow
from app.models import Execution, OnboardingAttempt, Source, SourceOnboarding, SourcePolicy
from app.onboarding import approve_feed, board_spec, pending_checks, record_advertisers, sync_registry
from app.orchestration import enqueue, run_collection
from app.registry import import_registry, is_operational, normalize, registry_specs, save_source
from app.reporting import source_rows
from collectors import http as safe_http
from collectors.base_collector import Collected
from collectors.http import CollectionError, PublicHTTP
from collectors.web import WebCollector


@pytest.fixture(scope="module")
def specs():
    return {s.source_id: s for s in registry_specs()[0]}


def test_catalogue_is_discovery_only_and_reuses_existing_seeds(session, specs):
    seed = save_source(
        session,
        SourceSpec(
            source_id="seed-meadway",
            name="Meadway",
            options={"local_note": "keep"},
        ),
    )
    paused = save_source(
        session,
        specs["bosch-board"].model_copy(
            update={
                "enabled": True,
                "allowed_hosts": ["api.smartrecruiters.com"],
                "access_policy": "approved_public",
            }
        ),
    )
    titan = specs["seed-titan"]
    stored = save_source(
        session,
        titan.model_copy(
            update={
                "options": {
                    **titan.options,
                    "website_research": {"website_url": "https://one-titan.com/"},
                }
            }
        ),
    )
    session.flush()
    import_registry(session)
    entries = {e.source_id: e for e in sync_registry(session)}
    assert not paused.enabled and session.get(SourcePolicy, paused.id).access == "restricted"
    assert entries[paused.id].status == "manual_alert"
    assert entries[stored.id].website_url == titan.base_url
    assert seed.settings["options"]["local_note"] == "keep"
    assert len(catalogue()) >= 180
    for sid, account in catalogue().items():
        source = session.get(Source, sid)
        assert not source.enabled and not is_operational(source)
        assert source.settings["access_policy"] == "pending" and not source.settings["allowed_hosts"]
        assert entries[sid].status == "feed_review" and not entries[sid].feed_approval
        assert pending_advertiser(source, entries[sid])["url"] == account.url
        assert not source.settings["career_url"]
    run = enqueue(session, onboarding_ids=set(catalogue()))
    assert pending_checks(session, run) == (len(catalogue()), [])
    assert not session.scalar(select(Execution.id))
    review = {r["id"]: r for r in source_rows(session)}
    assert review[seed.id]["audit_status"] == "feed_review"
    assert review[seed.id]["candidate_careers_url"] == catalogue()[seed.id].url
    assert review[paused.id]["audit_status"] == "access_restricted"


@pytest.mark.parametrize("sid", ["careernet-gr-826", "careernet-gr-137", "seed-interunity"])
def test_approval_is_bound_to_one_account_and_board(session, specs, sid):
    row = catalogue()[sid]
    source = save_source(session, specs[sid])
    entry = sync_registry(session)[0]
    with pytest.raises(ValueError):
        approve_feed(session, source, row.url + "9", row.lead()["listing"])
    assert not entry.feed_approval
    approve_feed(session, source, row.url, row.lead()["listing"])
    assert entry.status == "validation_ready" and not source.enabled
    spec = board_spec(source, row.url, row.lead()["listing"])
    assert spec.career_url == row.lead()["search_url"]
    assert spec.allowed_hosts == [urlsplit(row.url).hostname]
    assert spec.category == "indexed"
    assert not is_operational(source)
    assert not session.scalar(select(Execution.id))


@pytest.mark.parametrize(
    "board, account",
    [
        ("seed-jobfind", "1"),
        ("marine-careernet-jobs", "1&customer=2"),
        ("seed-careernet-gr", "01"),
        ("other", "123"),
    ],
)
def test_directory_rejects_unreviewed_destinations(board, account):
    with pytest.raises(ValueError):
        Advertiser(board, account, "Fixture", "general", "", "", "2026-12-28")


def test_refresh_selects_parent_boards_only(session, specs):
    from app.main import queue_advertiser_review
    from app.models import SearchRun

    for sid in [*DIRECTORIES, "seed-titan", "careernet-gr-826"]:
        save_source(session, specs[sid])
    session.get(Source, "seed-careernet-gr").enabled = False
    session.commit()
    result = queue_advertiser_review(session)
    assert result["selected"] == 2
    assert queue_advertiser_review(session) == result
    run = session.get(SearchRun, result["run_id"])
    assert set(run.selected) == {"marine-careernet-jobs", "seed-jobfind"}
    assert run.scope["mode"] == "advertiser_review"
    assert not run.scope["full_registry"]


def test_dashboard_approval_is_explicit_and_scoped(monkeypatch):
    advertiser = catalogue()["careernet-gr-826"]
    lead = {**advertiser.lead(), "observation": {"state": "not_seen"}}
    writes = []

    def api(client, method, url, **kwargs):
        if method == "GET":
            assert url.endswith("/onboarding")
            data = (
                []
                if writes
                else [
                    {
                        "id": advertiser.source_id,
                        "name": advertiser.advertiser,
                        "vacancy_publisher": True,
                        "advertiser": lead,
                        "enabled": False,
                    },
                    {
                        "id": advertiser.board,
                        "name": "Marine",
                        "vacancy_publisher": True,
                        "enabled": True,
                    },
                ]
            )
        else:
            assert method == "PUT" and url.endswith(f"/onboarding/{advertiser.source_id}/feed")
            writes.append(kwargs["json"])
            data = {"status": "validation_ready"}
        return httpx.Response(200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=data)

    def select_first(records, **kwargs):
        assert records[0]["Evidence"] == "Earlier evidence only"
        return SimpleNamespace(selection=SimpleNamespace(rows=[0]))

    monkeypatch.setattr(httpx.Client, "request", api)
    monkeypatch.setattr(st, "dataframe", select_first)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=10)
    for key, value in {
        "current_page": "Settings",
        "settings_view": "Advanced",
        "advanced_tool": "Source onboarding",
        "onboarding_view": "Advertiser accounts",
    }.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception and not writes
    assert app.code[0].value == advertiser.url
    app.button[-1].click().run()
    assert not writes and app.error
    app.checkbox[-1].check()
    app.button[-1].click().run()
    assert not app.exception and app.success
    assert writes == [
        {"url": advertiser.url, "evidence_url": DIRECTORIES[advertiser.board], "confirmed": True}
    ]


def test_compare_accounts_submits_only_individual_confirmations(monkeypatch):
    rows = []
    for sid in ("careernet-gr-826", "careernet-gr-2526"):
        row = catalogue()[sid]
        rows.append(
            {
                "id": sid,
                "name": row.advertiser,
                "vacancy_publisher": True,
                "enabled": False,
                "advertiser": {**row.lead(), "observation": {"state": "observed"}},
            }
        )
    writes = []

    def api(client, method, url, **kwargs):
        if method == "GET":
            assert url.endswith("/onboarding")
            data = rows if not writes else []
        else:
            assert method == "POST" and url.endswith("/onboarding/advertisers/approve")
            writes.append(kwargs["json"])
            data = {"approved": 1}
        return httpx.Response(200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=data)

    def compare(records, **kwargs):
        assert kwargs["selection_mode"] == "multi-row"
        return SimpleNamespace(selection=SimpleNamespace(rows=[0, 1]))

    monkeypatch.setattr(httpx.Client, "request", api)
    monkeypatch.setattr(st, "dataframe", compare)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=15)
    for key, value in {
        "current_page": "Settings",
        "settings_view": "Advanced",
        "advanced_tool": "Source onboarding",
        "onboarding_view": "Advertiser accounts",
    }.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception and not writes and len(app.code) == 2
    row = catalogue()["careernet-gr-826"]
    app.checkbox(key=f"confirm-{row.source_id}-{row.url}").check()
    app.button[-1].click().run()
    assert not app.exception and app.success
    assert writes == [
        [
            {
                "source_id": row.source_id,
                "url": row.url,
                "evidence_url": DIRECTORIES[row.board],
                "confirmed": True,
            }
        ]
    ]


def test_absence_preserves_observation_and_conflicts_block_approval(session, specs):
    sid = "careernet-gr-826"
    row = catalogue()[sid]
    source = save_source(session, specs[sid])
    entry = sync_registry(session)[0]
    listing = specs[row.board]
    name = normalize(row.advertiser)
    seen = (name, row.url)
    other = ("other", row.url + "1")
    for links, state in [
        ({seen}, "observed"),
        ({other}, "not_seen"),
        ({seen, ("other", row.url)}, "conflict"),
        ({seen, (name, other[1])}, "conflict"),
        ({other}, "conflict"),
    ]:
        run = enqueue(session)
        record_advertisers(session, run.id, listing, links)
        record_advertisers(session, run.id, listing, links)
        lead = pending_advertiser(source, entry)
        assert lead["observation"]["state"] == state
        assert lead["observation"]["last_seen_utc"] and lead["url"] == row.url
        assert not source.enabled and not entry.feed_approval
    assert len(session.scalars(select(OnboardingAttempt)).all()) == 3
    with pytest.raises(ValueError, match="conflicting"):
        approve_feed(session, source, row.url, DIRECTORIES[row.board])


async def test_only_confirmed_account_can_advance_in_full_search(engine, session, specs, monkeypatch):
    from app import main

    token = "fixture-only-advertiser-approval"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    sid, other = "careernet-gr-826", "careernet-gr-2526"
    for key in (sid, other):
        save_source(session, specs[key])
    sync_registry(session)
    session.commit()
    with TestClient(main.api) as client:
        auth = ("ecia", token)
        rows = client.get("/api/onboarding", auth=auth).json()
        assert all(r["advertiser"] and not r["enabled"] for r in rows)
        lead = next(r["advertiser"] for r in rows if r["id"] == sid)
        path = f"/api/onboarding/{sid}/feed"
        body = {"url": lead["url"], "evidence_url": lead["listing"]}
        assert client.put(path, auth=auth, json=body).status_code == 422
        assert client.put(path, auth=auth, json={**body, "confirmed": True}).status_code == 200
        queue = {r["id"]: r for r in client.get("/api/onboarding", auth=auth).json()}
        assert queue[other]["approved_advertiser"] is None
        assert queue[sid]["approved_advertiser"]["url"] == lead["url"]
        assert not queue[sid]["approved_advertiser"]["operational"]
    requests = []

    async def address(host, port):
        assert host == "marine.careernet.gr"
        return "93.184.215.14"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        requests.append(request.url.params["customer"])
        return httpx.Response(
            200,
            text=f"""
            <div class="clear-filters"><p class="list-group-item-text">{lead["employer"]}</p></div>
            <div class="list-body"><div class="alert-warning">No jobs found with the selected search filters!</div></div>
        """,
        )

    def factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(handler))

    monkeypatch.setattr(safe_http, "public_address", address)
    run = enqueue(session, full_registry=True)
    session.commit()
    await run_collection(engine, Settings(), run.id, client_factory=factory)
    session.expire_all()
    assert requests == ["826", "826"]
    assert session.scalar(select(OnboardingAttempt).filter_by(source_id=sid)).outcome == "validated"
    assert (
        session.scalar(select(Execution).filter_by(source_id=sid)).outcome
        == "successful_with_no_vacancies"
    )
    assert session.scalar(select(Execution).filter_by(source_id=other)).outcome == "not_attempted"
    assert not session.get(Source, other).enabled
    assert not session.get(SourceOnboarding, other).feed_approval
    assert next(r for r in main.onboarding_queue(session) if r["id"] == sid)["approved_advertiser"][
        "operational"
    ]


async def test_dns_failure_and_cooldown_preserve_last_attempt(engine, session, source, monkeypatch):
    async def no_address(host, port):
        raise socket.gaierror()

    monkeypatch.setattr(safe_http, "public_address", no_address)
    settings = Settings(http_retries=1)
    async with PublicHTTP(settings, engine) as client:
        with pytest.raises(CollectionError, match="DNS lookup failed for careers.example.com"):
            await client.get(source.career_url, source)
    current = session.get(Source, source.source_id)
    last = utcnow() - timedelta(minutes=5)
    current.last_attempt = current.last_failure = last
    current.consecutive_failures = 3
    current.circuit_until = utcnow() + timedelta(hours=1)
    run = enqueue(session)
    session.commit()
    await run_collection(engine, settings, run.id)
    session.expire_all()
    assert current.last_attempt == current.last_failure == last
    assert current.consecutive_failures == 3
    assert session.scalar(select(Execution).filter_by(run_id=run.id)).outcome == "not_attempted"


def test_general_invitation_does_not_confirm_an_empty_isea_board(specs):
    spec = specs["isea-careers"]

    def parse(html):
        response = httpx.Response(200, request=httpx.Request("GET", spec.career_url), text=html)
        WebCollector().parse(response, spec, Collected(), 0)

    intro = "<h1>Career opportunities</h1><p>We are constantly looking for talented and creative professionals.</p>"
    with pytest.raises(CollectionError) as error:
        parse(intro)
    assert error.value.outcome == "awaiting_advertisements"
    for html in ("<h1>Career opportunities</h1>", intro + '<a href="/isea-jobs/new.pdf">Call</a>'):
        with pytest.raises(ValueError, match="No structured postings"):
            parse(html)


def test_greek_careernet_empty_requires_an_exact_account_and_no_contradictions(session, specs):
    sid = "careernet-gr-2653"
    account = catalogue()[sid]
    source = save_source(session, specs[sid])
    spec = board_spec(source, account.url, DIRECTORIES[account.board])
    assert 60 <= spec.options["max_pages"] <= 100

    def parse(html):
        response = httpx.Response(200, request=httpx.Request("GET", account.url), text=html)
        result = Collected()
        assert WebCollector().parse(response, spec, result, 0) is None
        return result

    selected = (
        f'<div class="clear-filters"><p class="list-group-item-text">{account.advertiser}</p></div>'
    )
    notice = '<div class="list-body"><div class="alert">Δεν βρέθηκαν θέσεις εργασίας με τα κριτήρια που επιλέξατε! <button>×</button></div></div>'
    assert not parse(selected + notice).postings
    for invalid in [
        notice,
        selected,
        selected + notice + '<h2 class="list-body-title">2 ΘΕΣΕΙΣ ΕΡΓΑΣΙΑΣ</h2>',
    ]:
        with pytest.raises(ValueError):
            parse(invalid)
