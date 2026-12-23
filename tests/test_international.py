"""Synthetic contract checks for international publisher indexes and employer detail pages."""

import json
from urllib.parse import parse_qs

import httpx
import pytest
from bs4 import BeautifulSoup

from app.config import Settings
from app.registry import registry_specs
from collectors import http as safe_http
from collectors.http import CollectionError, PublicHTTP
from collectors.international import (
    afry_jobs,
    ashby_jobs,
    bamboo_jobs,
    eightfold_jobs,
    enrich,
    google_jobs,
    pinpoint_jobs,
    reed_jobs,
    sap_location_jobs,
    space_jobs,
)
from collectors.parsing import general_application
from collectors.registry import ADAPTERS

KEY = "00000000-0000-4000-8000-000000000001"
URL = "https://example.org/careers/list"


@pytest.fixture(scope="module")
def sources():
    return {s.source_id: s.model_copy(update={"rate_limit": 10}) for s in registry_specs()[0]}


@pytest.fixture
def transport(monkeypatch):
    async def address(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)

    def fake(handler, robots="User-agent: *\nAllow: /"):
        def dispatch(request):
            if request.url.path == "/robots.txt":
                assert request.method == "GET"
                return httpx.Response(200, text=robots)
            assert request.url.host == "93.184.215.14"
            original = request.url.copy_with(host=request.headers["host"])
            return handler(httpx.Request(request.method, original, content=request.content))

        return PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(dispatch))

    return fake


def soup(html):
    return BeautifulSoup(html, "lxml")


def ashby_page(**changes):
    row = {
        "id": KEY,
        "title": "Project lead",
        "locationName": "London",
        "secondaryLocations": [{"locationName": "Athens, Greece"}],
    }
    data = {
        "organization": {"hostedJobsPageSlug": "iceye", "name": "ICEYE"},
        "jobBoard": {
            "stealthAccess": False,
            "jobPostings": [
                row,
                {**row, "id": KEY[:-1] + "2", "locationName": "Athens, GA", "secondaryLocations": []},
                {**row, "id": KEY[:-1] + "3", "title": "Join our talent community"},
            ],
            **changes,
        },
    }
    return "<script>window.__appData = " + json.dumps(data) + ";</script>"


def detail(company, title="Project lead", key=KEY):
    row = {
        "@type": "JobPosting",
        "hiringOrganization": {"name": company},
        "identifier": {"value": key},
        "title": title,
        "datePosted": "2026-03-01",
        "jobLocation": {"address": {"addressLocality": "Athens", "addressCountry": "GR"}},
    }
    return f'<script type="application/ld+json">{json.dumps(row)}</script>'


@pytest.mark.parametrize("error", ["none", "wrong_company", "wrong_id", "unavailable"])
async def test_ashby_only_reads_greek_details_and_requires_matching_identity(sources, transport, error):
    spec = sources["seed-iceye"]
    seen = []

    def respond(request):
        seen.append(str(request.url))
        if str(request.url) == spec.career_url:
            return httpx.Response(200, text=ashby_page())
        if error == "unavailable":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text=detail(
                "Example" if error == "wrong_company" else "ICEYE",
                key="other" if error == "wrong_id" else KEY,
            ),
        )

    async with transport(respond) as client:
        batch = await ADAPTERS["html"].collect(client, spec)
    assert seen == [spec.career_url, f"{spec.career_url}/{KEY}"]
    assert batch.skipped == 2
    if error == "none":
        (job,) = batch.postings
        assert job.country == "GR" and job.published_at.year == 2026 and job.requisition == KEY
        assert not batch.partial_reason and not batch.rejected
    else:
        assert not batch.postings and (batch.rejected or batch.partial_reason)


def test_ashby_rejects_mismatched_account_and_private_results():
    for url, employer, body in [
        ("https://example.org/other", "ICEYE", ashby_page()),
        ("https://example.org/iceye", "Other", ashby_page()),
        ("https://example.org/iceye", "ICEYE", ashby_page(stealthAccess=True)),
    ]:
        with pytest.raises(ValueError):
            ashby_jobs(body, url, employer)


def test_bamboo_total_and_published_detail_must_agree(sources):
    data = {
        "meta": {"totalCount": 1},
        "result": [{"id": 123, "jobOpeningName": "Lead", "atsLocation": {"country": "Greece"}}],
    }
    (job,) = bamboo_jobs(data, URL, "Example")
    assert job.url == "https://example.org/careers/123"
    spec = sources["seed-clearspace"]
    row = {
        "jobOpeningShareUrl": job.url,
        "jobOpeningName": "Lead",
        "jobOpeningStatus": "Open",
        "description": "<b>Testing</b>",
        "datePosted": "2026-01-01",
        "location": {"addressCountry": "GR"},
    }

    def response(**updates):
        return httpx.Response(200, json={"result": {"jobOpening": {**row, **updates}}})

    assert enrich(job, response(), spec).description == "Testing"
    for updates in [
        {"jobOpeningShareUrl": "https://other.invalid/"},
        {"jobOpeningStatus": "Closed"},
        {"jobOpeningName": "Other"},
    ]:
        with pytest.raises(ValueError):
            enrich(job, response(**updates), spec)
    data["meta"]["totalCount"] = 2
    with pytest.raises(ValueError):
        bamboo_jobs(data, URL, "Example")


def test_pinpoint_accepts_only_complete_same_board_jobs():
    row = {
        "id": 123,
        "title": "Manager",
        "url": "https://example.org/en/jobs/123",
        "location": {"name": "Greece"},
    }
    assert pinpoint_jobs({"data": [row]}, URL, "Example")[0].location == "Greece"
    for data in [
        {"data": [row], "links": {"next": "page2"}},
        {"data": [{**row, "url": "https://other.invalid/en/jobs/123"}]},
        {"data": []},
    ]:
        with pytest.raises(ValueError):
            pinpoint_jobs(data, URL, "Example")


def test_only_confirmed_empty_searches_count_as_empty():
    google = "<span>Greece</span> 0 jobs matched"
    assert not google_jobs(soup(google + "<h2>No results</h2>"), URL, "Example")
    with pytest.raises(ValueError):
        google_jobs(soup(google), URL, "Example")
    notice = '<div id="noresults"><div id="attention"><label>There are currently no open positions matching " Greece ".</label></div></div>'
    assert not sap_location_jobs(soup(notice), URL + "?locationsearch=Greece", "Example")
    with pytest.raises(ValueError):
        sap_location_jobs(soup(notice), URL + "?locationsearch=Italy", "Example")
    assert not eightfold_jobs({"status": 200, "data": {"count": 0, "positions": []}}, URL, "Example")
    with pytest.raises(ValueError):
        eightfold_jobs({"status": 200, "data": {"count": 1, "positions": []}}, URL, "Example")
    with pytest.raises(ValueError):
        afry_jobs({"CacheCold": True, "Adverts": []}, URL, "Example")


def test_location_search_results_and_deadlines():
    html = '<span>Greece</span> 1 job matched<li><h3>Lead</h3><span class="r0wTof">Athens</span><a href="jobs/results/123"></a></li>'
    assert google_jobs(soup(html), URL, "Example")[0].url.endswith("/jobs/results/123")
    tiles = '<div id="tile-search-results-label">1 of 1 Jobs</div><li class="job-tile" data-row-index="1"><a class="jobTitle-link" href="/job/1">Lead</a></li>'
    assert sap_location_jobs(soup(tiles), URL + "?locationsearch=Greece", "Example")[0].title == "Lead"
    ad = {
        "Id": 3,
        "Location": ["gr"],
        "Cities": [{"CountryId": "gr", "Name": "Athens"}],
        "Countries": ["Greece"],
        "DetailUrl": "/en/careers/available-jobs/3",
        "Title": "Lead",
        "LastApplyDate": "2099-01-01",
    }
    (job,) = afry_jobs(
        {"CacheCold": False, "Adverts": [ad, {**ad, "LastApplyDate": "2001-01-01"}]}, URL, "Example"
    )
    assert job.closing_at.hour == 21 and job.country == "GR"


def test_reed_ignores_withdrawn_and_rejects_incomplete_search():
    row = {
        "url": "/jobs/project-manager/2",
        "jobDetail": {
            "jobId": 2,
            "jobTitle": "Manager",
            "ouName": "Example",
            "displayLocationName": "Athens, Greece",
        },
    }

    def results(count):
        page = {
            "criteria": {"location": {"locationName": "Greece"}},
            "searchResults": {"count": count, "jobs": [row, {**row, "isWithdrawn": True}]},
        }
        state = json.dumps({"props": {"pageProps": page}})
        return soup(f'<script id="__NEXT_DATA__">{state}</script>')

    assert len(reed_jobs(results(2), URL)) == 1
    with pytest.raises(ValueError):
        reed_jobs(results(3), URL)


def test_indexed_application_links_require_an_explicit_host(sources):
    html = '<div class="result-list"><a class="result" href="/jobs/lead"><div class="result-main"><strong>Project lead</strong><small>Example · Greece</small></div></a></div>'
    with pytest.raises(ValueError):
        space_jobs(soup(html + '<p class="limit-note">Showing 1–2 roles.</p>'), URL)
    html += '<p class="limit-note">Showing 1–1 role.</p>'
    spec = sources["seed-outer-space-jobs"]
    (job,) = space_jobs(soup(html), URL)
    for host in ("job-boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io.invalid"):
        link = f"https://{host}/example/jobs/123"
        response = httpx.Response(
            200,
            request=httpx.Request("GET", job.url),
            text=detail("Example") + f'<a class="apply-below" href="{link}">Apply</a>',
        )
        vacancy = enrich(job, response, spec)
        assert vacancy.url == job.url
        assert vacancy.application_url == (link if host == "job-boards.eu.greenhouse.io" else None)
    with pytest.raises(ValueError):
        space_jobs(soup(html + '<a rel="next">Next</a>'), URL)
    assert general_application("Stay Connected - Talent Community Example")
    assert not general_application("Talent Community Manager")


def test_current_space_board_matches_card_scope_and_count():
    html = """<div class="result-list"><article class="job-card">
        <h3><a class="title" href="/jobs/systems-123">Systems Engineer</a></h3>
        <span class="meta"><span>Test Company</span><span>Athens, Greece</span></span>
        <a href="/external">Apply</a></article></div>
        <p class="limit-note">Showing 1–1 role.</p>"""
    (role,) = space_jobs(soup(html), URL)
    assert role.title == "Systems Engineer" and role.company == "Test Company"
    assert role.url == "https://example.org/jobs/systems-123" and role.application_url is None
    for wrong in (
        html.replace("1–1", "1–2"),
        html.replace("Athens, Greece", "Athens, GA"),
        html.replace("/jobs/", "https://external.invalid/jobs/"),
        html + '<a href="/jobs?page=2">More</a>',
    ):
        with pytest.raises(ValueError):
            space_jobs(soup(wrong), URL)


@pytest.mark.parametrize("repeat", [True, False])
async def test_boston_only_submits_the_fixed_paging_form(sources, transport, repeat):
    spec = sources["seed-boston-dynamics"]

    def respond(request):
        if request.method == "GET":
            assert str(request.url) == spec.career_url
            page = 1
        else:
            assert request.method == "POST"
            assert str(request.url) == "https://bostondynamics.com/wp-admin/admin-ajax.php"
            assert parse_qs(request.content.decode()) == {"action": ["clickedContent"], "paged": ["2"]}
            page = 1 if repeat else 2
        html = f"""<div class="Careers-pagination__mobile"><p>Page {page} of 2</p></div>
        <ul class="Careers-listing"><li><a class="Careers-title" href="https://bostondynamics.wd1.myworkdayjobs.com/Boston_Dynamics/job/{page}">Lead {page}</a>
        <span class="Careers-location">Athens</span></li></ul>"""
        return httpx.Response(200, text=html)

    async with transport(respond) as client:
        for page in [1, 21, 2.0]:
            with pytest.raises(CollectionError):
                await client.boston_careers_page(spec, page)
        with pytest.raises(CollectionError):
            await client.boston_careers_page(spec.model_copy(update={"source_id": "other"}), 2)
        if repeat:
            with pytest.raises(CollectionError, match="Repeated"):
                await ADAPTERS["html"].collect(client, spec)
        else:
            result = await ADAPTERS["html"].collect(client, spec)
            assert result.pages == len(result.postings) == 2


async def test_boston_paging_honours_robots_and_never_follows_a_post_redirect(sources, transport):
    spec = sources["seed-boston-dynamics"]
    calls = []

    def redirect(request):
        calls.append(request.method)
        return httpx.Response(302, headers={"Location": "/unexpected"})

    async with transport(redirect, "User-agent: *\nDisallow: /wp-admin/") as client:
        with pytest.raises(CollectionError):
            await client.boston_careers_page(spec, 2)
    assert not calls
    async with transport(redirect) as client:
        with pytest.raises(CollectionError):
            await client.boston_careers_page(spec, 2)
    assert calls == ["POST"]


async def test_rsk_uses_the_named_subsidiary_when_company_text_is_empty(sources, transport):
    spec = sources["seed-rsk"]

    def respond(request):
        assert str(request.url) == spec.career_url
        return httpx.Response(
            200,
            text="""
        <div class="jobsxml_grid"><div class="job-listing">
        <a href="https://example.current-vacancies.com/Jobs/FeedLink/123">Detail</a>
        <div class="VacancyTitleMobile"><h5>Project leader</h5></div>
        <ul class="highlights"><li></li><li></li><li>Athens</li><li></li></ul>
        <div class="BrandLogo"><img alt="Example division"></div></div></div>""",
        )

    async with transport(respond) as client:
        result = await ADAPTERS["html"].collect(client, spec)
        (job,) = result.postings
        assert job.company == "Example division"
        assert job.location == "Athens"
