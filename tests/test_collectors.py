import gzip
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from bs4 import BeautifulSoup

from app.config import Settings, SourceSpec
from app.ranking import GREECE_BASED, geography
from app.registry import registry_specs
from app.vacancies import canonical
from collectors import http as safe_http
from collectors.ats import ATSCollector, parse_posting, personio_postings
from collectors.base_collector import Collected
from collectors.greek_notices import plastika_positions
from collectors.http import CollectionError, PublicHTTP, retry_delay
from collectors.parsing import structured
from collectors.registry import ADAPTERS
from collectors.web import listing_date, sap_tile_next


def test_greek_relative_posting_date_uses_publisher_day():
    tag = BeautifulSoup('<li class="posted">Δημοσιεύθηκε πριν 2 ημέρες</li>', "lxml")
    options = {"publication_selector": ".posted", "publication_relative_greek": True}
    assert listing_date(tag, options) is None
    assert listing_date(tag, options, "Thu, 10 Dec 2026 22:30:00 GMT") == datetime(2026, 12, 8, 22)


def test_day_month_badge_uses_local_publisher_day_across_new_year():
    tag = BeautifulSoup('<span class="badge">31/12</span>', "lxml")
    options = {"publication_selector": ".badge", "publication_day_month": True}
    assert listing_date(tag, options, "Thu, 31 Dec 2026 22:30:00 GMT") == datetime(2026, 12, 30, 22)
    tag.span.string = "01/01"
    assert listing_date(tag, options, "Thu, 31 Dec 2026 22:30:00 GMT") == datetime(2026, 12, 31, 22)


@pytest.fixture(scope="module")
def reviewed_boards():
    return {s.source_id: s for s in registry_specs()[0]}


def parse_board(source, html):
    response = httpx.Response(200, text=html, request=httpx.Request("GET", source.career_url))
    result = Collected()
    ADAPTERS["html"].parse(response, source, result, 0)
    return result


def test_group_shore_cards_retain_the_hiring_company(reviewed_boards):
    source = reviewed_boards["seed-lavinia"]
    html = """<div class="careers-positions-list"><div class="careers-position-item">
      <div class="h4 font-bold">Marine engineer</div>
      <div class="font-secondary">LASKARIDIS SHIPPING</div>
      <span class="location-tag">Athens</span>
      <a href="job-position/105">View details</a><a href="mailto:example@example.org">Apply</a>
    </div></div>"""
    (role,) = parse_board(source, html).postings
    assert role.company == "Laskaridis Shipping" and role.location == "Athens"
    assert role.url == "https://laviniacorporation.com/en/job-position/105"
    assert not role.application_url and not role.published_at
    for changed in (
        html.replace("LASKARIDIS SHIPPING", ""),
        html.replace("Athens", ""),
        html.replace("105", "../other"),
        html + '<a href="job-position/106">New format</a>',
        html + '<a rel="next" href="?page=2">Next</a>',
    ):
        with pytest.raises(ValueError, match="Incomplete Lavinia"):
            parse_board(source, changed)


def test_shore_notices_require_positive_closure_evidence(reviewed_boards):
    eurobulk = reviewed_boards["eurobulk-gr"]
    html = """<div id="wrapper"><header></header><section id="slider">
        <div class="slider-caption"><h2>Careers on shore</h2><strong>
        Eurobulk LTD<br>Our team<br>Contact
        <a href="/cdn-cgi/l/email-protection">General interest</a>
        for future openings.<br>CURRENTLY NO ANY OPEN POSSITIONS.
        </strong></div></section><footer></footer></div>"""
    assert not parse_board(eurobulk, html).postings
    for changed in (
        html.replace("CURRENTLY NO ANY OPEN POSSITIONS.", "New positions"),
        html.replace("</section>", "<a href='/role'>Engineer</a></section>"),
        html + '<script type="application/ld+json">{"@type":"JobPosting"}</script>',
    ):
        with pytest.raises(ValueError):
            parse_board(eurobulk, changed)

    poseidon = reviewed_boards["poseidon-marine-gr"]
    start = '<section class="elementor-top-section">'
    card = f"""{start}<h2>Sample job</h2><a class="elementor-button">
        <span class="btn-txt">Closed</span></a></section>"""
    page = f"""<main id="lqd-site-content">{start}<h2>Career</h2>Our team</section>
        {start}We are currently looking for:</section>{card * 3}
        {start}Interest form <form>General contact</form></section></main>"""
    assert not parse_board(poseidon, page).postings
    for changed in (
        page.replace("Closed", "Open", 1),
        page.replace(card, "", 1),
        page.replace(card, card * 2, 1),
        page.replace("<a ", "<a href='/apply' ", 1),
    ):
        with pytest.raises(ValueError, match="notice changed"):
            parse_board(poseidon, changed)


async def test_enercon_reads_greek_code_and_requires_every_page(reviewed_boards, no_dns):
    spec = reviewed_boards["seed-enercon"]
    paths = []

    def row(code, city):
        return f"""<tr class="data-row"><td class="colTitle">
            <a class="jobTitle-link" href="/job/{code}/">Engineer</a></td>
            <td class="colLocation"><span class="jobLocation">{city}, {code}, 12345</span></td></tr>"""

    listing = f"""<h1 id="category-name">all open positions</h1>
        <div class="paginationLabel">Results 1 – 2 of 2</div>
        <table id="searchresults">{row("GR", "Glyka Nera")}{row("DE", "Berlin")}</table>"""

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/go/all-open-positions/9233655/":
            assert request.headers["host"] == "career.enercon.de"
            return httpx.Response(200, text=listing)
        paths.append(request.url.path)
        return httpx.Response(
            200,
            text='<h1>Engineer</h1><span class="jobdescription"><h1>Engineering team</h1>Wind</span>',
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, spec)
    assert paths == ["/job/GR/"]
    assert not result.rejected and not result.partial_reason
    assert result.postings[0].description == "Engineering team Wind"
    assert [geography(p)[0] for p in result.postings] == [GREECE_BASED, "relocation_required"]
    with pytest.raises(ValueError, match="pagination"):
        parse_board(spec, listing.replace("of 2", "of 3"))


async def test_iglass_only_accepts_complete_tenant_cards(reviewed_boards):
    spec = reviewed_boards["iglass-gr"]
    card = """<div class="mb-3"><a href="/iglass/job/a1"><h3>Engineer</h3></a>
        <div>Thessaloniki, Greece | Projects</div></div>"""
    page = (
        "<title>Open positions - iGLASS</title>"
        + card
        + card.replace("a1", "b2").replace("Engineer", "Submit your CV for future openings")
    )
    result = parse_board(spec, page)
    assert len(result.postings) == result.skipped == 1
    for changed in (
        page.replace("iGLASS", "Other"),
        page.replace("mb-3", "changed", 1),
        page.replace("iglass", "another", 1),
        page + card,
        page + '<a href="/iglass/2" rel="next">Next</a>',
    ):
        with pytest.raises(ValueError, match="SmartCV"):
            parse_board(spec, changed)
    async with PublicHTTP(Settings()) as client:
        for path in ("/other/job/a1", "/iglass/apply/a1", "/iglass/job/../apply", "/iglass?filter=1"):
            with pytest.raises(CollectionError, match="SmartCV"):
                client.destination("https://apply.smartcv.co" + path, spec)


@pytest.mark.parametrize(
    ("sid", "account", "name"),
    [
        ("seed-aktor", "aktor", "Aktor"),
        ("seed-avax", "avax-sa", "AVAX S.A"),
        ("olympia-odos-gr", "olympiaodosoperation", "Olympia Odos Operation S.A."),
    ],
)
async def test_infrastructure_smartcv_descriptions_require_correct_card(
    reviewed_boards, no_dns, sid, account, name
):
    source = reviewed_boards[sid]
    board = f"""<title>Openings - {name}</title><div class="mb-3">
      <a href="/{account}/job/q1"><h3>Lead engineer</h3></a>
      <div>Patras, Greece | Projects</div></div>"""
    with pytest.raises(ValueError, match="SmartCV"):
        parse_board(source, board.replace(name, "A different employer", 1))
    with pytest.raises(ValueError, match="reviewed vacancy section"):
        parse_board(source, board.replace(f"/{account}/", "/other/"))
    with pytest.raises(ValueError, match="SmartCV"):
        parse_board(source, board + '<a href="/other/job/q2">Second account</a>')
    title = "Lead engineer"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == f"/{account}/":
            return httpx.Response(200, text=board)
        assert request.url.path == f"/{account}/job/q1"
        detail = f'<h3 class="mb-0">{title}</h3><div id="job_description">Supervise works.</div>'
        return httpx.Response(200, text=detail)

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
        assert not result.rejected and not result.partial_reason
        (job,) = result.postings
        assert job.description == "Supervise works."
        assert job.company == source.options["employer"]
        assert job.published_at is None and geography(job)[0] == GREECE_BASED
        title = "Different position"
        changed = await ADAPTERS["html"].collect(client, source)
        assert not changed.postings and changed.partial_reason


@pytest.mark.parametrize("sid", ["gek-terna-energy-widget", "seed-ellaktor"])
async def test_all_departments_still_require_the_right_account(reviewed_boards, no_dns, sid):
    spec = reviewed_boards[sid]
    name = spec.options["widget_name"]

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            json={
                "name": name,
                "jobs": [
                    {
                        "title": "Engineering lead",
                        "department": "Construction",
                        "country": country,
                        "url": f"https://apply.workable.com/j/{code}/",
                        "shortcode": code,
                    }
                    for country, code in (("Greece", "G1"), ("Italy", "I2"))
                ],
            },
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
        assert [geography(p)[0] for p in result.postings] == [GREECE_BASED, "relocation_required"]
        name = "Unrelated group"
        with pytest.raises(CollectionError, match="schema"):
            await ADAPTERS[spec.adapter].collect(client, spec)


def test_greek_board_both_job_paths_and_badges(reviewed_boards):
    source = reviewed_boards["seed-infinite-orbits"]
    html = """<article class="io-c-card"><h3><a href="/jobs/123">Systems Lead</a>
        <span class="io-c-badge">New</span></h3></article>"""
    assert parse_board(source, html).postings[0].title == "Systems Lead"
    for prefix in ("/job/", "/el/job/"):
        html = f"""<div class="aggelia-row-card"><h4 class="aggelia-row-title">Engineer</h4>
            <p class="aggelia-row-company">Test</p><a href="{prefix}123/view">View</a></div>"""
        (role,) = parse_board(reviewed_boards["ergazomenos-gr"], html).postings
        assert role.url.endswith(prefix + "123/view")


async def test_explicit_closed_ad_requires_a_matching_url(reviewed_boards):
    spec = reviewed_boards["ergazomenos-gr"]
    html = """<div class="aggelia-row-card"><h4 class="aggelia-row-title">Engineer</h4>
        <p class="aggelia-row-company">Test</p><a href="/job/123/view">View</a></div>"""
    (role,) = parse_board(spec, html).postings

    class Example:
        final = role.url

        async def get(self, url, source):
            return httpx.Response(
                200,
                request=httpx.Request("GET", self.final),
                text='<h1 class="job-unavailable-title">Η συγκεκριμένη αγγελία δεν είναι πλέον διαθέσιμη</h1>',
            )

    client = Example()
    assert await ADAPTERS["html"].enrich_listing(client, spec, role) == "detail_closed"
    client.final = role.url + "/other"
    assert await ADAPTERS["html"].enrich_listing(client, spec, role) == "parser_failure"


def test_structured_vocabulary_remote_scope_and_unknown_types():
    posting = {
        "@type": ["Thing", "https://schema.org/JobPosting"],
        "name": "Test Engineer",
        "jobLocationType": ["TELECOMMUTE"],
        "applicantLocationRequirements": [{"name": "Greece"}],
    }
    rows = [
        {"@type": 42},
        {"@type": "https://other.invalid/JobPosting"},
        posting,
        {**posting, "applicantLocationRequirements": [{"name": "Greece"}, {"name": "Italy"}]},
        {**posting, "jobLocation": {"address": {"addressCountry": "IT"}}},
    ]
    html = f'<script type="application/ld+json">{json.dumps(rows)}</script>'
    roles, bad = structured(html, "https://example.org/1", "Example")
    assert bad == 0 and len(roles) == 3 and roles[0].title == "Test Engineer"
    assert geography(roles[0]) == (GREECE_BASED, "remote")
    assert all(geography(job)[0] != GREECE_BASED for job in roles[1:])


def test_position_panel_pairs_visible_titles_with_embedded_descriptions():
    card = {
        "id": "A",
        "title": "Test Engineer",
        "body": "$undefined",
        "expandedContent": "$L2",
        "apply": {"position": "Test Engineer"},
    }
    stream = (
        json.dumps(card, separators=(",", ":"))
        + '\n2:["$","p",null,{"children":"Run engineering projects."}]'
    )
    html = """<section data-section-id="sec-careers-positions"><h3><button>
        <span>Test Engineer</span><span>More</span></button></h3></section>"""
    html += f"<script>self.__next_f.push({json.dumps([1, stream])})</script>"
    (job,) = plastika_positions(BeautifulSoup(html, "lxml"), "https://example.org/careers")
    assert job.description == "Run engineering projects." and job.location is None
    with pytest.raises(ValueError):
        plastika_positions(
            BeautifulSoup(html.replace("<span>Test", "<span>Wrong"), "lxml"),
            "https://example.org/careers",
        )


def test_marine_account_checks_selected_filters_and_card_company(reviewed_boards):
    source = reviewed_boards["seed-seamar"]
    filters = '<div class="clear-filters"><p class="list-group-item-text">Seamar Management SA</p></div>'
    card = """
        <h2 class="list-body-title">JOB</h2>
        <article class="col-xs-12"><header>
        <a href="/job/123/example"><h2 class="aggelia-title">Director</h2></a></header>
        <ul class="info-list"><li class="visible-xs"><strong>Seamar Management  SA</strong></li>
        <li><strong>Piraeus</strong></li></ul></article>"""
    empty = '<section class="list-body"><div class="alert-warning">No jobs found with the selected search filters!</div></section>'
    assert not parse_board(source, filters + empty).postings
    result = parse_board(source, filters * 2 + card)
    assert len(result.postings) == 1
    assert result.postings[0].location == "Piraeus"
    for html in (empty, card, filters + filters.replace("Seamar", "Other") + empty):
        with pytest.raises(ValueError, match="filter"):
            parse_board(source, html)
    with pytest.raises(ValueError, match="advertisement does not match"):
        parse_board(source, filters + card.replace("Seamar", "Other"))
    with pytest.raises(ValueError, match="count does not match"):
        parse_board(source, filters + card.replace("JOB", "2 JOBS"))


def test_indexed_employer_requires_complete_matching_page(reviewed_boards):
    source = reviewed_boards["seed-piraeus-port-authority"]
    page = """
        <h1>Jobs at OlpMigration</h1><p><strong>1 job</strong> open</p>
        <li class="item job"><h3><a href="/job/olp-gr-example">Director</a></h3>
        <div class="co">OlpMigration</div>
        <div class="meta"><span>Piraeus, Greece</span><span>3 weeks ago</span></div></li>"""
    result = parse_board(source, page)
    assert result.postings[0].company == "Piraeus Port Authority"
    assert result.postings[0].published_at is None
    for change in (page.replace("1 job", "2 jobs"), page.replace("OlpMigration", "Other", 1)):
        with pytest.raises(ValueError, match="Employer index"):
            parse_board(source, change)


@pytest.mark.parametrize("problem", [None, "wrong_company", "missing_board", "duplicate_board"])
async def test_cenergy_requires_both_subsidiaries_and_preserves_employers(
    reviewed_boards, no_dns, problem
):
    source = reviewed_boards["seed-cenergy"].model_copy(update={"rate_limit": 10})
    seen = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        tenant = request.url.path.split("/")[1]
        seen.append(tenant)
        company = "CABLEL SA"
        if tenant == "CorinthPipeworks":
            if problem == "missing_board":
                return httpx.Response(403)
            if problem == "duplicate_board":
                return httpx.Response(302, headers={"Location": source.career_url})
            company = "" if problem == "wrong_company" else "CORINTH PIPEWORKS SA"
        return httpx.Response(
            200,
            text=f"""
                <table><tr class="data-row"><td><a class="jobTitle-link"
                href="/{tenant}/job/Director/123/">Director</a></td>
                <td class="colFacility"><span class="jobFacility">{company}</span></td>
                <td class="colLocation"><span class="jobLocation">Athens, GR</span></td></tr></table>""",
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert seen[:2] == ["HellenicCables", "CorinthPipeworks"]
    if problem:
        assert result.rejected or result.partial_reason
        assert [p.company for p in result.postings] == ["CABLEL SA"]
    else:
        assert [p.company for p in result.postings] == ["CABLEL SA", "Corinth Pipeworks"]
        assert len(result.listing_pages) == 2 and result.pages == 2
        assert result.rejected == 0 and not result.partial_reason


def test_maran_board_excludes_officer_intake_and_preserves_individual_roles(reviewed_boards):
    source = reviewed_boards["seed-maran-dry"]
    page = """
        <table><tr class="data-row"><td><a class="jobTitle-link"
        href="/MaranDryManagement/job/Maran-Dry-Management/518158502/">Maran Dry Management</a></td></tr>
        <tr class="data-row"><td><a class="jobTitle-link"
        href="/MaranDryManagement/job/Fleet-Director/10/">Fleet Director</a></td></tr></table>"""
    result = parse_board(source, page)
    assert result.skipped == 1
    assert [job.title for job in result.postings] == ["Fleet Director"]
    with pytest.raises(ValueError, match="No structured postings"):
        parse_board(source, "<p>Submit your CV here</p>")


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


@pytest.mark.parametrize("month", ["Νοέμβριος", "Νοεμβρίου"])
def test_listing_date_reads_published_greek_month_name(month):
    tag = BeautifulSoup(f'<time datetime="09 {month} 2026">09 {month} 2026</time>', "lxml")
    assert listing_date(
        tag,
        {
            "publication_selector": "time",
            "publication_format": "%d/%m/%Y",
            "publication_greek_month": True,
        },
    ) == datetime(2026, 11, 9)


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


@pytest.mark.parametrize("second_page", [2, 1])
async def test_facetwp_checks_the_server_page_before_marking_complete(no_dns, second_page):
    source = SourceSpec(
        source_id="fixture-recruiter",
        name="Fixture recruiter",
        adapter="html",
        access_policy="approved_public",
        career_url="https://jobs.example.com/jobs/",
        allowed_hosts=["jobs.example.com"],
        rate_limit=10,
        options={
            "employer": "Fixture recruiter",
            "entry_selector": "article",
            "link_selector": "a",
            "location_selector": "span",
            "facetwp_pagination": True,
        },
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        page = second_page if request.url.params.get("_paged") == "2" else 1
        pager = {"page": page, "per_page": 1, "total_rows": 2, "total_pages": 2}
        state = {"prefix": "_", "preload_data": {"settings": {"pager": pager}}}
        return httpx.Response(
            200,
            text=f'<article><a href="/job/{page}">Role {page}</a><span>Athens</span></article>'
            f"<script>window.FWP_JSON = {json.dumps(state)};</script>",
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.pages == 2
    assert bool(result.partial_reason) == (second_page == 1)


@pytest.mark.parametrize("response_kind", ["empty", "wrong_total", "lost_filter"])
async def test_recruiter_search_requires_the_reviewed_filter_and_result_count(no_dns, response_kind):
    source = SourceSpec(
        source_id="fixture-recruiter",
        name="Fixture recruiter",
        adapter="html",
        access_policy="approved_public",
        career_url="https://jobs.example.com/jobs/?location=Greece",
        allowed_hosts=["jobs.example.com"],
        rate_limit=10,
        options={
            "employer": "Fixture recruiter",
            "entry_selector": "article",
            "empty_selector": "p.empty",
            "listing_total_selector": "p.total",
            "listing_total_pattern": r"Found ([0-9]+) jobs",
            "preserve_listing_scope": True,
        },
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if response_kind == "lost_filter" and request.url.query:
            return httpx.Response(302, headers={"Location": "/jobs/"})
        count = int(response_kind == "wrong_total")
        return httpx.Response(
            200, text=f'<p class="total">Found {count} jobs</p><p class="empty">No results</p>'
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        adapter = ADAPTERS["html"]
        if response_kind == "empty":
            assert not (await adapter.collect(client, source)).postings
        else:
            with pytest.raises(CollectionError) as error:
                await adapter.collect(client, source)
            assert error.value.outcome == "parser_failure"


async def test_public_transport_preserves_non_ascii_response_headers(policy, no_dns):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, headers=[(b"x-publisher-label", "Career’s page".encode())], text="Vacancies"
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        response = await client.get(policy.career_url, policy)

    assert response.text == "Vacancies"
    assert response.headers["x-publisher-label"] == "Career’s page"


async def test_verification_interstitial_does_not_count_as_an_empty_board(policy, no_dns):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text="<title>One moment, please...</title>Please wait while your request is being verified",
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(CollectionError) as exc:
            await client.get(policy.career_url, policy)
    assert exc.value.outcome == "temporarily_unavailable"


@pytest.mark.parametrize(
    ("title", "has_structured_detail"),
    [("Project Director", True), ("Project Direc…", True), ("Project Director", False)],
)
async def test_reviewed_job_card_enriches_from_its_own_detail(
    policy, no_dns, title, has_structured_detail
):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Job publisher",
                "entry_selector": "article",
                "link_selector": "a",
                "title_selector": "h2",
                "title_by_path": {"/job/removed": "Removed vacancy"},
                "location_selector": "span.city",
                "publication_selector": "time",
                "detail_structured": True,
                "detail_fallback_title_selector": "h1",
                "detail_fallback_description_selector": ".description",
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
            if not has_structured_detail:
                return httpx.Response(
                    200,
                    text='<h1>Project Director</h1><p class="description">Set the programme budget.</p>',
                )
            return httpx.Response(
                200, text=f'<script type="application/ld+json">{json.dumps(evidence)}</script>'
            )
        if request.url.path == "/job/removed":
            return httpx.Response(404)
        return httpx.Response(
            200,
            text=f'<article><h2>{title}</h2><a href="/job/1">Read more</a>'
            '<span class="city">Athens</span>'
            '<time datetime="2026-12-10">10 December</time></article>'
            '<article><a href="/job/removed">Read more</a></article>',
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.partial_reason is None
    assert result.unavailable_details == 1
    assert len(result.postings) == 1
    job = result.postings[0]
    assert job.title == "Project Director"
    assert job.company == ("Engineering firm" if has_structured_detail else "Job publisher")
    assert job.description.startswith("Set the programme budget")
    assert job.evidence.get("job_posting") == (evidence if has_structured_detail else None)
    assert job.published_at == datetime(2026, 12, 10)


async def test_old_listing_badge_skips_card_and_preserves_recent_detail(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Job publisher",
                "entry_selector": "article",
                "link_selector": "a",
                "detail_description_selector": ".description",
                "entry_skip_selector": 'span.age:-soup-contains-own("μήνες")',
            },
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/job/recent":
            return httpx.Response(200, text='<p class="description">Lead the team.</p>')
        assert request.url.path != "/job/old"
        return httpx.Response(
            200,
            text='<article><a href="/job/recent">Programme Lead</a><span class="age">πριν 1 μήνα</span></article>'
            '<article><a href="/job/old">Project Lead</a><span class="age">πριν 2 μήνες</span></article>',
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.partial_reason is None
    assert result.skipped == 1
    (recent,) = result.postings
    assert recent.description == "Lead the team."


@pytest.mark.parametrize(
    "total, partial", [(1, None), (2, "The public page contains 1 of 2 Phenom results")]
)
async def test_public_phenom_jobs_use_embedded_dates_and_result_count(policy, no_dns, total, partial):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Example",
                "phenom_job_url_prefix": "/gb/en/job/",
                "detail_structured": True,
                "prefer_listing_publication": True,
            },
        }
    )
    job = {
        "jobId": "123",
        "title": "Technical Programme Manager",
        "country": "Greece",
        "location": "Athens, Greece",
        "postedDate": "2026-12-10T09:30:00.000+0200",
    }
    content = {"eagerLoadRefineSearch": {"status": 200, "totalHits": total, "data": {"jobs": [job]}}}
    detail = {
        "@type": "JobPosting",
        "title": job["title"],
        "description": "Lead the engineering programme.",
        "datePosted": "2026-12-11",
    }

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/gb/en/job/123":
            return httpx.Response(
                200, text=f'<script type="application/ld+json">{json.dumps(detail)}</script>'
            )
        return httpx.Response(200, text=f"<script>phApp.ddo = {json.dumps(content)};</script>")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.partial_reason == partial
    (posting,) = result.postings
    assert posting.url.endswith("/gb/en/job/123")
    assert posting.location == "Athens, Greece"
    assert posting.published_at == datetime(2026, 12, 10, 7, 30)
    assert posting.description == detail["description"]


@pytest.mark.parametrize("repeat_page", [False, True])
async def test_paginated_phenom_targeted_jobs_check_total_and_unique_ids(policy, no_dns, repeat_page):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "career_url": "https://jobs.example.com/careers?keywords=Athens&from=0&s=1",
            "options": {
                "employer": "Example",
                "phenom_search_key": "targetedJobs",
                "phenom_page_size": 2,
                "phenom_job_url_prefix": "/job/",
                "preserve_listing_scope": True,
                "detail_structured": True,
            },
        }
    )
    offsets = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.startswith("/job/"):
            assert offsets == [0, 2]
            return httpx.Response(
                200,
                text='<script type="application/ld+json">'
                '{"@type":"JobPosting","title":"Technical Programme Manager","description":"Lead a programme."}'
                "</script>",
            )
        assert request.url.params["keywords"] == "Athens"
        offset = int(request.url.params.get("from", "0"))
        offsets.append(offset)
        if offset:
            assert request.url.params["s"] == "1"
        identifiers = ["1", "2"] if offset == 0 else ["1" if repeat_page else "3"]
        rows = [
            {"jobId": job_id, "title": "Technical Programme Manager", "location": "Athens, Greece"}
            for job_id in identifiers
        ]
        data = {"targetedJobs": {"status": 200, "totalHits": 3, "data": {"jobs": rows}}}
        return httpx.Response(200, text=f"<script>phApp.ddo = {json.dumps(data)};</script>")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.pages == 2
    assert [job.requisition for job in result.postings] == (
        ["1", "2"] if repeat_page else ["1", "2", "3"]
    )
    assert bool(result.partial_reason) == repeat_page


async def test_phenom_detail_uses_matching_requisition_and_skips_explicit_closure(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Example",
                "phenom_job_url_prefix": "/job/",
                "detail_structured": True,
                "detail_closed_selector": 'h2 [data-ph-at-id="job-completion-info"]:-soup-contains("the job you are trying to apply for has been filled")',
            },
        }
    )
    rows = [
        {"jobId": job_id, "title": "Technical Programme Manager", "location": "Athens, Greece"}
        for job_id in ("1", "2")
    ]
    data = {"eagerLoadRefineSearch": {"status": 200, "totalHits": 2, "data": {"jobs": rows}}}
    detail = {
        "@type": "JobPosting",
        "title": "Technical Programme Director",
        "identifier": {"value": "1"},
        "description": "Lead the engineering programme.",
    }

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/job/1":
            return httpx.Response(
                200, text=f'<script type="application/ld+json">{json.dumps(detail)}</script>'
            )
        if request.url.path == "/job/2":
            return httpx.Response(
                200,
                text='<h2><div data-ph-at-id="job-completion-info">'
                "<span>We're sorry, the job you are trying to apply for has been filled.</span></div></h2>",
            )
        return httpx.Response(200, text=f"<script>phApp.ddo = {json.dumps(data)};</script>")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.partial_reason is None
    assert result.skipped == 1
    (posting,) = result.postings
    assert posting.title == detail["title"]
    assert posting.description == detail["description"]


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


async def test_job_title_from_card_text_excludes_the_description_link_label(policy, no_dns):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Example",
                "entry_selector": "li",
                "link_selector": "a",
                "title_from_entry_text": True,
            },
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200, text='<ul><li>Technical Manager · <a href="/job/1">Job Description</a></li></ul>'
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)

    assert result.partial_reason is None
    assert [(posting.title, posting.url) for posting in result.postings] == [
        ("Technical Manager", "https://jobs.example.com/job/1")
    ]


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


@pytest.mark.parametrize(
    "first_result,changed,expected", [(200, False, 1), (403, False, 2), (200, True, 2)]
)
async def test_only_successful_identical_details_are_reused_within_a_search(
    policy, no_dns, first_result, changed, expected
):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "career_url": "https://jobs.example.com/one",
            "options": {
                "employer": "Fixture",
                "entry_selector": "article",
                "link_selector": "a",
                "detail_description_selector": "main",
                "additional_listing_urls": ["https://jobs.example.com/two"],
            },
        }
    )
    requests = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/ad":
            requests.append(request.url)
            return httpx.Response(
                first_result if len(requests) == 1 else 200, text="<main>Job details</main>"
            )
        title = "Revised" if changed and request.url.path == "/two" else "Original"
        return httpx.Response(200, text=f'<article><a href="/ad">{title}</a></article>')

    for _ in range(2):
        requests.clear()
        async with PublicHTTP(
            Settings(http_retries=1), transport=httpx.MockTransport(handler)
        ) as client:
            result = await ADAPTERS["html"].collect(client, source)
        assert len(requests) == expected
        assert result.reused_details == 2 - expected
        assert len(result.postings) == 1 and result.postings[0].description == "Job details"
        assert bool(result.partial_reason) == (first_result != 200)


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


async def test_shore_board_after_closed_preamble_requires_explicit_evidence(no_dns):
    source = next(s for s in registry_specs()[0] if s.source_id == "seed-marine-trust")
    preamble = "<html><body><textarea></textarea></body></html>"
    body = (
        '<div class="wpb_wrapper"><p>At this moment there are no&nbsp;vacancies, '
        "but please make sure to check this page regularly.</p></div>"
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=preamble + "<html><body>" + body + "</body></html>")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
        assert not result.postings and not result.partial_reason and not result.rejected
        body = "<p>Submit your CV</p>"
        with pytest.raises(CollectionError, match="explicit empty-state evidence"):
            await ADAPTERS["html"].collect(client, source)
        body = (
            '<script type="application/ld+json">'
            '{"@type":"JobPosting","title":"Fleet Technical Director","url":"/job/1"}'
            "</script>"
        )
        result = await ADAPTERS["html"].collect(client, source)
        assert [p.title for p in result.postings] == ["Fleet Technical Director"]


async def test_shore_rows_do_not_reuse_an_unrelated_application_link(no_dns):
    source = next(s for s in registry_specs()[0] if s.source_id == "seacon-shore-careers")
    rows = "".join(
        f'<div class="e-con"><div class="e-con"><h2>{title}</h2></div>'
        '<div class="e-con"><h2>On Site</h2></div><div class="e-con">'
        '<h2>Athens</h2><a href="/tp-career/accounts/">Apply Now</a></div></div>'
        for title in ("Marine Superintendent", "Projects Engineer")
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=f'<div class="elementor-element-9848cf3">{rows}</div>')

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert len({canonical(p.url) for p in result.postings}) == 2
    for posting in result.postings:
        assert posting.location == "Athens" and posting.published_at is None
        assert not posting.application_url and "accounts" not in posting.url


@pytest.mark.parametrize("separate_applications", [True, False])
async def test_inline_descriptions_have_distinct_links_and_separate_applications(
    policy, no_dns, separate_applications
):
    source = policy.model_copy(
        update={
            "adapter": "html",
            "options": {
                "employer": "Maritime recruitment agency",
                "entry_selector": "article",
                "title_selector": "h2",
                **({"link_selector": "a"} if separate_applications else {}),
                "description_selector": "p",
                "inline_descriptions": True,
            },
        }
    )

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        dry_link = '<a href="/apply?job=dry">Apply</a>' if separate_applications else ""
        engineering_link = '<a href="/apply?job=engineering">Apply</a>' if separate_applications else ""
        return httpx.Response(
            200,
            text=(
                f"<article><h2>Fleet Technical Director</h2><p>Lead a dry fleet.</p>{dry_link}</article>"
                f"<article><h2>Engineering Director</h2><p>Lead an engineering team.</p>{engineering_link}</article>"
            ),
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    first, second = result.postings
    assert first.description == "Lead a dry fleet."
    assert first.application_url == (
        "https://jobs.example.com/apply?job=dry" if separate_applications else None
    )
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


async def test_recruitee_xml_feed_keeps_dates_and_rejects_unreviewed_links(monkeypatch):
    from collectors import http as safe_http

    async def public_address(host, port):
        assert host == "careers.example.com"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", public_address)
    body = """<offers>
      <offer><id>11</id><title>Engineering Lead</title>
        <careers_url>https://careers.example.com/o/11</careers_url>
        <apply_url>https://careers.example.com/o/11/c/new</apply_url>
        <location>Athens, Greece</location><country_code>GR</country_code>
        <remote>false</remote><on_site>true</on_site>
        <published_at>2026-12-08 13:31:58 UTC</published_at>
      </offer>
      <offer><id>12</id><title>Technical Lead</title>
        <careers_url>https://careers.example.com/o/12</careers_url>
        <country_code>GR</country_code><locations>
          <location><city>Athens</city><country>Greece</country><country_code>GR</country_code></location>
          <location><city>Sofia</city><country>Bulgaria</country><country_code>BG</country_code></location>
        </locations>
      </offer>
      <offer><id>13</id><title>Service Lead</title>
        <careers_url>https://unreviewed.example/o/13</careers_url>
      </offer>
    </offers>"""

    def handle(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        assert request.url.path == "/api/feeds/offers.xml"
        return httpx.Response(200, text=body)

    spec = SourceSpec(
        source_id="fixture-recruitee-xml",
        name="Fixture recruiter",
        career_url="https://careers.example.com/api/feeds/offers.xml",
        adapter="recruitee",
        access_policy="approved_public",
        allowed_hosts=["careers.example.com"],
        options={"employer": "Fixture recruiter", "recruitee_xml": True},
    )
    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handle)) as client:
        result = await ATSCollector().validate(client, spec)
    local, multiple = result.postings
    assert result.rejected == 1
    assert local.published_at == datetime(2026, 12, 8, 13, 31, 58)
    assert local.arrangement == "onsite"
    assert local.application_url == "https://careers.example.com/o/11/c/new"
    assert geography(local)[0] == GREECE_BASED
    assert multiple.location == "Athens, Greece or Sofia, Bulgaria"
    assert geography(multiple)[0] != GREECE_BASED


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


@pytest.mark.parametrize("retry_status", [408, 429])
async def test_retry_after_and_invalid_rows(policy, no_dns, retry_status):
    hits = 0

    def handler(request):
        nonlocal hits
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        hits += 1
        if hits == 1:
            return httpx.Response(retry_status, headers={"Retry-After": "0"})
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


@pytest.mark.parametrize(
    "intake_title", ["Submit your CV for future openings", "Express your interest", "Join us"]
)
async def test_smartcv_listing_keeps_work_location_and_leaves_publication_unknown(
    policy, no_dns, intake_title
):
    html = f"""<div class="card-body pt-0">
      <div class="mb-3"><a href="/sample/job/123"><h3>Project Manager</h3></a>
        <div>Neo Psychiko, Attiki, Greece | Programme Management</div></div>
      <div class="mb-3"><a href="/sample/job/124"><h3>Technical Director</h3></a>
        <div>Wetzlar, Germany | Engineering</div></div>
      <div class="mb-3"><a href="/sample/job/pool"><h3>{intake_title}</h3></a>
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


async def test_teamtailor_rss_preserves_each_published_work_location(policy, no_dns):
    source = policy.model_copy(
        update={"adapter": "teamtailor", "options": {"employer": "Fixture employer"}}
    )
    xml = """
        <rss version="2.0" xmlns:tt="https://teamtailor.com/locations">
          <channel>
            <title>Employer vacancies</title>
            <link>https://jobs.example.com/</link>
            <description>Current openings</description>
            <item>
              <title>Technical Director</title>
              <link>https://jobs.example.com/job/1</link>
              <tt:locations>
                <tt:location><tt:city>Athens</tt:city><tt:country>Greece</tt:country></tt:location>
                <tt:location><tt:city>London</tt:city><tt:country>United Kingdom</tt:country></tt:location>
              </tt:locations>
            </item>
          </channel>
        </rss>
    """

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text=xml)

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["teamtailor"].collect(client, source)
    assert result.partial_reason is None
    assert len(result.postings) == 1
    posting = result.postings[0]
    assert posting.location == "Athens, Greece or London, United Kingdom"
    assert posting.country is None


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


@pytest.mark.parametrize(
    ("source_id", "wrap"),
    [
        ("seed-eas", '<main><section id="content">{}</section></main>'),
        ("seed-depa", '<div id="Content">{}</div>'),
    ],
)
def test_empty_greek_boards_require_unchanged_notice(reviewed_boards, source_id, wrap):
    spec = reviewed_boards[source_id]
    notice = spec.options["verified_empty_text"]
    assert not parse_board(spec, wrap.format(notice)).postings
    for changed in ("", "Recruitment", notice + '<a href="/job"></a>', notice + " New vacancy"):
        with pytest.raises(ValueError, match="notice changed"):
            parse_board(spec, wrap.format(changed))


def test_greek_inline_roles_keep_missing_evidence_unknown(reviewed_boards):
    elvo = parse_board(
        reviewed_boards["seed-elvo"],
        """
    <main><div class="news-accordion"><div class="accordion-item">
    <button class="accordion-header"><span class="acc-title">Procurement specialist</span>
    <span class="acc-date">1 Sep, 2026</span></button><div class="job-desc">Supplier evaluation</div>
    </div></div></main><footer>Thessaloniki, Greece</footer>""",
    ).postings[0]
    assert elvo.published_at == datetime(2026, 8, 31, 21)
    assert elvo.location is None and elvo.country is None
    assert elvo.description == "Supplier evaluation"
    for city, country in [("Φλώρινα", "GR"), ("Madrid", None)]:
        role = parse_board(
            reviewed_boards["seed-b-t-composites"],
            f"""
        <div class="elementor-widget-text-editor"><div class="elementor-widget-container">
        <h2>Θέση: Υπεύθυνος</h2><p><strong>Τοποθεσία:</strong> {city}</p>
        </div></div>""",
        ).postings[0]
        assert role.title == "Υπεύθυνος" and role.location == city
        assert role.country == country and role.published_at is None


def test_careernet_singular_greek_ad_still_requires_exact_advertiser(reviewed_boards):
    spec = reviewed_boards["seed-delta-tankers"]
    html = """
    <div class="clear-filters"><span class="list-group-item-text">Delta Tankers</span></div>
    <h2 class="list-body-title">ΘΕΣΗ ΕΡΓΑΣΙΑΣ</h2>
    <article class="col-xs-12"><header><a href="/aggelia/100/operator">Operator</a></header>
    <h2 class="aggelia-title">Operator</h2>
    <div class="info-list"><strong class="meta-title">Delta Tankers</strong></div></article>"""
    assert parse_board(spec, html).postings[0].company == "Delta Tankers"
    for wrong in [
        html.replace("Delta Tankers", "Other", 1),
        html.replace(">Delta Tankers</strong>", ">Other</strong>"),
        html + html,
    ]:
        with pytest.raises(ValueError, match="CareerNet"):
            parse_board(spec, wrong)


@pytest.mark.parametrize("valid", [True, False])
async def test_esa_job_section_excludes_profiles_and_requires_odes_on_detail(
    reviewed_boards, no_dns, valid
):
    source = reviewed_boards["seed-esa-bic-greece"].model_copy(update={"rate_limit": 10})

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/start-ups/":
            return httpx.Response(
                200,
                text="""
            <div class="jet-posts"><h4 class="entry-title"><a href="/company/">Profile</a></h4></div>
            <div class="jet-posts"><h4 class="entry-title">
            <a href="https://esa-bic.gr/odes-job-openings-sw/">Software Engineer</a></h4></div>""",
            )
        assert request.url.path == "/odes-job-openings-sw/"
        about = "About ODES" if valid else "About another company"
        return httpx.Response(
            200,
            text=f"""
        <div class="elementor-widget-text-editor"><p>Software Engineer, Full Stack</p>
        <p>Function: Software</p><p>Location: Remote · Athens lab</p><p>Type: Full-time</p>
        <p>{about}</p><p>Role details</p><a href="https://oodes.space/job?role=software">Link</a></div>""",
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    if not valid:
        assert result.partial_reason and not result.postings
        return
    (job,) = result.postings
    assert job.company == "ODES SPACE" and job.title == "Software Engineer, Full Stack"
    assert job.country == "GR" and job.published_at is None


@pytest.mark.parametrize("stamp", ["2026-12-11T19:11:33+02:00", None])
async def test_stasy_requires_dated_named_hiring_notice(reviewed_boards, no_dns, monkeypatch, stamp):
    monkeypatch.setattr("collectors.web.utcnow", lambda: datetime(2026, 12, 14))
    source = reviewed_boards["seed-stasy"].model_copy(update={"rate_limit": 10})
    title = "ΑΓΓΕΛΙΑ ΠΛΗΡΩΣΗΣ ΘΕΣΕΩΝ ΠΡΟΣΩΠΙΚΟΥ ΓΙΑ ΤΗ ΘΕΣΗ ΕΛΕΓΚΤΗ ΚΟΜΙΣΤΡΟΥ"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/νέα-ανακοινώσεις/":
            cards = "".join(
                f"""<article><h5 class="entry-title"><span class="light">{label}</span></h5>
                <a class="gem-slider-blog-link" href="/{slug}/"></a></article>"""
                for label, slug in [
                    (title, "%CE%B1"),
                    ("ΣΥΝΕΝΤΕΥΞΕΙΣ ΓΙΑ ΤΗΝ ΠΡΟΚΗΡΥΞΗ", "interview"),
                    ("ΔΙΑΓΩΝΙΣΜΟΣ", "tender"),
                ]
            )
            return httpx.Response(200, text=f'<div class="gem-blog-slider">{cards}</div>')
        assert request.url.path == "/α/"
        return httpx.Response(
            200,
            text=f"""<h1 class="elementor-heading-title">{title}</h1>
            <meta property="article:published_time" content="{stamp}">""",
        )

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    if stamp:
        (job,) = result.postings
        assert job.title == "ΕΛΕΓΚΤΗ ΚΟΜΙΣΤΡΟΥ"
        assert job.published_at == datetime(2026, 12, 11, 17, 11, 33) and job.location is None
    else:
        assert result.partial_reason and not result.postings
