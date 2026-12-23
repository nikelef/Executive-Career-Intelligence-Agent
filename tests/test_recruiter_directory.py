from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, SourceSpec
from app.models import SearchRun, Source, SourceOnboarding, SourcePolicy
from app.onboarding import approve_homepage, board_spec, pending_recruiter, review_details, sync_registry
from app.registry import import_registry, is_recruiter, save_source
from app.source_websites import import_website_snapshot
from collectors.base_collector import Collected
from collectors.web import WebCollector

FEED = "https://flagshipmgt.com/?feed=job_feed"
BOARD = "https://flagshipmgt.com/jobs/"
ITEM = """<item>
    <title>Operations Lead</title><link>https://flagshipmgt.com/job/example/</link>
    <pubDate>Mon, 14 Dec 2026 10:00:00 +0200</pubDate>
    <job_listing:location>Athens, Greece</job_listing:location>
    <description>Marine operations</description>
</item>"""


def parse_feed(source, items=ITEM, title="Flagship Management"):
    xml = f"""<rss version="2.0" xmlns:job_listing="https://example.org/jobs">
        <channel><title>{title}</title>{items}</channel></rss>"""
    response = httpx.Response(200, text=xml, request=httpx.Request("GET", FEED))
    result = Collected()
    WebCollector().parse(response, board_spec(source, FEED, BOARD), result, 0)
    return result.postings


def test_recruiter_rss_requires_exact_source_and_feed(session):
    source = save_source(
        session, SourceSpec(source_id="seed-flagship-management", name="Flagship Management")
    )
    other = save_source(session, SourceSpec(source_id="seed-other", name="Other"))
    entry = sync_registry(session, {source.id})[0]
    assert entry.status == "validation_ready" and not source.enabled
    spec = board_spec(source, FEED, BOARD)
    assert spec.allowed_hosts == ["flagshipmgt.com"] and spec.options["local_only"]
    for target, link in [(other, FEED), (source, FEED + "&foo=1"), (source, BOARD)]:
        with pytest.raises(ValueError):
            board_spec(target, link, BOARD)
    (job,) = parse_feed(source)
    assert job.location == "Athens, Greece"
    assert job.published_at == datetime(2026, 12, 14, 8)
    assert job.company == source.name and job.url.endswith("/job/example/")
    assert parse_feed(source, ITEM.replace("Athens, Greece", ""))[0].location is None
    for invalid in (
        "",
        ITEM * 2,
        ITEM.replace("flagshipmgt.com", "flagshipmgt.com.example.org"),
        ITEM.replace("/job/", "/blog/"),
        ITEM.replace("pubDate", "other"),
    ):
        with pytest.raises(ValueError):
            parse_feed(source, invalid)
    with pytest.raises(ValueError):
        parse_feed(source, title="News")
    assert not source.enabled and not source.operational_at


def test_directory_preserves_operator_choice_and_access_policy(session):
    source = save_source(
        session, SourceSpec(source_id="seed-flagship-management", name="Flagship Management")
    )
    approve_homepage(session, source, BOARD, BOARD)
    restricted = save_source(
        session, SourceSpec(source_id="seed-lmw", name="LMW", access_policy="restricted")
    )
    entries = {item.source_id: item for item in sync_registry(session)}
    assert entries[source.id].status == "discovery_ready"
    assert entries[restricted.id].status == "manual_alert"
    assert not entries[source.id].feed_approval and not entries[restricted.id].feed_approval


def test_jobs_archive_checks_its_channel_and_uses_explicit_location_only(session):
    source = save_source(session, SourceSpec(source_id="seed-mrg-global", name="MRG Global"))
    entry = sync_registry(session)[0]
    archive = "https://jobs.mrgglobal.com/jobs/"
    feed = archive + "feed/"
    assert entry.status == "validation_ready" and entry.candidate_url == feed
    spec = board_spec(source, feed, archive)
    assert spec.allowed_hosts == ["jobs.mrgglobal.com"]
    assert spec.options["local_only"]

    def parse(channel, link):
        body = f"""<rss version="2.0"><channel><title>Jobs Archive - Search Opportunities</title>
        <link>{channel}</link><item><title>Facilities lead</title><link>{link}</link>
        <pubDate>Sat, 19 Dec 2026 07:00:00 GMT</pubDate>
        <description>The firm has offices in Greece.</description></item></channel></rss>"""
        result = Collected()
        response = httpx.Response(200, text=body, request=httpx.Request("GET", feed))
        WebCollector().parse(response, spec, result, 0)
        return result.postings

    listing = archive + "facilities-lead-5001/"
    (job,) = parse(archive, listing)
    assert job.location is None and not source.enabled
    with pytest.raises(ValueError):
        parse("https://jobs.mrgglobal.com/news/", listing)
    with pytest.raises(ValueError):
        parse(archive, archive + "blog/")


def test_directory_bootstraps_without_assuming_collection(session):
    import_registry(session)
    import_website_snapshot(session)
    sync_registry(session)
    for source_id in (
        "seed-lmw",
        "seed-speakit",
        "seed-hatzi-filax-group",
        "seed-cross-border-talents",
        "seed-next-job-abroad",
    ):
        source = session.get(Source, source_id)
        entry = session.get(SourceOnboarding, source_id)
        assert is_recruiter(source) and pending_recruiter(source, entry)
        assert entry.status == "validation_ready" and not source.operational_at
        spec = board_spec(source, entry.candidate_url, entry.feed_approval["evidence_url"])
        assert spec.allowed_hosts == ["apply.workable.com"]
        assert spec.options["widget_name"] == source.name
    careerstream = session.get(SourceOnboarding, "seed-careerstream-maritime")
    assert careerstream.status == "manual_alert" and "careerstream.gr" not in careerstream.website_url
    assert not careerstream.feed_approval and not careerstream.homepage_approval
    assert session.get(SourceOnboarding, "seed-irc").status == "excluded"
    manual = session.get(SourceOnboarding, "seed-kestria")
    manual.disposition = {"status": "manual_alert", "reason": "Operator review"}
    manual = sync_registry(session, {manual.source_id})[0]
    assert manual.reason == "Operator review" and manual.status == "manual_alert"
    assert manual.candidate_url == "https://kestria.com/contact-candidate/"
    assert not manual.feed_approval
    foreign = session.get(SourceOnboarding, "seed-actalent")
    assert foreign.status == "feed_review" and not foreign.feed_approval
    assert foreign.candidate_url.startswith("https://careers.actalentservices.com/")
    assert review_details(foreign)["permission_required"]
    for sid in ("brunel", "navis-consulting", "kuiper", "oj-crew", "taylor-hopkinson", "robert-half"):
        reviewed = session.get(SourceOnboarding, "seed-" + sid)
        assert reviewed.status == "manual_alert" and not reviewed.feed_approval
        assert review_details(reviewed)["reviewed_on"] == "2026-12-22"
    assert review_details(reviewed)["alert_url"].endswith("/job-alerts")
    reviewed.candidate_url = "https://example.org/new"
    assert not review_details(reviewed)
    # Local, individual decisions take precedence over the directory.
    agency = session.get(Source, "seed-aims-international")
    approve_homepage(session, agency, "https://example.org/", "https://example.org/policy")
    assert sync_registry(session, {agency.id})[0].status == "discovery_ready"
    practice = session.get(SourceOnboarding, "seed-icap-shipping")
    assert not practice.shared_source_id
    provider = session.get(Source, "seed-icap-executive-search")
    provider.enabled = True
    session.flush()
    assert sync_registry(session, {practice.source_id})[0].shared_source_id == provider.id


def test_market_search_is_separate_from_pending_checks(engine, session, monkeypatch):
    from app import main

    token = "test-recruiter-market"
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(main, "settings", Settings(auth_token=token))
    for sid, category, country in (
        ("local-agency", "recruiter", "GR"),
        ("international", "executive_search", None),
        ("foreign", "recruiter", "FR"),
        ("blocked", "recruiter", "GR"),
        ("employer", "employer", "GR"),
        ("manual", "recruiter", None),
    ):
        save_source(
            session,
            SourceSpec(
                source_id=sid,
                name=sid,
                category=category,
                country=country,
                enabled=sid != "manual",
                adapter="html",
                career_url="https://example.org/jobs",
                access_policy="approved_public",
                allowed_hosts=["example.org"],
            ),
        )
    session.flush()
    session.get(SourcePolicy, "blocked").access = "restricted"
    sync_registry(session)
    session.commit()
    with TestClient(main.api, base_url="http://127.0.0.1") as client:
        auth = ("ecia", token)
        rows = {r["id"]: r for r in client.get("/api/onboarding", auth=auth).json()}
        assert not rows["employer"]["recruiter"]
        assert rows["local-agency"]["recruiter"] and not rows["local-agency"]["last_success_utc"]
        for market, expected in (
            ("greece", {"local-agency"}),
            ("international", {"international", "foreign"}),
            ("all", {"international", "foreign", "local-agency"}),
        ):
            response = client.post(
                "/api/onboarding/recruiters/search", params={"market": market}, auth=auth
            )
            assert response.status_code == 202
            run = session.get(SearchRun, response.json()["run_id"])
            assert set(run.selected) == expected
            assert run.scope["mode"] == "recruiter_search" and not run.scope["full_registry"]
            again = client.post(
                "/api/onboarding/recruiters/search", params={"market": market}, auth=auth
            )
            assert again.json()["run_id"] == run.id
        assert (
            client.post("/api/onboarding/recruiters/search?market=unknown", auth=auth).status_code == 422
        )
