from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, SourceSpec
from app.db import utcnow
from app.models import Execution, SearchRun, Source
from app.notifications import send
from app.orchestration import enqueue, run_collection
from app.registry import save_source
from collectors import http as safe_http
from collectors.ats import parse_posting
from collectors.http import CollectionError, PublicHTTP
from collectors.registry import ADAPTERS


def test_greenhouse_uses_alone_unique_posting_identifiers():
    common = {"title": "Programme Director", "requisition_id": "REQ01"}
    left = parse_posting(
        "greenhouse", {**common, "id": 13, "absolute_url": "https://example.com/13"}, "Example"
    )
    right = parse_posting(
        "greenhouse", {**common, "id": 14, "absolute_url": "https://example.com/14"}, "Example"
    )
    assert left.requisition != right.requisition
    assert left.evidence["requisition_id"] == right.evidence["requisition_id"]


@pytest.fixture
def pinned(monkeypatch):
    async def address(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)


async def test_smartrecruiters_partial_pagination(pinned):
    spec = SourceSpec(
        source_id="smart",
        name="Fixture",
        adapter="smartrecruiters",
        access_policy="approved_public",
        career_url="https://api.example.com/v1/companies/fixture/postings",
        allowed_hosts=["api.example.com"],
        rate_limit=10,
        options={"employer": "Fixture", "page_size": 1},
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.params["offset"] == "1":
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "totalFound": 2,
                "content": [
                    {
                        "id": "p1",
                        "name": "Director",
                        "postingUrl": "https://example.com/job/p1",
                        "location": {"city": "Athens", "country": "GR"},
                    },
                ],
            },
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        records = await ADAPTERS[spec.adapter].collect(client, spec)
    assert records.pages == 1
    assert len(records.postings) == 1
    assert records.response_status == 503
    assert records.partial_reason == "HTTP 503"


async def test_robots_wildcard_and_rate_limit(pinned):
    spec = SourceSpec(
        source_id="wildcard",
        name="Wildcard",
        access_policy="approved_public",
        career_url="https://careers.example.com/board/one/private",
        allowed_hosts=["careers.example.com"],
        rate_limit=10,
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /board/*/private$")
        return httpx.Response(429, headers={"Retry-After": "180"})

    async with PublicHTTP(Settings(http_retries=2), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CollectionError, match="disallows"):
            await client.get(spec.career_url, spec)
        with pytest.raises(CollectionError, match="429"):
            await client.get("https://careers.example.com/approved", spec)
        with pytest.raises(CollectionError, match="Domain is paused"):
            await client.get("https://careers.example.com/another", spec)


async def test_teamtailor_rss(pinned):
    spec = SourceSpec(
        source_id="teamtailor",
        name="Fixture",
        adapter="teamtailor",
        access_policy="approved_public",
        career_url="https://careers.example.com/jobs.rss",
        allowed_hosts=["careers.example.com"],
        rate_limit=10,
        options={"employer": "Fixture", "page_size": 1},
    )
    item = "<item><title>Engineering Director</title><link>https://careers.example.com/jobs/12</link><guid>12</guid></item>"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        entry = "" if request.url.params.get("offset") else item
        return httpx.Response(
            200, text=f"<rss version='2.0'><channel><title>Careers</title>{entry}</channel></rss>"
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
    assert len(result.postings) == 1
    assert result.pages == 2


async def test_cancelled_and_interrupted_run(engine, session):
    spec = SourceSpec(source_id="manual-seed", name="Manual record", enabled=True)
    save_source(session, spec)
    session.commit()
    run = enqueue(session, source_id=spec.source_id)
    run.cancel_requested = True
    session.commit()
    await run_collection(engine, Settings(), run.id)
    session.expire_all()
    assert session.get(SearchRun, run.id).status == "cancelled"
    assert session.scalar(select(Execution)) is None
    run = enqueue(session, source_id=spec.source_id)
    run.status = "running"
    run_id = run.id
    interrupted = Execution(
        run_id=run_id,
        source_id=spec.source_id,
        outcome="running",
        started_at=utcnow() - timedelta(hours=1),
    )
    session.add(interrupted)
    session.commit()
    await run_collection(engine, Settings(), run_id)
    with Session(engine) as read:
        outcomes = list(
            read.scalars(
                select(Execution.outcome).where(Execution.run_id == run_id).order_by(Execution.id)
            )
        )
        assert outcomes == ["interrupted", "operational_adapter_unavailable"]
        assert read.get(Source, spec.source_id).last_attempt is not None


def test_notifications_no_delivery_without_opt_in(engine):
    assert (
        send(
            engine,
            Settings(smtp_host="smtp.example.org", notification_to="user@example.org"),
            "event",
            "Subject",
            "Body",
        )
        == []
    )
    assert send(engine, Settings(notification_enabled=True), "event", "Subject", "Body") == []
