import gzip
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from bs4 import BeautifulSoup

from app.config import Settings, SourceSpec
from app.ranking import GREECE_BASED, geography
from app.vacancies import canonical
from collectors import http as safe_http
from collectors.ats import parse_posting, personio_postings
from collectors.http import CollectionError, PublicHTTP, retry_delay
from collectors.parsing import structured
from collectors.registry import ADAPTERS
from collectors.web import listing_date, sap_tile_next


def test_greek_relative_posting_date_uses_publisher_day():
    tag = BeautifulSoup('<li class="posted">Δημοσιεύθηκε πριν 2 ημέρες</li>', "lxml")
    options = {"publication_selector": ".posted", "publication_relative_greek": True}
    assert listing_date(tag, options) is None
    assert listing_date(tag, options, "Thu, 10 Dec 2026 22:30:00 GMT") == datetime(2026, 12, 8, 22)


def test_greek_publisher_date_with_local_time_is_stored_in_utc():
    tag = BeautifulSoup('<meta property="published" content="2026-07-14 08:15:00">', "lxml")
    options = {
        "publication_selector": 'meta[property="published"]',
        "publication_format": "%Y-%m-%d %H:%M:%S",
        "publication_timezone": "Europe/Athens",
    }
    assert listing_date(tag, options) == datetime(2026, 7, 14, 5, 15)


def test_date_only_closing_deadline_includes_the_final_local_day():
    tag = BeautifulSoup('<p class="deadline">31/10/2026</p>', "lxml")
    options = {
        "closing_selector": ".deadline",
        "closing_format": "%d/%m/%Y",
        "closing_timezone": "Europe/Athens",
    }
    assert listing_date(tag, options, field="closing") == datetime(2026, 10, 31, 21, 59, 59, 999999)


def test_public_sap_tile_segments_validate_indices_and_expected_count():
    base = "https://jobs.example.com"
    endpoint = "/tile-search-results/category/partner/"
    response = httpx.Response(
        200,
        request=httpx.Request("GET", base + "/go/partner/"),
        text=(
            '<span id="tile-search-results-label">Showing 1 to 1 of 2 Jobs</span>'
            '<li class="job-tile" data-row-index="1"></li>'
        ),
    )
    next_page, offset, total = sap_tile_next(response, endpoint, 0, None)
    assert next_page is not None
    assert httpx.URL(next_page).params["startrow"] == "1"
    with pytest.raises(ValueError, match="expected result rows"):
        sap_tile_next(response, endpoint, offset, total)
    next_response = httpx.Response(
        200,
        request=httpx.Request("GET", next_page),
        text='<li class="job-tile" data-row-index="2"></li>',
    )
    assert sap_tile_next(next_response, endpoint, offset, total) == (None, 2, 2)


@pytest.fixture
def policy():
    return SourceSpec(
        source_id="fixture",
        name="Fixture",
        adapter="lever",
        access_policy="approved_public",
        career_url="https://jobs.example.com/v0/postings/fixture",
        allowed_hosts=["jobs.example.com"],
        rate_limit=10,
        options={"employer": "Fixture employer", "page_size": 1},
    )


@pytest.fixture
def no_dns(monkeypatch):
    async def address(host, port):
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", address)


async def test_reviewed_job_card_enriches_from_its_own_structured_detail(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Job publisher",
                "entry_selector": "article",
                "link_selector": "a",
                "location_selector": "span.city",
                "publication_selector": "time",
                "detail_structured": True,
            },
        }
    )
    evidence = {
        "@type": "JobPosting",
        "title": "Project Director",
        "description": "Set the programme budget and lead engineering delivery.",
        "hiringOrganization": {"name": "Engineering firm"},
        "jobLocation": {"address": {"addressLocality": "Athens", "addressCountry": "GR"}},
        "datePosted": "2026-12-10",
    }

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/job/1":
            return httpx.Response(
                200, text=f'<script type="application/ld+json">{json.dumps(evidence)}</script>'
            )
        return httpx.Response(
            200,
            text='<article><a href="/job/1">Project Director</a><span class="city">Athens</span>'
            '<time datetime="2026-12-10">10 December</time></article>',
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.partial_reason is None
    job = result.postings[0]
    assert job.company == "Engineering firm"
    assert job.description.startswith("Set the programme budget")
    assert job.evidence["job_posting"] == evidence
    assert job.published_at == datetime(2026, 12, 10)


async def test_invalid_selector_reports_a_source_parser_failure(policy, no_dns):
    source = policy.model_copy(
        update={"adapter": "html", "options": {"employer": "Example", "entry_selector": "a["}}
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<a href='/job/1'>Technical Director</a>")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CollectionError) as error:
            await ADAPTERS["html"].collect(client, source)
    assert error.value.outcome == "parser_failure"


async def test_multiple_public_categories_keep_partial_failures_and_unique_vacancies(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "career_url": "https://jobs.example.com/engineering",
            "options": {
                "employer": "Greek job board",
                "entry_selector": "article",
                "link_selector": "a",
                "additional_listing_urls": [
                    "https://jobs.example.com/maritime",
                    "https://jobs.example.com/management",
                ],
            },
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/management":
            return httpx.Response(403)
        listing = '<article><a href="/job/1">Fleet Technical Manager</a></article>'
        if request.url.path == "/maritime":
            listing += '<article><a href="/job/2">Environmental Director</a></article>'
        return httpx.Response(200, text=listing)

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.pages == 2
    assert result.partial_reason and "/management" in result.partial_reason
    assert [job.title for job in result.postings] == [
        "Fleet Technical Manager",
        "Environmental Director",
    ]


async def test_teamtailor_follows_public_load_more_link(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "career_url": "https://jobs.example.com/jobs",
            "options": {
                "employer": "Recruitment agency",
                "entry_selector": "li",
                "link_selector": "a",
                "next_selector": "a#show_more_button[href]",
                "teamtailor_pagination": True,
            },
        }
    )
    next_page = '<a id="show_more_button" href="/jobs/show_more?page=2">Show more</a>'

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/jobs":
            return httpx.Response(
                200, text='<li><a href="/jobs/12345">Technical Director</a></li>' + next_page
            )
        return httpx.Response(
            200,
            text='<turbo-stream action="append" target="jobs_list_container"><template>'
            '<li><a href="/jobs/23456">Programme Director</a></li></template></turbo-stream>'
            '<turbo-stream action="update" target="show_more_button"><template></template></turbo-stream>',
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.partial_reason is None
    assert result.pages == 2
    assert [posting.title for posting in result.postings] == [
        "Technical Director",
        "Programme Director",
    ]


async def test_inline_descriptions_have_distinct_links_and_separate_applications(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Maritime recruitment agency",
                "entry_selector": "article",
                "title_selector": "h2",
                "link_selector": "a",
                "description_selector": "p",
                "inline_descriptions": True,
            },
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text="<article><h2>Fleet Technical Director</h2><p>Lead a dry fleet.</p>"
            '<a href="/apply?job=dry">Apply</a></article>'
            "<article><h2>Engineering Director</h2><p>Lead an engineering team.</p>"
            '<a href="/apply?job=engineering">Apply</a></article>',
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    first, second = result.postings
    assert first.description == "Lead a dry fleet."
    assert first.application_url == "https://jobs.example.com/apply?job=dry"
    assert first.published_at is None
    assert canonical(first.url) != canonical(second.url)


@pytest.mark.parametrize(
    ("adapter", "payload"),
    [
        (
            "greenhouse",
            {
                "id": 123,
                "title": "Technical Director",
                "absolute_url": "https://example.com/1",
                "content": "<p>Example shipyards</p>",
                "location": {"name": "Athens"},
            },
        ),
        (
            "lever",
            {
                "id": "123",
                "text": "Technical Director",
                "hostedUrl": "https://example.com/1",
                "applyUrl": "https://example.com/1/apply",
                "categories": {"location": "Athens"},
                "descriptionPlain": "Example shipyards",
            },
        ),
        (
            "ashby",
            {
                "id": "123",
                "title": "Technical Director",
                "jobUrl": "https://example.com/1",
                "descriptionHtml": "<p>Example shipyards</p>",
                "workplaceType": "Remote",
            },
        ),
        (
            "smartrecruiters",
            {
                "id": "123",
                "name": "Technical Director",
                "postingUrl": "https://example.com/1",
                "location": {"city": "Athens", "country": "GR"},
            },
        ),
        (
            "recruitee",
            {
                "id": 123,
                "title": "Technical Director",
                "careers_url": "https://example.com/1",
                "description": "<p>Example shipyards</p>",
            },
        ),
        (
            "workable",
            {
                "shortcode": "123",
                "title": "Technical Director",
                "url": "https://example.com/1",
                "location": {"city": "Athens", "country": "GR"},
            },
        ),
        (
            "workable_widget",
            {
                "shortcode": "123",
                "title": "Technical Director",
                "url": "https://example.com/1",
                "published_on": "2026-12-09",
                "locations": [{"city": "Athens", "region": "Attica", "countryCode": "GR"}],
            },
        ),
    ],
)
def test_ats_schema(adapter, payload):
    item = parse_posting(adapter, payload, "Example employer")
    assert item.title == "Technical Director"
    assert item.requisition == "123"
    assert item.evidence == payload


def test_recruitee_parses_provider_utc_timestamps_and_closing_date():
    item = parse_posting(
        "recruitee",
        {
            "id": 13,
            "title": "Fleet Engineering Director",
            "careers_url": "https://example.com/o/13",
            "published_at": "2026-12-08 13:31:58 UTC",
            "close_at": "2026-12-23 09:00:00 UTC",
        },
        "Example employer",
    )
    assert item.published_at == datetime(2026, 12, 8, 13, 31, 58)
    assert item.closing_at == datetime(2026, 12, 23, 9)


def test_workable_widget_does_not_infer_greece_from_the_first_of_multiple_countries():
    item = parse_posting(
        "workable_widget",
        {
            "title": "Engineering Manager",
            "url": "https://example.com/job/1",
            "country": "Greece",
            "locations": [
                {"city": "Athens", "countryCode": "GR"},
                {"city": "Sofia", "countryCode": "BG"},
            ],
        },
        "Example employer",
    )
    assert geography(item)[0] != GREECE_BASED


async def test_public_widget_applies_department_filter(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "workable_widget",
            "options": {"employer": "Example employer", "department_prefixes": ["ENERGY"]},
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.url.params["details"] == "true"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "title": "Project Manager",
                        "department": "Energy Projects",
                        "url": "https://example.com/jobs/1",
                        "country": "Greece",
                        "city": "Athens",
                        "description": "<p>Manage grid infrastructure upgrades and procurement.</p>",
                    },
                    {
                        "title": "Project Manager",
                        "department": "Real Estate",
                        "url": "https://example.com/jobs/2",
                        "country": "Greece",
                        "city": "Athens",
                    },
                ],
            },
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        results = await ADAPTERS["workable_widget"].collect(client, source)
    assert results.pages == 1
    assert results.skipped == 1
    assert len(results.postings) == 1
    assert "grid infrastructure" in results.postings[0].description
    assert geography(results.postings[0])[0] == GREECE_BASED


async def test_public_widget_combines_locations_before_checking_greece_scope(policy, no_dns):
    source = policy.model_copy(
        update={"adapter": "workable_widget", "options": {"employer": "Example employer"}}
    )
    job = {
        "title": "Project Manager",
        "url": "https://example.com/jobs/1",
        "shortcode": "ABC",
    }

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {**job, "city": "Athens", "country": "Greece"},
                    {**job, "city": "Sofia", "country": "Bulgaria"},
                ]
            },
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        results = await ADAPTERS["workable_widget"].collect(client, source)
    assert results.partial_reason is None
    assert len(results.postings) == 1
    assert "Sofia" in results.postings[0].location
    assert geography(results.postings[0])[0] != GREECE_BASED


async def test_html_list_uses_location_from_the_matching_job_row(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Example employer",
                "entry_selector": "tr",
                "link_selector": "a",
                "location_selector": "td.location",
            },
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text=(
                '<table><tr><td><a href="/job/1">Project Director</a></td><td class="location">'
                'Athens, GR</td></tr><tr><td><a href="/job/2">Project Director</a></td><td class="location">'
                "London, GB</td></tr></table>"
            ),
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        results = await ADAPTERS["html"].collect(client, source)
    assert [row.location for row in results.postings] == ["Athens, GR", "London, GB"]
    assert [geography(row)[0] == GREECE_BASED for row in results.postings] == [True, False]


async def test_lever_pagination_and_gzip(policy, no_dns):
    requests = []

    def handler(request):
        assert request.headers["Host"] == "jobs.example.com"
        assert request.url.host == "93.184.215.14"
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        requests.append(request.url.params["skip"])
        if request.url.params["skip"] == "0":
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                content=gzip.compress(
                    b'[{"id":"12","text":"Director","hostedUrl":"https://jobs.example.com/jobs/12"}]'
                ),
            )
        return httpx.Response(200, json=[])

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        records = await ADAPTERS["lever"].collect(client, policy)
    assert requests == ["0", "1"]
    assert len(records.postings) == 1
    assert records.pages == 2


async def test_retry_after_and_invalid_rows(policy, no_dns):
    hits = 0

    def handler(request):
        nonlocal hits
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits += 1
        if hits == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        if hits == 2:
            return httpx.Response(200, json=[{"id": "missing-fields"}])
        return httpx.Response(200, json=[])

    async with PublicHTTP(Settings(http_retries=3), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["lever"].collect(client, policy)
    assert hits == 3 and result.rejected == 1 and not result.postings
    assert retry_delay("4", 1) == 4
    assert retry_delay("nonsense", 1) >= 2


async def test_robots_and_redirect_restrictions(policy, no_dns):
    def prohibited(request):
        return httpx.Response(200, text="User-agent: *\nDisallow: /v0")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(prohibited)) as client:
        with pytest.raises(CollectionError, match="robots.txt"):
            await client.get(policy.career_url, policy)

    def redirect(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(redirect)) as client:
        with pytest.raises(CollectionError, match="outside source policy"):
            await client.get(policy.career_url, policy)


@pytest.mark.parametrize(
    "original,canonical", [("example.com", "www.example.com"), ("www.example.com", "example.com")]
)
async def test_canonical_redirect_registers_only_the_observed_sender_and_destination(
    policy, no_dns, original, canonical
):
    settings = Settings(http_retries=1)
    spec = policy.model_copy(update={"allowed_hosts": [original]})
    requests = []

    def handler(request):
        host, path = request.headers["Host"], request.url.path
        requests.append((host, path))
        if path == "/robots.txt":
            return httpx.Response(404)
        if host == original:
            return httpx.Response(308, headers={"Location": f"https://{canonical}/jobs"})
        return httpx.Response(200)

    async with PublicHTTP(settings, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CollectionError, match="outside source policy"):
            await client.get(f"https://{canonical}/jobs", spec)
        result = await client.get(f"http://{original}/", spec)
        assert str(result.url) == f"https://{canonical}/jobs"
        assert requests == [
            (original, "/robots.txt"),
            (original, "/"),
            (canonical, "/robots.txt"),
            (canonical, "/jobs"),
        ]
        assert (await client.get(f"https://{canonical}/next", spec)).status_code == 200
        assert client.redirect_evidence(spec.source_id) == [
            {"from": f"http://{original}", "to": f"https://{canonical}", "status": 308, "phase": "page"}
        ]
        with pytest.raises(CollectionError, match="outside source policy"):
            await client.get(
                f"https://{canonical}/jobs", spec.model_copy(update={"source_id": "another"})
            )


async def test_canonical_robots_redirect_respects_destination_rules(policy, no_dns):
    spec = policy.model_copy(update={"allowed_hosts": ["example.com"]})
    requested = []

    def handler(request):
        host = request.headers["Host"]
        requested.append((host, request.url.path))
        if host == "example.com":
            return httpx.Response(301, headers={"Location": "https://www.example.com/robots.txt"})
        return httpx.Response(200, text="User-agent: *\nDisallow: /jobs")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CollectionError, match="robots.txt disallows"):
            await client.get("https://example.com/jobs", spec)
        assert client.redirect_evidence(spec.source_id)[0]["phase"] == "robots"
    assert requested == [("example.com", "/robots.txt"), ("www.example.com", "/robots.txt")]


@pytest.mark.parametrize(
    ("target", "message"),
    [
        ("https://example.com.third-party.net/jobs", "outside source policy"),
        ("https://careers.example.com/jobs", "outside source policy"),
        ("https://www.example.com:0/jobs", "Non-standard destination port"),
        ("http://www.example.com/jobs", "downgrade HTTPS"),
    ],
)
async def test_unapproved_or_unsafe_redirect_never_sends_destination_request(
    policy, no_dns, target, message
):
    spec = policy.model_copy(update={"allowed_hosts": ["example.com"]})

    def handler(request):
        assert request.headers["Host"] == "example.com"
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(301, headers={"Location": target})

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CollectionError, match=message):
            await client.get("https://example.com/jobs", spec)
        assert not client.redirect_evidence(spec.source_id)


async def test_http_cache(policy, no_dns, engine):
    hits = 0

    def handler(request):
        nonlocal hits
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits += 1
        if hits == 1:
            return httpx.Response(200, headers={"ETag": '"v1"'}, json=[])
        assert request.headers["If-None-Match"] == '"v1"'
        return httpx.Response(304)

    async with PublicHTTP(Settings(http_retries=1), engine, httpx.MockTransport(handler)) as client:
        assert (await client.get(policy.career_url, policy)).status_code == 200
        cached = await client.get(policy.career_url, policy)
    assert cached.headers["X-ECIA-Cache"] == "revalidated"
    assert cached.json() == []


async def test_malformed_html_and_missing_fields(policy, no_dns):
    async with PublicHTTP(
        Settings(http_retries=1),
        transport=httpx.MockTransport(
            lambda req: httpx.Response(404 if req.url.path == "/robots.txt" else 200, text="<garbage>")
        ),
    ) as client:
        with pytest.raises(CollectionError, match="No structured postings"):
            await ADAPTERS["html"].collect(client, policy.model_copy(update={"adapter": "html"}))
    decoded, rejected = structured(
        '<script type="application/ld+json">{"@type":"JobPosting"}</script>', "https://example.com/"
    )
    assert decoded == [] and rejected == 1


async def test_smartcv_listing_keeps_work_location_and_leaves_publication_unknown(policy, no_dns):
    html = """<div class="card-body pt-0">
      <div class="mb-3"><a href="/sample/job/123"><h3>Project Manager</h3></a>
        <div>Neo Psychiko, Attiki, Greece | Programme Management</div></div>
      <div class="mb-3"><a href="/sample/job/124"><h3>Technical Director</h3></a>
        <div>Wetzlar, Germany | Engineering</div></div>
      <div class="mb-3"><a href="/sample/job/pool"><h3>Submit your CV for future openings</h3></a>
        <div>Athens, Greece</div></div>
    </div>"""
    spec = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Fixture",
                "entry_selector": 'div.card-body.pt-0 > div.mb-3:has(> a[href*="/job/"])',
                "link_selector": ':scope > a[href*="/job/"]',
                "location_selector": ":scope > div",
                "location_separator": "|",
            },
        }
    )

    def handler(request):
        return (
            httpx.Response(404) if request.url.path == "/robots.txt" else httpx.Response(200, text=html)
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, spec)
    assert len(result.postings) == 2
    assert result.postings[0].location == "Neo Psychiko, Attiki, Greece"
    assert all(job.published_at is None for job in result.postings)
    assert [geography(job)[0] for job in result.postings] == [GREECE_BASED, "relocation_required"]


def test_personio_and_teamtailor(policy):
    xml = Path("tests/fixtures/personio.xml").read_bytes()
    options = {"employer": "Fixture", "job_url_template": "https://example.jobs.personio.de/job/{id}"}
    jobs, rejected = personio_postings(xml, policy.model_copy(update={"options": options}))
    assert jobs[0].requisition == "49"
    assert jobs[0].location == "Athens"
    assert rejected == 1
    assert "teamtailor" in ADAPTERS


async def test_non_public_dns_destination(monkeypatch):
    import asyncio

    async def resolve(*args, **kwargs):
        return [(None, None, None, None, ("127.0.0.1", 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    with pytest.raises(CollectionError, match="non-public"):
        await safe_http.public_address("fixture.com", 443)
