import httpx

from app.config import SourceSpec
from app.registry import save_source
from app.reporting import source_rows
from app.source_websites import WebsiteLead, apply_website, directory_leads, identity_key
from collectors.base_collector import Collected
from collectors.web import WebCollector


def test_directory_uses_an_unambiguous_named_website():
    html = """
    <article><h2>Example Maritime S.A.</h2><a href="https://example.com/">Site</a>
      <a href="https://www.linkedin.com/company/example/">Social</a></article>
    <article><h2>Ambiguous</h2><a href="https://first.example/">One</a>
      <a href="https://other.example/">Two</a></article>
    <article><h2>Unsafe</h2><a href="http://169.254.169.254">Internal</a></article>
    <article><h2>Malformed</h2><a href="https://example.com:81">Port</a></article>
    """
    directory = {"entries": "article", "name": "h2", "link": "a[href]", "publisher": "Association"}
    evidence_url = "https://association.example/members"

    leads = directory_leads(html, evidence_url, directory)

    assert leads == [
        WebsiteLead(
            "Example Maritime S.A.", "https://example.com/", evidence_url, "Association", "directory"
        )
    ]
    assert identity_key(leads[0].name) == identity_key("Example Maritime")


def test_website_evidence_preserves_source_readiness_and_config(session):
    source = save_source(
        session,
        SourceSpec(source_id="seed-example", name="Example", base_url="https://www.example.org/"),
    )
    careers = "https://example.com/jobs"
    first_party = WebsiteLead(
        "Example", "https://example.com/", careers, "Example", "first_party", careers
    )
    assert apply_website(source, first_party)
    assert not apply_website(source, first_party)
    assert not apply_website(
        source,
        WebsiteLead("Example", "https://other.example/", "https://publisher.example/", "P", "directory"),
    )
    session.flush()

    row = source_rows(session)[0]
    assert row["website_url"] == "https://example.com/"
    assert row["website_evidence_url"] == row["published_careers_page"] == careers
    assert row["audit_status"] == "careers_page_identified"
    assert source.settings["base_url"] == "https://www.example.org/"
    assert row["career_url"] is None
    assert row["enabled"] is False
    assert row["operational"] is False
    assert row["outcome"] == "not_attempted"


def test_html_listing_retains_the_advertised_company_and_ignores_general_applications():
    response = httpx.Response(
        200,
        request=httpx.Request("GET", "https://example.com/careers"),
        text="""
        <a class="job" href="/job/1"><h3>Engineering Director</h3>
          <span class="company">Example Subsidiary</span><span class="city">Athens, Greece</span></a>
        <a class="job" href="/job/2"><h3>Submit your CV</h3></a>
        """,
    )
    spec = SourceSpec(
        source_id="example-careers",
        name="Example",
        adapter="html",
        options={
            "entry_selector": "a.job",
            "title_selector": "h3",
            "location_selector": ".city",
            "company_selector": ".company",
            "employer": "Example Group",
        },
    )
    result = Collected()

    WebCollector().parse(response, spec, result, 0)

    assert result.skipped == 1
    assert len(result.postings) == 1
    assert result.postings[0].company == "Example Subsidiary"
    assert result.postings[0].location == "Athens, Greece"
    assert result.postings[0].url == "https://example.com/job/1"


def test_corrected_website_replaces_the_prior_research_url(session):
    source = save_source(session, SourceSpec(source_id="seed-example", name="Example"))
    assert apply_website(
        source,
        WebsiteLead(
            "Example",
            "https://old.example/",
            "https://old.example/",
            "Example",
            "first_party",
            "https://old.example/careers",
        ),
    )
    assert apply_website(
        source,
        WebsiteLead("Example", "https://new.example/", "https://new.example/", "Example", "first_party"),
    )
    assert source.settings["base_url"] == "https://new.example/"
    assert source.settings["options"]["website_research"]["careers_page"] is None
