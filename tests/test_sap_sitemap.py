from datetime import datetime

import httpx
import pytest

from app.config import Settings, SourceSpec
from app.ranking import GREECE_BASED, geography
from collectors import http as safe_http
from collectors.http import CollectionError, PublicHTTP
from collectors.registry import ADAPTERS
from collectors.sap_sitemap import job_links, sap_posting

ORIGIN = "https://careers.example.com"
INDEX = ORIGIN + "/sitemap.xml"


def sitemap(*paths):
    rows = "".join(
        f"<url><loc>{ORIGIN}{path}</loc><lastmod>2026-12-11</lastmod></url>" for path in paths
    )
    return f'<urlset xmlns="http://www.google.com/schemas/sitemap/0.9">{rows}</urlset>'


@pytest.mark.parametrize(
    "xml",
    [
        "<urlset/>",
        "<urlset><url/></urlset>",
        "<sitemapindex/>",
        "<urlset>",
        "<!DOCTYPE urlset>" + sitemap("/job/Athens-Test/1/"),
        sitemap("/job/Athens-Test/1/").replace(ORIGIN, "https://other.example.com"),
        sitemap("/job/Athens-Test/1/").replace(ORIGIN, "http://careers.example.com"),
        sitemap("/job/%2e%2e/123/"),
        sitemap("/job/a%2Fb/123/"),
        sitemap("/apply/123/"),
        sitemap("/job/Athens-Test/1/?extra=value"),
        sitemap(*(f"/job/Athens-Test/{i}/" for i in range(501))),
    ],
)
def test_job_sitemap_rejects_unexpected_or_unbounded_indexes(xml):
    response = httpx.Response(200, text=xml, request=httpx.Request("GET", INDEX))
    with pytest.raises(CollectionError):
        job_links(response)


@pytest.fixture
def source(monkeypatch):
    async def resolve(host, port):
        assert host == "careers.example.com"
        return "93.184.215.14"

    monkeypatch.setattr(safe_http, "public_address", resolve)
    return SourceSpec(
        source_id="fixture-sap",
        name="Fixture employer",
        adapter="html",
        country="GR",
        career_url=INDEX,
        allowed_hosts=["careers.example.com"],
        access_policy="approved_public",
        rate_limit=10,
        options={
            "employer": "Fixture employer",
            "sap_job_sitemap": True,
            "publication_timezone": "Europe/Athens",
            "job_site_prefixes": {"Athens,-Greece": "Athens, Greece"},
        },
    )


def detail():
    return httpx.Response(
        200,
        text=(
            '<div class="job"><div class="joblayouttoken"><h1>Engineering Manager</h1></div>'
            '<div class="joblayouttoken displayTMD">09/10/2026</div>'
            '<div class="joblayouttoken">Job Description: Lead the engineering team.</div></div>'
        ),
    )


def test_short_year_only_on_reviewed_greek_metlen_pages(source):
    listed = ORIGIN + "/job/Athens,-Greece-Lead/123/"
    localized = ORIGIN + "/job/Athens,-Greece-Lead/11-el_GR/"
    response = httpx.Response(
        200,
        request=httpx.Request("GET", localized),
        text=detail().text.replace("09/10/2026", "21/12/26"),
    )
    spec = source.model_copy(update={"source_id": "seed-metlen"})
    assert sap_posting(response, spec, listed).published_at == datetime(2026, 12, 20, 22)
    with pytest.raises(ValueError):
        sap_posting(response, source, listed)
    response.request = httpx.Request("GET", localized.replace("el_GR", "en_GB"))
    with pytest.raises(ValueError):
        sap_posting(response, spec, listed)


async def test_job_sitemap_uses_job_dates_and_individual_work_sites(source):
    posted = "/job/Athens%2C-Greece-Engineering-Manager/123/"
    localized = "/job/Athens,-Greece-Engineering-Manager/42-en_GB/"
    other = "/job/Other-Engineering-Manager/456/"
    changed = "/job/Athens,-Greece-Engineering-Manager/789/"

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap(posted, posted, other, changed))
        if request.url.path.endswith("/123/"):
            return httpx.Response(302, headers={"location": localized})
        if request.url.path == changed:
            return httpx.Response(302, headers={"location": "/job/Other-Manager/17-en_GB/"})
        return detail()

    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert result.pages == 4 and len(result.postings) == 3
    assert not result.rejected and not result.partial_reason
    by_url = {job.url: job for job in result.postings}
    local = by_url[ORIGIN + localized]
    assert local.published_at == datetime(2026, 10, 8, 21)
    assert local.description == "Lead the engineering team."
    assert local.evidence["sitemap_job_url"] == ORIGIN + posted
    assert geography(local)[0] == GREECE_BASED
    assert sum(geography(p)[0] == GREECE_BASED for p in result.postings) == 1


@pytest.mark.parametrize("failure", ["missing_fields", "robots", "redirect", "gone", "transient"])
async def test_sitemap_cannot_claim_completion_without_readable_jobs(source, failure):
    def handler(request):
        if request.url.path == "/robots.txt":
            rules = "User-agent: *\nDisallow: /job/" if failure == "robots" else ""
            return httpx.Response(200, text=rules)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap("/job/Technical-Manager/123/"))
        assert failure != "robots"
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://other.example.com/job/1"})
        if failure == "gone":
            return httpx.Response(410)
        if failure == "transient":
            return httpx.Response(503)
        return httpx.Response(200, text="<h1>Sign in</h1>")

    async with PublicHTTP(Settings(http_retries=1), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
    assert not result.postings
    assert result.rejected or result.partial_reason
    assert result.retryable == (failure == "transient")


async def test_labeled_sitemap_limits_routes_and_preserves_deadlines(source):
    source.options.update(
        sap_labeled_fields=True,
        sitemap_path_prefixes=["/Greece/job/"],
        publication_format="%m/%d/%y",
        application_deadline_pattern=r"Apply until (\d{2}\.\d{2}\.\d{4})",
    )
    local = "/Greece/job/Athens-Site-Engineer/123/"
    abroad = "/job/Athens-Site-Engineer-GA/456/"
    fields = {
        "Primary Location": "Athens, Greece",
        "Requisition ID": "9876",
        "Posting Start Date": "11/24/26",
        "Job Description": "Apply until 30.11.2026",
    }

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap(abroad, local))
        assert request.url.path == local
        rows = "".join(
            f'<div class="joblayouttoken"><span class="joblayouttoken-label">{key}:</span>'
            f'<span class="rtltextaligneligible">{value}</span></div>'
            for key, value in fields.items()
        )
        return httpx.Response(200, text=f'<div class="job"><h1>Site Engineer</h1>{rows}</div>')

    async with PublicHTTP(Settings(), transport=httpx.MockTransport(handler)) as client:
        result = await ADAPTERS["html"].collect(client, source)
        (job,) = result.postings
        assert job.location == "Athens, Greece"
        assert job.requisition == "9876"
        assert job.published_at == datetime(2026, 11, 23, 22)
        assert job.closing_at == datetime(2026, 11, 30, 21, 59, 59, 999999)
        fields["Primary Location"] = "Athens, GA, USA"
        updated = await ADAPTERS["html"].collect(client, source)
        assert geography(updated.postings[0])[0] != GREECE_BASED
        source.options["sitemap_path_prefixes"] = ["/Greece/job/Other-"]
        with pytest.raises(CollectionError, match="No matching jobs"):
            await ADAPTERS["html"].collect(client, source)
