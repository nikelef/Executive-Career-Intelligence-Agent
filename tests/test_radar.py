"""Synthetic tests for Greek market signals. No real accounts or personal data."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from sqlalchemy import select
from streamlit.testing.v1 import AppTest

from app.config import ROOT, Settings, SourceSpec
from app.db import utcnow
from app.intelligence import ingest_item
from app.models import (
    CompanyWatch,
    Execution,
    Intelligence,
    Match,
    SearchRun,
    Source,
    SourcePolicy,
    Vacancy,
    VacancyHistory,
)
from app.orchestration import run_collection
from app.radar import headline_company, radar
from app.radar_sources import CATEGORY, CHANNELS, MANUAL, feed_status
from app.ranking import GREECE_BASED
from app.registry import employer_for, save_source
from collectors import http as safe_http
from collectors.base_collector import Collected
from collectors.http import PublicHTTP
from collectors.web import ISSUER_FEED, WebCollector

NOW = datetime(2026, 3, 29, 18)


def signal_feed(session, sid="test-news", country="GR", **kwargs):
    spec = SourceSpec(
        source_id=sid,
        name="Industry example",
        country=country,
        category=CATEGORY,
        sector="industrial",
        adapter="news_rss",
        career_url="https://news.example.org/feed",
        enabled=True,
        allowed_hosts=["news.example.org"],
        access_policy="approved_public",
        collection_method="Public news RSS",
        rate_limit=10,
        **kwargs,
    )
    save_source(session, spec)
    session.flush()
    return spec


def posting(session, when, ref, sid="fixture-board", match=False, **fields):
    employer = employer_for(session, "Example Marine Systems", "maritime")
    url = f"https://example.org/roles/{ref}"
    args = dict(
        employer_id=employer.id,
        company_name=employer.name,
        source_id=sid,
        title=f"Director {ref}",
        normalized_title=f"director {ref}",
        description="Test duties",
        description_hash="example",
        location="Athens",
        published_at=when,
        first_seen=NOW - timedelta(minutes=2),
        last_seen=NOW,
        source_url=url,
        canonical_url=url,
        eligibility=GREECE_BASED,
    )
    v = Vacancy(**(args | fields))
    session.add(v)
    session.flush()
    session.add(
        Match(
            vacancy_id=v.id,
            profile_version="test",
            criteria={"profile_relevant": match},
            lower=50,
            upper=60,
            tier="exploratory",
            gate="eligible",
        )
    )
    session.flush()
    return v


def test_comparison_uses_publication_dates_and_keeps_vacancies_unchanged(session, source):
    # Local midnight at the beginning of 23 March, before the Athens DST change.
    start = datetime(2026, 3, 22, 22)
    posting(session, start - timedelta(hours=2), "older")
    posting(session, start - timedelta(seconds=1), "before", status="withdrawn")
    item = posting(session, start, "first", match=True, seniority="executive")
    for n in range(3):
        posting(session, NOW - timedelta(days=1), str(n))
    posting(session, None, "undated")
    posting(session, NOW + timedelta(days=1), "future")
    posting(session, NOW, "outside", eligibility="greece_excluded")
    posting(session, NOW, "archived", status="superseded")
    posting(session, NOW, "duplicate", source_url=item.source_url + "?utm_source=new")
    ad = posting(session, NOW, "repeated")
    session.add(VacancyHistory(event="reposted", at=NOW, changes={}, vacancy_id=ad.id))
    save_source(
        session,
        SourceSpec(source_id="local-job-alerts", name="Email", category="job_board", adapter="html"),
    )
    posting(session, NOW, "mail", "local-job-alerts")
    session.add(CompanyWatch(employer_id=item.employer_id))
    session.flush()
    session.commit()
    data = radar(session, 7, now=NOW)
    assert data["from_utc"] == start
    (row,) = data["rows"]
    assert (row["previous"], row["recent"], row["matches"], row["executive"]) == (2, 4, 1, 1)
    assert row["momentum"] == "Rising" and row["score"] == 70 and row["watched"]
    assert len(row["baseline"]) == 2 and len(row["listings"]) == 4
    assert not session.dirty and not session.new and not session.scalar(select(Intelligence))
    assert radar(session, 7, now=NOW) == data


def test_uncomparable_postings_are_not_growth(session, source):
    save_source(session, source.model_copy(update={"source_id": "new-board"}))
    for n in range(4):
        posting(session, NOW, str(n), sid="new-board")
    (row,) = radar(session, 7, now=NOW)["rows"]
    assert row["momentum"] == "Cluster" and row["previous"] == 0 and row["comparable"] == 0
    posting(session, NOW - timedelta(days=8), "old")
    (row,) = radar(session, 7, now=NOW)["rows"]
    assert row["momentum"] == "Cluster" and row["previous"] == 1
    assert "Posting growth" not in row["points"]


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Example appoints a new chief operating officer", "executive_change"),
        ("Παραιτηση διευθύνοντος συμβούλου", "executive_change"),
        ("Αλλαγές στη διοίκηση", "reorganisation"),
        ("Ανακοίνωση κατακύρωσης έργου", "project_award"),
        ("Κατακύρωση του έργου", "project_award"),
        ("Example secures new EU grant", "project_award"),
        ("New subsidiary in Athens", "new_operations"),
        ("New factory in Greece", "industrial_facility"),
        ("Example opens a new business unit", "expansion"),
        ("Example announces fleet expansion", "fleet_expansion"),
        ("Rumours of new CEO", None),
        ("Signs MoU to pursue a contract", "partnership_intent"),
        ("Example signs contract addendum", "contract_update"),
        ("Example signs a new contract", "project_award"),
        ("Example reports own shares acquisition", None),
    ],
)
def test_bilingual_signals_do_not_generate_jobs(session, title, expected):
    spec = signal_feed(session)
    item = {"title": title, "url": "https://news.example.org/1", "published_at": utcnow().isoformat()}
    assert ingest_item(session, spec, item) == int(bool(expected))
    session.flush()
    assert session.scalar(select(Intelligence.event_type)) == expected
    assert session.scalar(select(Vacancy)) is None
    assert not ingest_item(session, spec, item)
    assert not ingest_item(session, spec, item | {"url": "javascript:run()"})


def test_announcements_separate_origin_and_name_inference(session):
    spec = signal_feed(session, country=None)
    company = employer_for(session, "Example Marine", "maritime")
    local = signal_feed(session, "test-private", options={"local_only": True})
    now = utcnow()
    for i, (feed, title, days) in enumerate(
        [
            (spec, "Example Marine wins contract in Sweden", 1),
            (spec, "Example Marine wins contract in Athens", 8),
            (spec, "Example Marine wins contract in Piraeus", 32),
            (spec, "Example Marine wins contract in Thessaloniki", -1),
            (local, "Expansion news and new CEO", 1),
        ]
    ):
        assert ingest_item(
            session,
            feed,
            dict(
                title=title,
                url=f"https://news.example.org/article/{i}",
                published_at=(now - timedelta(days=days)).isoformat(),
            ),
        )
    session.commit()
    data = radar(session, 7)
    assert len(data["announcements"]) == 2
    (row,) = data["rows"]
    assert row["employer_id"] == company.id and row["recent"] == 0
    assert row["announcements"][0]["attribution"] == "Possible headline match"
    assert row["points"]["Announcement"] == 15
    assert session.scalar(select(Intelligence.employer_id)) is None
    assert len(radar(session, 7, environment="production")["announcements"]) == 1
    assert headline_company("Example Marine opens a branch", {"example marine": {1, 2}}) is None
    assert (
        headline_company("Example Marine and Another Group announce new CEO", {"example marine": {1}})
        is None
    )
    assert not session.scalar(select(Vacancy))


def test_radar_endpoints_and_manual_citations(engine, session, monkeypatch):
    from app import main

    feed = signal_feed(session)
    company = employer_for(session, "Fixture Manufacturing", "industrial")
    assert ingest_item(
        session,
        feed,
        dict(
            title="Manufacturing plant opens new office",
            url="https://news.example.org/open",
            published_at=utcnow().isoformat(),
        ),
    )
    session.commit()
    event = session.scalar(select(Intelligence))
    facts = event.facts.copy()
    token = "fake-local-radar-test"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(auth_token=token))
    with TestClient(main.api, base_url="http://127.0.0.1") as client:
        assert client.get("/api/radar").status_code == 401
        client.auth = ("ecia", token)
        assert client.get("/api/radar?days=11").status_code == 422
        assert not client.get("/api/radar").json()["rows"]
        path = f"/api/radar/announcements/{event.id}/company"
        assert client.put(path, json={"employer_id": 99999}).status_code == 422
        assert client.put(path, json={"employer_id": company.id}).status_code == 200
        assert client.get("/api/radar").json()["rows"][0]["points"]["Announcement"] == 25
        assert client.put(path, json={"employer_id": None}).status_code == 200
        url = "/api/radar/announcements"
        data = {
            "headline": "Greek plant expansion",
            "channel": CHANNELS[0],
            "event": "expansion",
            "url": "https://company.example.org/release",
            "sector": "industrial",
            "published": datetime.now(ZoneInfo("Europe/Athens")).date().isoformat(),
            "employer_id": company.id,
            "confirmed": True,
        }
        for change in (
            {"url": "file:///local"},
            {"url": "https://secret@company.example.org/"},
            {"url": "https://news.example.org/open?utm_source=another"},
            {"confirmed": False},
            {"event": "new_job"},
            {"published": "2099-01-01"},
            {"published": "2000-01-01"},
        ):
            assert client.post(url, json=data | change).status_code == 422
        assert (
            client.post(url, headers={"Origin": "http://other.example.org"}, json=data).status_code
            == 403
        )
        created = client.post(url, json=data)
        assert created.status_code == 201
        key = created.json()["id"]
        assert (
            client.post(url, json=data | {"url": data["url"] + "?utm_source=repost"}).status_code == 422
        )
        assert client.get("/api/radar").json()["rows"][0]["announcements"][0]["manual"]
        assert client.delete(f"{url}/{event.id}").status_code == 404
        assert client.delete(f"{url}/{key}").status_code == 200
        assert not client.get("/api/radar").json()["rows"]
    session.expire_all()
    assert event.facts == facts and event.employer_id is None
    assert not session.get(Source, MANUAL).enabled
    assert not session.get(SourcePolicy, MANUAL).allowed_hosts
    assert not session.scalar(select(Vacancy)) and not session.scalar(select(SearchRun))


def test_refresh_is_scoped_and_coalesces(engine, session, source, monkeypatch):
    from app import main

    approved = signal_feed(session)
    blocked = signal_feed(session, "other")
    session.get(SourcePolicy, blocked.source_id).access = "pending"
    signal_feed(session, "seed-diavgeia")
    session.commit()
    assert [s["id"] for s in feed_status(session, "local") if s["ready"]] == [approved.source_id]
    token = "fake-refresh-token"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(auth_token=token))
    with TestClient(main.api, base_url="http://127.0.0.1") as client:
        client.auth = ("ecia", token)
        r = client.post("/api/radar/refresh")
        assert r.status_code == 202 and r.json()["selected"] == 1
        assert client.post("/api/radar/refresh").json() == r.json()
    (run,) = session.scalars(select(SearchRun)).all()
    assert run.selected == [approved.source_id] and run.scope["mode"] == "radar_refresh"
    assert not session.scalar(select(Execution))


def rss(title="Issuer Announcements", host="athens.euronext.com"):
    return f"""<rss version="2.0"><channel><title>{title}</title><item>
      <title>Example opens new office in Greece</title><link>https://{host}/a</link>
      <pubDate>Mon, 14 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"""


def test_issuer_feed_identity_and_dates():
    spec = SourceSpec(
        source_id="seed-athens-exchange", name="Exchange", adapter="news_rss", career_url=ISSUER_FEED
    )

    def parse(url, xml):
        result = Collected()
        WebCollector().parse(
            httpx.Response(200, request=httpx.Request("GET", url), text=xml), spec, result, 0
        )
        return result

    for url in (ISSUER_FEED, ISSUER_FEED + "?date=2026-12-28T15:00:00Z"):
        assert len(parse(url, rss()).items) == 1
    for url, xml in [
        (ISSUER_FEED + "?other=1", rss()),
        (ISSUER_FEED + "?date=invalid", rss()),
        (ISSUER_FEED + "/other", rss()),
        (ISSUER_FEED, rss("Other")),
        (ISSUER_FEED, rss(host="other.example.org")),
        (ISSUER_FEED, rss().replace("Mon, 14 Dec 2026 10:00:00 GMT", "")),
    ]:
        with pytest.raises(ValueError):
            parse(url, xml)


async def test_feed_collection_records_evidence_without_vacancies(engine, session, monkeypatch):
    from app.orchestration import enqueue

    spec = signal_feed(session)

    async def address(host, port):
        assert host == "news.example.org"
        return "93.184.215.14"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.url.path == "/feed"
        return httpx.Response(200, text=rss("Example", "news.example.org"))

    def factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(handler))

    monkeypatch.setattr(safe_http, "public_address", address)
    for count in (1, 0):
        run = enqueue(session, source_ids={spec.source_id}, mode="radar_refresh")
        session.commit()
        await run_collection(engine, Settings(), run.id, client_factory=factory)
        session.expire_all()
        result = session.scalar(select(Execution).filter_by(run_id=run.id))
        assert result.outcome == "successful_with_no_vacancies"
        assert (
            result.stats["feed_entries"] == 1
            and result.stats["intelligence_or_discovery_items"] == count
        )
        assert not result.inserted and not result.discovered
        assert not session.scalar(select(Vacancy))
    assert len(session.scalars(select(Intelligence)).all()) == 1


def test_radar_ui_read_only_navigation(session, source, monkeypatch):
    for n in range(3):
        posting(session, NOW, str(n))
    data = jsonable_encoder(radar(session, 7, now=NOW))

    def api(client, method, url, **kwargs):
        assert method == "GET"
        if url.endswith("/radar"):
            payload = data
        else:
            assert url.endswith("/watchlist")
            payload = {"companies": []}
        return httpx.Response(200, headers={"X-ECIA-Vacancy-Scope": "greece_based"}, json=payload)

    monkeypatch.setattr(httpx.Client, "request", api)
    app = AppTest.from_file(ROOT / "dashboard" / "streamlit_app.py", default_timeout=30)
    app.session_state["current_page"] = "Opportunities"
    app.session_state["opportunity_view"] = "Hiring radar"
    app.run()
    assert not app.exception and len(app.dataframe) == 2
    for section in ("Announcements", "Add citation", "Companies"):
        app.radio(key="radar-view").set_value(section).run()
        assert not app.exception
