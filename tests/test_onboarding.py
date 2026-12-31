import httpx
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings, SourceSpec
from app.models import Execution, OnboardingAttempt, SearchRun, Source, SourceOnboarding, Vacancy
from app.onboarding import (
    advance_registry,
    approve_feed,
    approve_homepage,
    board_spec,
    record_advertisers,
    sync_registry,
)
from app.orchestration import enqueue, run_collection
from app.registry import save_source
from app.reporting import generate
from app.source_websites import WebsiteLead, apply_website
from collectors import http as safe_http
from collectors.http import PublicHTTP
from collectors.jobfind import DIRECTORY, PROFILE, account_links, collect_jobfind
from collectors.web import careernet_advertisers


def test_careernet_leads_require_one_numeric_account_and_individual_approval(session):
    source = save_source(
        session,
        SourceSpec(source_id="seed-aegean-bulk", name="Aegean Bulk", country="GR"),
    )
    index = SourceSpec(
        source_id="marine-careernet-jobs", name="Marine", career_url="https://marine.careernet.gr/jobs"
    )
    run = enqueue(session)
    html = """
        <a href="/jobs/all?customer=4123">Aegean Bulk Co. Inc. (2)</a>
        <a href="/jobs?customer=4123">AEGEAN BULK CO INC</a>
        <a href="/jobs?customer=250">AEGEAN</a>
        <a href="//other.example/jobs?customer=345">Aegean Bulk</a>
        <a href="/jobs?customer=unverified">Aegean Bulk</a>
        <a href="/jobs?customer=100&page=3">Aegean Bulk</a>"""
    links = careernet_advertisers(BeautifulSoup(html, "lxml"), index.career_url)
    assert len(links) == 2
    assert not careernet_advertisers(BeautifulSoup(html, "lxml"), "https://other.example/jobs")
    other = "https://marine.careernet.gr/jobs?customer=4321"
    record_advertisers(session, run.id, index, links | {("aegean bulk", other)})
    assert not source.settings["options"].get("careernet_candidate")
    record_advertisers(session, run.id, index, links)
    record_advertisers(session, run.id, index, links)
    entry = sync_registry(session)[0]
    assert entry.candidate_url == "https://marine.careernet.gr/jobs?customer=4123"
    assert entry.status == "feed_review" and not source.enabled and not entry.feed_approval
    assert len(session.scalars(select(OnboardingAttempt)).all()) == 1
    with pytest.raises(ValueError, match="observed"):
        approve_feed(session, source, other, index.career_url)
    approve_feed(session, source, entry.candidate_url, index.career_url)
    spec = board_spec(source, entry.candidate_url, index.career_url)
    assert spec.options["employer"] == "Aegean Bulk Co. Inc."
    assert spec.options["careernet_account"] and spec.category == "indexed"
    assert spec.allowed_hosts == ["marine.careernet.gr"]
    assert entry.status == "validation_ready" and not source.enabled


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
    assert session.scalar(select(Vacancy).where(Vacancy.source_id == "seed-north")).published_at is None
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
    feed_check = session.scalar(
        select(OnboardingAttempt).where(OnboardingAttempt.source_id == "seed-north")
    )
    assert feed_check.details["postings_with_date_location_url"] == 0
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


async def test_recruiter_check_visits_only_approved_pending_sources_in_selected_market(
    engine, session, monkeypatch
):
    from app import main

    monkeypatch.setattr(main, "engine", engine)
    token = "recruiter-test-authentication-token"
    monkeypatch.setattr(main, "settings", Settings(environment="production", auth_token=token))
    for source_id, category, country in (
        ("greek-firm", "recruiter", "GR"),
        ("foreign-firm", "executive_search", None),
        ("unapproved-firm", "recruiter", "GR"),
        ("greek-board", "job_board", "GR"),
    ):
        source = save_source(
            session, SourceSpec(source_id=source_id, name=source_id, category=category, country=country)
        )
        if source_id != "unapproved-firm":
            url = f"https://{source_id}.example/"
            approve_homepage(session, source, url, url)
    sync_registry(session)
    session.commit()
    with TestClient(main.api) as client:
        auth = ("ecia", token)
        queue = {row["id"]: row for row in client.get("/api/onboarding", auth=auth).json()}
        assert not queue["greek-board"]["pending_recruiter"]
        assert queue["unapproved-firm"]["pending_recruiter"]
        greek_run = client.post("/api/onboarding/recruiters/check?market=greece", auth=auth).json()[
            "run_id"
        ]
        foreign_run = client.post(
            "/api/onboarding/recruiters/check?market=international", auth=auth
        ).json()["run_id"]
    assert session.get(SearchRun, greek_run).selected == ["greek-firm"]
    assert session.get(SearchRun, foreign_run).selected == ["foreign-firm"]

    async def public_address(host, port):
        assert host == "greek-firm.example"
        return "93.184.215.14"

    def request_handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text='<a href="/opportunities">Open positions</a>')

    def client_factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(request_handler))

    monkeypatch.setattr(safe_http, "public_address", public_address)
    await run_collection(engine, Settings(), greek_run, client_factory=client_factory)
    session.expire_all()
    attempt = session.scalars(select(OnboardingAttempt)).one()
    assert (attempt.source_id, attempt.phase) == ("greek-firm", "homepage")
    assert session.get(SearchRun, greek_run).scope["onboarding"]["homepages_checked"] == 1
    assert not session.get(Source, "greek-firm").enabled


async def test_jobfind_directory_discovery_requires_a_separate_publisher_review(
    session, engine, monkeypatch
):
    async def address(host, port):
        assert host == "www.jobfind.gr"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)
    directory = save_source(
        session,
        SourceSpec(
            source_id="seed-jobfind",
            name="Jobfind",
            country="GR",
            category="recruiter",
            adapter="html",
            enabled=True,
            access_policy="approved_public",
            career_url="https://www.jobfind.gr/JobAds/",
            allowed_hosts=["www.jobfind.gr"],
            rate_limit=10,
        ),
    )
    target = save_source(
        session, SourceSpec(source_id="seed-aegean-bulk", name="Aegean Bulk", country="GR")
    )
    account = "00000000-0000-0000-0000-000000000001"
    link = f'<a class="brand" href="/Companies/View/GR/Etaireies/{account}">Aegean Bulk (3)</a>'
    other = link.replace("000001", "000002")
    html = '<h1 class="sectiontitleextra">Θέσεις Εργασίας ανά Εταιρεία</h1>' + link
    html += other.replace('href="/', 'href="https://another.example/')
    directory_page = html + other

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.url.path == httpx.URL(DIRECTORY).path
        return httpx.Response(200, text=directory_page)

    async with PublicHTTP(Settings(), engine, httpx.MockTransport(handler)) as client:
        for expected in [2, 1]:
            run = enqueue(session, full_registry=True, source_id=directory.id)
            session.commit()
            await advance_registry(engine, client, run.id)
            session.expire_all()
            attempt = session.scalar(
                select(OnboardingAttempt).filter_by(run_id=run.id, phase="advertisers")
            )
            assert attempt.details == {"accounts": expected}
            assert not target.enabled
            if expected == 2:
                assert "jobfind_candidate" not in target.settings["options"]
                directory_page = html

    entry = session.get(SourceOnboarding, target.id)
    assert entry.status == "feed_review" and entry.candidate_url == PROFILE + account
    assert not entry.feed_approval and not session.scalars(select(Execution)).all()
    with pytest.raises(ValueError, match="not been reviewed"):
        approve_feed(session, target, entry.candidate_url + "0", DIRECTORY)
    approve_feed(session, target, entry.candidate_url, DIRECTORY)
    spec = board_spec(target, entry.candidate_url, DIRECTORY)
    assert spec.options["jobfind_advertisers"] == ["Aegean Bulk"]
    assert spec.career_url.endswith("?bg=" + account + "/")
    assert not target.enabled and entry.status == "validation_ready"


def test_jobfind_empty_search_requires_named_account_and_explicit_empty_message():
    title = '<h1 class="sectiontitlejobslist">Νέες Θέσεις Εργασίας MILTECH HELLAS</h1>'
    empty = '<span class="fs18"><strong>Δεν βρέθηκαν αποτελέσματα για την αναζήτηση σας!</strong></span>'
    assert account_links(title + empty, "MILTECH HELLAS") == []
    with pytest.raises(safe_http.CollectionError, match="explicit empty"):
        account_links(title, "MILTECH HELLAS")
    with pytest.raises(ValueError, match="employer filter"):
        account_links(title + empty, "Another advertiser")
    with pytest.raises(ValueError, match="another page"):
        account_links(title + empty + '<a href="?pageid=2" class="gtnext"></a>', "MILTECH HELLAS")
    with pytest.raises(safe_http.CollectionError):
        account_links(title + empty + '<div class="jobitem"></div>', "MILTECH HELLAS")


async def test_jobfind_group_requires_attribution_on_each_ad(session, monkeypatch):
    async def address(host, port):
        assert host == "www.jobfind.gr"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)
    source = save_source(
        session,
        SourceSpec(source_id="seed-icap-executive-search", name="ICAP Executive Search", country="GR"),
    )
    approval = sync_registry(session)[0].feed_approval
    spec = board_spec(source, approval["board_url"], approval["evidence_url"])
    spec.rate_limit = 1000
    path = "/JobAd/View/GR/Theseis_Ergasias/00000000-0000-0000-0000-00000000000"
    heading = '<h1 class="sectiontitlejobslist">Νέες Θέσεις Εργασίας ICAP OUTSOURCING SOLUTIONS <span class="counter">(2)</span></h1>'
    cards = [
        f'<div class="jobitem"><h3 class="title"><a href="{path}{i}/">Role {i}</a></h3></div>'
        for i in [1, 2]
    ]
    for invalid in [cards[0], cards[0] * 2, "".join(cards).replace(path, "https://example.org/")]:
        with pytest.raises(ValueError):
            account_links(heading + invalid, "ICAP OUTSOURCING SOLUTIONS")

    advertisers = ["ICAP EXECUTIVE SEARCH", "ICAP OUTSOURCING SOLUTIONS"]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.startswith("/JobAd/"):
            company = advertisers[0 if request.url.path.endswith("1/") else 1]
            return httpx.Response(
                200,
                text='<script type="application/ld+json">{"@type":"JobPosting","title":"Director",'
                '"hiringOrganization":{"name":"' + company + '"}}</script>',
            )
        return httpx.Response(200, text=heading + "".join(cards))

    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handler)) as client:
        result = await collect_jobfind(client, spec)
        assert result.skipped == 1 and result.pages == 3
        assert [p.company for p in result.postings] == ["ICAP EXECUTIVE SEARCH"]
        advertisers[0] = advertisers[1]
        with pytest.raises(safe_http.CollectionError, match="No ads attributed"):
            await collect_jobfind(client, spec)


@pytest.mark.parametrize("cache_control, expected", [("no-store", 3), ("public", 2)])
async def test_jobfind_validation_rechecks_listing_and_reuses_details_once(
    session, monkeypatch, cache_control, expected
):
    async def address(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)
    source = save_source(session, SourceSpec(source_id="seed-miltech", name="Miltech", country="GR"))
    approval = sync_registry(session)[0].feed_approval
    spec = board_spec(source, approval["board_url"], approval["evidence_url"])
    spec.rate_limit = 1000
    counts = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.startswith("/JobAd/"):
            counts.append("detail")
            return httpx.Response(
                200,
                headers={"Cache-Control": cache_control},
                text="""
                <script type="application/ld+json">{"@type":"JobPosting","title":"Director",
                "hiringOrganization":{"name":"MILTECH HELLAS"}}</script>""",
            )
        counts.append("listing")
        return httpx.Response(
            200,
            text="""
        <h1 class="sectiontitlejobslist">Νέες Θέσεις Εργασίας MILTECH HELLAS <span class="counter">(1)</span></h1>
        <div class="jobitem"><h3 class="title">
        <a href="/JobAd/View/GR/Theseis_Ergasias/00000000-0000-0000-0000-000000000001/">Director</a>
        </h3></div>""",
        )

    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handler)) as client:
        await collect_jobfind(client, spec, validating=True)
        collected = await collect_jobfind(client, spec)
        assert len(collected.postings) == 1 and collected.reused_details == 3 - expected
        assert not (await collect_jobfind(client, spec)).reused_details
    assert counts.count("listing") == 3 and counts.count("detail") == expected


async def test_jobfind_pages_keep_exact_filter_total_and_advertiser(session, monkeypatch):
    async def address(host, port):
        assert host == "www.jobfind.gr"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)
    source = save_source(session, SourceSpec(source_id="seed-miltech", name="Miltech", country="GR"))
    approval = sync_registry(session)[0].feed_approval
    spec = board_spec(source, approval["board_url"], approval["evidence_url"])
    spec.rate_limit = 1000
    url = spec.career_url
    next_page = url.removesuffix("/") + "%2f&pageid=2"
    heading = '<h1 class="sectiontitlejobslist">Νέες Θέσεις Εργασίας MILTECH HELLAS <span class="counter">(2)</span></h1>'
    card = '<div class="jobitem"><h3 class="title"><a href="/JobAd/View/GR/Theseis_Ergasias/00000000-0000-0000-0000-000000000001/">Director</a></h3></div>'
    first = heading + card + f'<a class="gtnext" href="{next_page}">Next</a>'
    last = heading + card.replace("01/", "02/")
    pages = {url: first, next_page: last}
    detail = (
        '<script type="application/ld+json">{"@type":"JobPosting","title":"Director",'
        '"description":"First line\r\nSecond line","hiringOrganization":{"name":"MILTECH HELLAS"}}</script>'
    )
    visits = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        target = str(request.url.copy_with(host=request.headers["host"]))
        visits.append(target)
        if request.url.path.startswith("/JobAd/"):
            return httpx.Response(200, text=detail)
        return httpx.Response(200, text=pages[target])

    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handler)) as client:
        result = await collect_jobfind(client, spec, validating=True)
        assert result.pages == 4 and len(result.postings) == 2
        assert result.postings[0].description == "First line Second line"
        assert (await collect_jobfind(client, spec)).reused_details == 2
        assert visits[-2:] == [url, next_page]
        for invalid in [
            next_page + "&jt=1",
            next_page.replace("pageid=2", "pageid=3"),
            next_page.replace("bg=", "bg=0"),
            "https://other.example.org/",
        ]:
            pages[url] = first.replace(next_page, invalid)
            visits.clear()
            with pytest.raises(safe_http.CollectionError, match="pagination"):
                await collect_jobfind(client, spec)
            assert visits == [url]
        pages[url] = first
        for invalid in [heading + card, last.replace("(2)", "(3)"), last.replace("MILTECH", "Another")]:
            pages[next_page] = invalid
            visits.clear()
            with pytest.raises(safe_http.CollectionError):
                await collect_jobfind(client, spec)
            assert visits == [url, next_page] * (2 if "(3)" in invalid else 1)
        # One changing count restarts the listing, discarding the first pass.
        pages[next_page] = last
        visits.clear()
        changing = True

        def changed_once(request):
            nonlocal changing
            if changing and "pageid=2" in str(request.url):
                changing = False
                visits.append(next_page)
                return httpx.Response(200, text=last.replace("(2)", "(3)"))
            return handler(request)

        async with PublicHTTP(Settings(), transport=httpx.MockTransport(changed_once)) as changed:
            refreshed = await collect_jobfind(changed, spec)
            assert len(refreshed.postings) == 2 and refreshed.pages == 6
            assert visits[:4] == [url, next_page, url, next_page]
        detail = detail.replace('"title":', '"title"')
        with pytest.raises(safe_http.CollectionError, match="individual"):
            await collect_jobfind(client, spec)


async def test_jobfind_profile_alone_does_not_activate_employer_search(engine, session, monkeypatch):
    async def public_address(host, port):
        assert host == "www.jobfind.gr"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", public_address)
    item = save_source(
        session,
        SourceSpec(
            source_id="seed-miltech", name="Miltech", category="aerospace_employer", country="GR"
        ),
    )
    entry = sync_registry(session)[0]
    url = entry.feed_approval["board_url"]
    with pytest.raises(ValueError, match="not been reviewed"):
        board_spec(item, url + "?other=1", url)
    page = '<div id="cphContent_pnlCompData"><h1>Εργασία στην εταιρεία MILTECH HELLAS</h1></div>'

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.startswith("/JobAd/"):
            return httpx.Response(
                200,
                text="""<script type="application/ld+json">
                {"@type":"JobPosting","title":"Director","hiringOrganization":{"name":"MILTECH HELLAS"},
                 "jobLocation":{"address":{"addressCountry":"GR"}},"datePosted":"2026-12-12"}</script>""",
            )
        return httpx.Response(200, text=page)

    def client_factory(settings, database):
        return PublicHTTP(settings, database, httpx.MockTransport(handler))

    async def full_search():
        run = enqueue(session, full_registry=True, source_id=item.id)
        session.commit()
        await run_collection(engine, Settings(), run.id, client_factory=client_factory)
        session.expire_all()
        return session.scalar(select(Execution).where(Execution.run_id == run.id))

    assert (await full_search()).outcome == "not_attempted"
    assert not item.enabled and entry.status == "validation_retry"
    assert entry.next_check_at is not None
    entry.next_check_at = None
    page = """
        <h1 class="sectiontitlejobslist">Νέες Θέσεις Εργασίας MILTECH HELLAS <span class="counter">(1)</span></h1>
        <div class="jobitem"><h3 class="title">
        <a href="/JobAd/View/GR/Theseis_Ergasias/00000000-0000-0000-0000-000000000001/">Director</a>
        </h3></div>"""
    assert (await full_search()).outcome == "successful_with_vacancies"
    assert item.enabled and item.category == "indexed"
    assert entry.status == "daily_operational"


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


def test_reviewed_careers_page_does_not_override_new_advertiser_or_operator(session):
    source = save_source(session, SourceSpec(source_id="seed-oceanking", name="Oceanking", country="GR"))
    entry = sync_registry(session)[0]
    assert entry.status == "manual_alert" and entry.candidate_url == "https://www.oceanking.gr/careers/"
    assert not entry.disposition and not source.enabled
    run = enqueue(session)
    index = SourceSpec(
        source_id="marine-careernet-jobs", name="Marine", career_url="https://marine.careernet.gr/jobs"
    )
    url = "https://marine.careernet.gr/jobs?customer=4321"
    record_advertisers(session, run.id, index, {("oceanking", url)})
    entry = sync_registry(session)[0]
    assert entry.status == "feed_review" and entry.candidate_url == url
    assert not entry.feed_approval and not source.enabled
    approve_feed(session, source, url, index.career_url)
    assert sync_registry(session)[0].status == "validation_ready"
    assert not source.enabled


def test_shared_greek_provider_must_be_enabled_and_separate(session):
    thalis = save_source(session, SourceSpec(source_id="seed-thalis", name="THALIS", country="GR"))
    provider = save_source(
        session, SourceSpec(source_id="seed-motor-oil", name="Motor Oil", enabled=True)
    )
    entry = sync_registry(session, {thalis.id})[0]
    assert entry.status == "shared_feed" and entry.shared_source_id == provider.id
    assert entry.candidate_url.startswith("https://careers.moh.gr/job/")
    assert not thalis.enabled and not thalis.operational_at
    provider.enabled = False
    session.flush()
    entry = sync_registry(session, {thalis.id})[0]
    assert entry.status != "shared_feed" and entry.shared_source_id is None
