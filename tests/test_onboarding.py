import httpx
import pytest
from sqlalchemy import select

from app.config import Settings, SourceSpec
from app.db import utcnow
from app.models import Execution, OnboardingAttempt, Source, SourceOnboarding, Vacancy
from app.onboarding import approve_feed, approve_homepage, board_spec, sync_registry
from app.orchestration import enqueue, run_collection
from app.registry import save_source
from app.reporting import generate
from app.source_websites import WebsiteLead, apply_website
from collectors import http as safe_http
from collectors.http import PublicHTTP


async def test_full_search_reviews_every_entry_and_collects_validated_feeds(
    engine, session, source, monkeypatch
):
    async def public_address(host, port):
        assert host in {
            "apply.workable.com",
            "company.example",
            "www.company.example",
            "careers.example.com",
        }
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", public_address)
    north = save_source(session, SourceSpec(source_id="seed-north", name="North Engineering"))
    private = save_source(session, SourceSpec(source_id="seed-private", name="Private Board"))
    homepage = save_source(session, SourceSpec(source_id="seed-homepage", name="Company"))
    unreviewed = save_source(
        session,
        SourceSpec(source_id="seed-unknown", name="Unknown", base_url="https://unknown.example/"),
    )
    assert unreviewed is not None
    approve_feed(session, north, "https://apply.workable.com/north/", "https://company.example/")
    approve_feed(session, private, "https://apply.workable.com/private/", "https://company.example/")
    apply_website(
        homepage,
        WebsiteLead(
            "Company",
            "https://company.example/",
            "https://company.example/",
            "Company",
            "first_party",
            "https://apply.workable.com/another/",
        ),
    )
    approve_homepage(session, homepage, "https://company.example/", "https://company.example/about")
    run = enqueue(session, full_registry=True, mode="manual_registry")
    session.commit()
    run_id = run.id
    seen = []

    def request_handler(request):
        seen.append((request.headers["Host"], request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.headers["Host"] == "company.example":
            return httpx.Response(301, headers={"Location": "https://www.company.example/"})
        if request.headers["Host"] == "www.company.example":
            return httpx.Response(200, text='<a href="https://apply.workable.com/another/">Careers</a>')
        if request.headers["Host"] == "careers.example.com":
            return httpx.Response(200, json={"jobs": []})
        if request.url.path.endswith("/private"):
            return httpx.Response(403)
        assert request.url.path.endswith("/north"), request.url
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "title": "Engineering Director",
                        "shortcode": "ABC",
                        "url": "https://apply.workable.com/north/j/ABC/",
                        "country": "Greece",
                        "city": "Athens",
                        "published_on": utcnow().isoformat(),
                        "description": "Deliver and supervise technical projects.",
                    }
                ]
            },
        )

    def client_factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(request_handler))

    await run_collection(engine, Settings(), run_id, client_factory=client_factory)
    session.expire_all()
    entries = {item.source_id: item for item in session.scalars(select(SourceOnboarding))}
    assert len(entries) == 5
    assert entries["seed-unknown"].status == "review_website"
    assert entries["seed-homepage"].status == "feed_review"
    assert entries["seed-homepage"].candidate_url == "https://apply.workable.com/another/"
    assert entries["seed-north"].status == "daily_operational"
    assert entries["seed-private"].status == "validation_blocked"
    assert not session.get(Source, "seed-private").enabled
    assert (
        session.scalar(select(Vacancy).where(Vacancy.source_id == "seed-north")).eligibility
        == "greece_based"
    )
    assert run.scope["onboarding"] == {
        "registry_reviewed": 5,
        "homepages_checked": 1,
        "homepages_reached": 1,
        "homepages_with_leads": 1,
        "feeds_checked": 2,
        "feeds_validated": 1,
    }
    results = {
        r.source_id: r for r in session.scalars(select(Execution).where(Execution.run_id == run_id))
    }
    assert results["seed-north"].outcome == "successful_with_vacancies"
    assert results["seed-homepage"].outcome == "not_attempted"
    assert len(session.scalars(select(OnboardingAttempt)).all()) == 3
    homepage_check = session.scalar(
        select(OnboardingAttempt).where(OnboardingAttempt.phase == "homepage")
    )
    assert homepage_check.details["homepage"] == "https://www.company.example/"
    assert homepage_check.details["canonical_redirects"][0]["to"] == "https://www.company.example"
    assert (
        "latest full search reviewed 5 registry entries"
        in generate(session, "Europe/Athens", save=False).markdown
    )

    # Recovery of the same run keeps both onboarding and collection deduplicated.
    run.status = "running"
    session.commit()
    before = len(seen)
    await run_collection(engine, Settings(), run_id, client_factory=client_factory)
    assert len(seen) == before
    assert len(session.scalars(select(OnboardingAttempt)).all()) == 3


def test_board_approval_uses_exact_supported_hosts_and_scope(session):
    item = save_source(session, SourceSpec(source_id="seed-test", name="Test"))
    evidence = "https://company.example/careers"
    spec = board_spec(item, "https://jobs.eu.lever.co/test/", evidence)
    assert spec.career_url == "https://api.eu.lever.co/v0/postings/test"
    assert spec.allowed_hosts == ["api.eu.lever.co", "jobs.eu.lever.co"]
    european_greenhouse = board_spec(item, "https://job-boards.eu.greenhouse.io/test", evidence)
    assert (
        european_greenhouse.career_url
        == "https://boards-api.greenhouse.io/v1/boards/test/jobs?content=true"
    )
    assert "job-boards.eu.greenhouse.io" in european_greenhouse.allowed_hosts
    for bad in (
        "https://apply.workable.com.example.net/test",
        "https://apply.workable.com/a/j/job",
        "http://127.0.0.1/test",
        "https://user@apply.workable.com/test",
    ):
        with pytest.raises(ValueError):
            board_spec(item, bad, evidence)
    assert not item.enabled
    assert sync_registry(session)[0].status == "find_website"


@pytest.mark.parametrize(
    ("reason", "redirects_reviewed", "status"),
    [
        ("Destination host www.company.example is outside source policy", False, "discovery_ready"),
        ("Destination host www.company.example is outside source policy", True, "discovery_blocked"),
        ("Destination host unrelated.example is outside source policy", False, "discovery_blocked"),
        ("robots.txt disallows this path", False, "discovery_blocked"),
    ],
)
def test_reviewed_homepages_retry_legacy_alias_blocks_only(session, reason, redirects_reviewed, status):
    source = save_source(session, SourceSpec(source_id="seed-alias", name="Alias"))
    entry = approve_homepage(session, source, "https://company.example/", "https://company.example/")
    entry.status, entry.reason = "discovery_blocked", reason
    discovery = {"approval_at_utc": entry.homepage_approval["at_utc"], "reason": reason}
    if redirects_reviewed:
        discovery["canonical_redirects"] = []
    source.settings = {
        **source.settings,
        "options": {**source.settings["options"], "career_discovery": discovery},
    }
    assert sync_registry(session)[0].status == status
