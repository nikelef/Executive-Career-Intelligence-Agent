from datetime import timedelta

import httpx

from app.career_discovery import careers_links, targets
from app.config import SourceSpec
from app.db import utcnow
from app.models import Source
from app.registry import import_registry, retire_unrelated_website, save_source
from app.reporting import source_rows
from app.source_websites import WebsiteLead, apply_website, directory_leads, identity_key
from collectors.base_collector import Collected
from collectors.web import WebCollector


def test_avin_retirement_preserves_evidence_and_unrelated_local_decisions(session):
    spec = SourceSpec(source_id="seed-avin-international", name="Avin International")
    source = save_source(session, spec)
    old = "https://avinfleet.com/"
    apply_website(source, WebsiteLead(spec.name, old, old, spec.name, "first_party"))
    evidence = source.settings["options"]["website_research"]
    retire_unrelated_website(source, spec)
    assert source.settings["base_url"] is None
    assert source.settings["options"]["superseded_website_research"] == evidence
    other = "https://example.org/"
    apply_website(source, WebsiteLead(spec.name, other, other, spec.name, "first_party"))
    retire_unrelated_website(source, spec)
    assert source.settings["base_url"] == other


def test_career_discovery_keeps_first_party_and_known_public_ats_leads():
    html = """
       <a href="/anthropino-dynamiko">Θέσεις εργασίας</a>
       <iframe src="https://apply.workable.com/employer/"></iframe>
       <a href="https://www.linkedin.com/company/employer/jobs">Careers</a>
       <a href="http://127.0.0.1/jobs">Careers</a>
       <a href="/docs/careers.pdf">Careers brochure</a>
       <a href="#careers">Careers</a>
    """
    assert careers_links(html, "https://employer.example/") == [
        {"url": "https://apply.workable.com/employer/", "label": "", "platform": "Workable"},
        {
            "url": "https://employer.example/anthropino-dynamiko",
            "label": "Θέσεις εργασίας",
            "platform": "Employer website",
        },
    ]


def test_greek_career_labels_and_icims_are_only_discovery_hints():
    html = """
       <a href="/people" aria-label="Εργαστείτε μαζί μας"></a>
       <a href="/el/πρόσληψη-προσωπικού/">Νέα</a>
       <a href="/procurement">Προκηρύξεις</a>
       <a href="https://careers-example.icims.com/">Career opportunities</a>
       <a href="https://example.icims.com.unrelated.test/">Career opportunities</a>
       <a href="https://unrelated.test/theseis-ergasias">Θέσεις εργασίας</a>
    """
    rows = careers_links(html, "https://employer.example/")
    assert rows[0]["platform"] == "iCIMS"
    assert [r["url"] for r in rows] == [
        "https://careers-example.icims.com/",
        "https://employer.example/people",
        "https://employer.example/el/πρόσληψη-προσωπικού/",
    ]


def test_career_discovery_rotates_through_reviewed_seeds_without_enabling_them(session):
    homepage = "https://employer.example/"
    config = {
        "batch_size": 1,
        "recheck_after_days": 42,
        "sites": {"seed-a": homepage, "seed-b": homepage, "seed-c": "https://different.example/"},
    }
    now = utcnow()
    for source_id in config["sites"]:
        seed = save_source(session, SourceSpec(source_id=source_id, name=source_id))
        apply_website(seed, WebsiteLead(source_id, homepage, homepage, source_id, "first_party"))
    session.flush()
    first = targets(session, config, now)
    assert [row.source_id for row in first] == ["seed-a"]
    first_source = session.get(Source, "seed-a")
    assert first_source is not None
    settings = first_source.settings
    first_source.settings = {
        **settings,
        "options": {
            **settings["options"],
            "career_discovery": {"checked_utc": now.isoformat(), "outcome": "no_link_found"},
        },
    }
    session.flush()
    assert [row.source_id for row in targets(session, config, now)] == ["seed-b"]
    assert [row.source_id for row in targets(session, config, now + timedelta(days=43))] == ["seed-b"]
    assert not first_source.enabled


def test_reviewed_feed_promotes_existing_seed_and_preserves_its_evidence(session):
    source_id = "seed-hellenic-cables"
    homepage = "https://www.hellenic-cables.com/"
    seed = save_source(session, SourceSpec(source_id=source_id, name="Hellenic Cables"))
    apply_website(seed, WebsiteLead(seed.name, homepage, homepage, seed.name, "first_party"))
    session.flush()
    import_registry(session)

    seed = session.get(Source, source_id)
    assert seed is not None
    assert seed.enabled and seed.adapter == "html"
    assert seed.operational_at is None
    assert seed.settings["options"]["website_research"]["evidence_url"] == homepage

    saved = SourceSpec.model_validate(seed.settings).model_copy(update={"enabled": False})
    save_source(session, saved)
    import_registry(session)
    assert not seed.enabled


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
