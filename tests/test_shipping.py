from datetime import datetime
from urllib.parse import parse_qs

import httpx
import pytest
from bs4 import BeautifulSoup
from sqlalchemy import select

from app.config import Settings
from app.intelligence import ingest_item
from app.models import Discovery, Employer
from app.orchestration import validated_shipping_count
from app.ranking import geography
from app.registry import employer_for, registry_specs, save_source
from collectors import http as safe_http
from collectors.hsa import HSA_SOURCE
from collectors.http import INTERTANKO_SEARCH, CollectionError, PublicHTTP
from collectors.intertanko import member_page
from collectors.registry import ADAPTERS
from collectors.wima import PROFILES, member_profile

FIELD = "abcd" * 8
FORM = f"""<form id="searchForm" method="post" action="{INTERTANKO_SEARCH}">
  <input type="hidden" name="{FIELD}" value="1">
  <select name="country"><option value="Greece" selected>Greece</option></select></form>"""
MEMBERS = (
    FORM
    + """
<ul class="pagination"><li class="active page-item"><a>1</a></li></ul>
<div class="compamyPanel memberPanel"><h3>Example Tankers SA</h3>
<div class="address">1 Main St, Piraeus 18540 Greece</div><div>staff</div>
<a href="https://tankers.example.org/">Website</a></div>
<div class="compamyPanel"><h3>Associate Ltd</h3><div class="address">Athens Greece</div></div>
"""
)


def test_shipping_target_counts_reviewed_names_once_and_keeps_distinct_subsidiaries(
    session, monkeypatch
):
    from app.db import utcnow

    monkeypatch.setattr(
        "app.orchestration.load_yaml",
        lambda path: {"shipping_reporting_aliases": {"Sample Shipping Ltd": "Sample Shipping"}},
    )
    for name in ("Sample Shipping", "Sample Shipping Ltd", "Sample Dry", "Sample Tankers"):
        company = employer_for(session, name, "maritime")
        company.country = "GR"
        company.website = "https://example.org/"
        company.validated_at = utcnow()
    assert validated_shipping_count(session) == 3
    assert len(session.scalars(select(Employer)).all()) == 4


@pytest.fixture(scope="module")
def specs():
    return {s.source_id: s.model_copy(update={"rate_limit": 1000}) for s in registry_specs()[0]}


@pytest.fixture
def transport(monkeypatch):
    async def address(host, port):
        assert port == 443
        return "8.8.8.8"

    monkeypatch.setattr(safe_http, "public_address", address)

    def build(respond):
        def dispatch(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /")
            return respond(request)

        return PublicHTTP(Settings(), transport=httpx.MockTransport(dispatch))

    return build


async def test_hsa_requires_reviewed_companies_and_skips_individuals(session, transport, specs):
    source = specs[HSA_SOURCE]
    spec = source.model_copy(
        update={"options": {**source.options, "reviewed_companies": ["Example Trading SA"]}}
    )
    card = """<article class="hsa-dir__card"><h3 class="hsa-dir__name">Example Trading SA</h3>
        <div class="hsa-dir__line">3 Dock Road, 185 35 Piraeus, Greece</div>
        <div class="hsa-dir__line">contact field</div>
        <a class="hsa-dir__web" href="https://example.org/">Company</a></article>"""
    people = f'<div class="hsa-dir__grid" data-panel="members">{card}</div>'

    async def collect(content):
        body = people + f'<div class="hsa-dir__grid" data-panel="companies">{content}</div>'
        async with transport(lambda request: httpx.Response(200, text=body)) as client:
            return await ADAPTERS[spec.adapter].collect(client, spec)

    result = await collect(card + card.replace("Example Trading SA", "Unapproved SA"))
    assert not result.partial_reason and len(result.items) == 1
    item = result.items[0]
    assert "contact field" not in str(item) and item["listed_url"] == "https://example.org/"
    for location in ["Greece", "5 Main St, London", "3 Dock Road, +30 212 555 1000 Greece"]:
        changed = await collect(card.replace(item["evidence"], location))
        assert changed.partial_reason and not changed.items
    with pytest.raises(CollectionError):
        await collect(card * 2)
    save_source(session, spec)
    ingest_item(session, spec, item, complete=False)
    company = session.scalar(select(Employer))
    assert not company.validated_at
    ingest_item(session, spec, item, complete=True)
    assert company.validated_at and company.country == "GR"


async def test_member_filter_is_read_only_and_excludes_associates(transport, specs):
    spec = specs["seed-intertanko"]

    def respond(request):
        assert request.headers["host"] == "intertanko.com"
        assert request.url.path == "/about-us/membership/member-search"
        if request.method == "GET":
            return httpx.Response(200, text=FORM)
        assert parse_qs(request.content.decode(), keep_blank_values=True) == {
            "country": ["Greece"],
            "keyword": [""],
            FIELD: ["1"],
        }
        return httpx.Response(200, text=MEMBERS)

    async with transport(respond) as client:
        result = await ADAPTERS["directory"].collect(client, spec)
        for invalid in [specs["seed-intercargo"], spec.model_copy(update={"access_policy": "pending"})]:
            with pytest.raises(CollectionError):
                await client.intertanko_greece(invalid, FIELD, 0)
        with pytest.raises(CollectionError):
            await client.intertanko_greece(spec, "country", 0)
    assert result.pages == 2 and result.skipped == 1
    assert [r["name"] for r in result.items] == ["Example Tankers SA"]
    assert FIELD not in str(result.items) and "staff" not in str(result.items)


async def test_post_redirect_is_never_followed(transport, specs):
    def redirect(request):
        assert request.method == "POST"
        return httpx.Response(307, headers={"location": "https://intertanko.com/other"})

    async with transport(redirect) as client:
        with pytest.raises(CollectionError):
            await client.intertanko_greece(specs["seed-intertanko"], FIELD, 0)


def test_directory_rejects_lost_filter_or_incomplete_page():
    for html in (
        MEMBERS.replace("selected", ""),
        MEMBERS.replace("<a>1</a>", "<a>2</a>"),
        MEMBERS.replace("</ul>", '<li class="page-item"><a onclick="setPage(1)">2</a></li></ul>'),
        MEMBERS.replace("Athens Greece", "London UK"),
    ):
        with pytest.raises(ValueError):
            member_page(BeautifulSoup(html, "lxml"), 1)


def test_membership_evidence_and_existing_employer(session, specs):
    spec = specs["seed-intertanko"]
    save_source(session, spec)
    company = employer_for(session, "Example Tankers", "maritime")
    item = member_page(BeautifulSoup(MEMBERS, "lxml"), 1)[0][0]
    for change in [{"membership": "associate"}, {"evidence": "Greece"}, {"directory": "unknown"}]:
        ingest_item(session, spec, {**item, **change}, complete=True)
        assert not session.scalar(select(Employer).where(Employer.validated_at.is_not(None)))
    ingest_item(session, spec, item)
    assert company.validated_at is None
    ingest_item(session, spec, item, complete=True)
    assert company.validated_at and company.website == item["listed_url"]
    discovery = session.scalar(select(Discovery).filter_by(employer_id=company.id))
    assert "INTERTANKO" in discovery.evidence["validation_basis"]
    assert discovery.status == "reviewed"


def test_wima_profile_is_individually_reviewed(session, specs):
    spec = specs["wima-members"].model_copy(
        update={
            "options": {
                "marine_businesses": {"example": "Example Repair"},
                "verify_greek_shipping_members": True,
            }
        }
    )
    save_source(session, spec)
    html = """<h1 class="bd-profile-title">Example Repair</h1>
    <ul class="bd-profile-contacts"><li>1 Example Street, 18540, Piraeus</li>
    <li>phone</li><li><a href="https://example.org/">website</a></li></ul>"""
    item = member_profile(html, PROFILES + "example/", "Example Repair")
    assert item["listed_url"] == "https://example.org/" and "phone" not in str(item)
    for bad in [html.replace("18540", "22233"), html.replace("Example Repair", "Another Ltd")]:
        with pytest.raises(ValueError):
            member_profile(bad, item["url"], "Example Repair")
    ingest_item(session, spec, {**item, "url": PROFILES + "unapproved/"}, complete=True)
    employer = session.scalar(select(Employer))
    assert not employer.validated_at
    ingest_item(session, spec, item, complete=True)
    assert employer.validated_at


async def test_only_the_reviewed_shore_panel_can_establish_empty(transport, specs):
    spec = specs["prominence-maritime-shore"]
    empty = '<p class="e-loop-nothing-found-message__text">No available positions at the moment</p>'
    other = f'<div role="tabpanel" aria-labelledby="sea">{empty}</div>'
    shore = '<div role="tabpanel" aria-labelledby="onshore">{}</div>'
    for body in [other, other + shore.format(""), shore.format(empty) * 2]:
        async with transport(lambda request, body=body: httpx.Response(200, text=body)) as client:
            with pytest.raises(CollectionError):
                await ADAPTERS[spec.adapter].collect(client, spec)
    async with transport(
        lambda request: httpx.Response(200, text=other + shore.format(empty))
    ) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
        assert not result.postings and not result.partial_reason


@pytest.mark.parametrize("sid", ["seed-pantheon-tankers", "seed-alpha-gas"])
async def test_shore_results_ignore_crew_jobs_and_require_explicit_status(transport, specs, sid):
    spec = specs[sid]
    job = """<ul class="jobs"><li><details class="job"><h3 class="job__title">Office Manager</h3>
        <div class="job__body">Manage the office</div></details></li></ul>"""
    empty = '<p class="no-vacancies">There are no vacancies at present.</p>'
    sea = '<section id="at-sea">' + job.replace("Office Manager", "Chief Engineer") + "</section>"

    async def collect(content):
        body = sea + f'<section id="on-shore">{content}</section>'
        async with transport(lambda request: httpx.Response(200, text=body)) as client:
            return await ADAPTERS[spec.adapter].collect(client, spec)

    assert not (await collect(empty)).postings
    result = await collect(job)
    assert [(ad.title, ad.description) for ad in result.postings] == [
        ("Office Manager", "Manage the office")
    ]
    for invalid in [job + empty, "<p>Submit your CV</p>"]:
        with pytest.raises(CollectionError):
            await collect(invalid)


async def test_numbered_ashore_jobs_survive_nested_columns_without_mixing_roles(transport, specs):
    spec = specs["seed-centrofin"]
    column = '<div class="wpb_text_column"><div class="wpb_wrapper">{}</div></div>'
    opening = "<p>At this moment we are seeking to employ</p>"
    row = """<p><strong>{}.</strong> a <strong>{}</strong> who will</p>
        <ul><li>{}</li></ul><p>The ideal candidate</p><ul><li>{}</li></ul>"""
    first = row.format(1, "Operator", "Coordinate crews", "Speaks English")
    second = row.format(2, "Superintendent", "Visit ships", "Has an engineering degree")
    body = column.format(column.format(opening + first) + second + "<p>Apply here</p>")

    async def collect(html):
        async with transport(lambda request: httpx.Response(200, text=html)) as client:
            return await ADAPTERS[spec.adapter].collect(client, spec)

    one, two = (await collect(body)).postings
    assert (one.title, two.title) == ("Operator", "Superintendent")
    assert one.url != two.url and "Visit ships" not in one.description
    assert "Has an engineering degree" in two.description and "Apply here" not in two.description
    assert not (two.country or two.location or two.published_at)
    for invalid in [
        body.replace(">2.", ">3."),
        body.replace(second, "<ul></ul>"),
        column.format(opening),
    ]:
        with pytest.raises(CollectionError):
            await collect(invalid)


@pytest.mark.parametrize("detail_status", [200, 202])
async def test_greece_search_cannot_override_foreign_or_missing_details(transport, specs, detail_status):
    spec = specs["seed-faststream"]
    index = """<section class="search-body"><h1 class="jobs-title">All  jobs near Greece</h1>
    <li class="job-result-item"><div class="job-title"><a href="/job/123">Fleet Manager Greece</a>
    </div><span>Greece | Europe | Athens</span><a href="/job/123/apply">Apply Now</a></li></section>"""
    detail = """<script type="application/ld+json">
    {"@type":"JobPosting","title":"Fleet Manager Greece","jobLocation":{"address":{
     "addressLocality":"Athens","addressRegion":"Ohio","addressCountry":"US"}}}</script>"""

    def respond(request):
        if request.url.path == "/jobs/greece-1":
            return httpx.Response(200, text=index)
        assert request.url.path == "/job/123"
        return httpx.Response(detail_status, text=detail if detail_status == 200 else "")

    async with transport(respond) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
    assert bool(result.partial_reason) == (detail_status == 202)
    assert result.retryable == (detail_status == 202)
    assert geography(result.postings[0])[0] != "greece_based"


async def test_pending_listing_response_is_incomplete_and_retryable(transport, specs):
    spec = specs["seed-faststream"]
    async with transport(lambda request: httpx.Response(202)) as client:
        with pytest.raises(CollectionError) as pending:
            await ADAPTERS[spec.adapter].collect(client, spec)
    assert pending.value.status == 202
    assert pending.value.outcome == "temporarily_unavailable"


@pytest.mark.parametrize("has_next", [True, False])
async def test_fleet_board_requires_all_advertised_pages(transport, specs, has_next):
    spec = specs["seed-fleet-management-limited"]
    row = """<h1 id="category-name">Fleet Management Limited Jobs</h1>
    <span class="paginationLabel">Results {0} – {0} of 2</span>
    <table id="searchresults"><tr class="data-row"><td class="colTitle">
    <a class="jobTitle-link" href="/job/{0}">Manager {0}</a></td>
    <td class="colFacility"><span class="jobFacility">Mumbai</span></td></tr></table>"""
    page_two = '<div class="pagination"><a title="Page 2" href="/second">2</a></div>'

    def respond(request):
        if request.url.path == "/second":
            return httpx.Response(200, text=row.format(2))
        return httpx.Response(200, text=row.format(1) + (page_two if has_next else ""))

    async with transport(respond) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
    assert bool(result.partial_reason) != has_next
    assert len(result.postings) == (2 if has_next else 1)
    assert all(job.location == "Mumbai" for job in result.postings)


@pytest.mark.parametrize("detail", ["matching", "other title", "missing body", "redirect"])
async def test_marine_site_roles_need_the_matching_advert_even_after_lookback(transport, specs, detail):
    spec = specs["marine-careernet-jobs"]
    card = """<article class="col-xs-12">
      <header><a href="/job/123/example"><h2 class="aggelia-title">Site Manager</h2></a>
        <span class="badge">15/02</span></header>
      <ul class="info-list"><li class="visible-xs"><strong>Example</strong></li>
        <li><strong>Athens</strong></li></ul>
      <section class="par-block"><p>Short preview</p></section></article>"""
    body = """<h1 class="aggelia-title">Site Manager</h1>
      <section class="aggelia-body"><article><section class="text-wrap">
      You will supervise construction at shipyards in China.</section></article></section>"""

    def respond(request):
        if request.url.path == "/jobs":
            return httpx.Response(200, text=card, headers={"date": "Sun, 16 Feb 2020 10:00:00 GMT"})
        if detail == "redirect" and request.url.path == "/job/123/example":
            return httpx.Response(302, headers={"location": "/job/456/example"})
        if detail == "other title":
            return httpx.Response(200, text=body.replace("Site Manager", "Other title"))
        if detail == "missing body":
            return httpx.Response(200, text=body.replace("text-wrap", "other"))
        return httpx.Response(200, text=body)

    async with transport(respond) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
    if detail == "matching":
        assert not result.partial_reason
        assert geography(result.postings[0])[0] == "greece_needs_verification"
    else:
        assert result.partial_reason and not result.postings


async def test_marine_weekly_review_uses_full_description(transport, specs, monkeypatch):
    monkeypatch.setattr("collectors.web.utcnow", lambda: datetime(2026, 3, 10, 9))
    spec = specs["marine-careernet-jobs"]
    card = """<article class="col-xs-12">
      <header><a href="/job/123/example"><h2 class="aggelia-title">Fleet Manager</h2></a>
        <span class="badge">04/03</span></header>
      <ul class="info-list"><li class="visible-xs"><strong>Example</strong></li>
        <li><strong>Athens</strong></li></ul>
      <section class="par-block"><p>Short preview...</p></section></article>"""
    body = """<h1 class="aggelia-title">Fleet Manager</h1>
      <section class="aggelia-body"><article><section class="text-wrap">
      Experience with inspection scheduling is required.</section></article></section>"""

    def respond(request):
        if request.url.path == "/jobs":
            return httpx.Response(200, text=card, headers={"date": "Tue, 10 Mar 2026 10:00:00 GMT"})
        return httpx.Response(200, text=body)

    async with transport(respond) as client:
        result = await ADAPTERS[spec.adapter].collect(client, spec)
    assert "inspection scheduling" in result.postings[0].description
    assert result.postings[0].evidence["listing_only"] is False
    monkeypatch.setattr("collectors.web.utcnow", lambda: datetime(2026, 3, 15, 9))
    async with transport(respond) as client:
        old = await ADAPTERS[spec.adapter].collect(client, spec)
    assert old.postings[0].description == "Short preview..."
    assert old.postings[0].evidence["listing_only"] is True


async def test_panel_position_code_is_stable_across_renderings(transport, specs):
    spec = specs["messaritis-renewables-careers"]
    panel = """<div class="acc-group"><div class="acc-panel-title">
      <a href="#acceluid{}">Example - Athens (Κωδικός θέσης: XY1)</a></div>
      <div class="acc-panel-collapse">A full job description.</div></div>"""

    async def read(token):
        async with transport(lambda request: httpx.Response(200, text=panel.format(token))) as client:
            return (await ADAPTERS[spec.adapter].collect(client, spec)).postings[0]

    first, second = await read("ab12"), await read("cd34")
    assert first.requisition == second.requisition == "XY1"
    assert first.url == second.url and "#:~:text=" in first.url


async def test_group_widget_cannot_change_accounts(transport, specs):
    spec = specs["seed-enesel"]
    async with transport(
        lambda request: httpx.Response(200, json={"name": "Another", "jobs": []})
    ) as client:
        with pytest.raises(CollectionError, match="ATS response"):
            await ADAPTERS[spec.adapter].collect(client, spec)
