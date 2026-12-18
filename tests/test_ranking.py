import pytest

from app.ranking import geography, normalize_salary, parse_amount, rank, title_config, title_key
from collectors.base_collector import Posting


def advertisement(**updates):
    return Posting(
        company="Example employer",
        title="Engineering Director",
        url="https://example.com/jobs/1",
        **updates,
    )


@pytest.mark.parametrize(
    ("updates", "expected"),
    [
        ({"location": "Athens, Greece"}, "greece_based"),
        ({"location": "Πειραιάς"}, "greece_based"),
        ({"location": "Chalandri"}, "greece_based"),
        ({"location": "Χαλάνδρι"}, "greece_based"),
        ({"location": "Chalandri / London"}, "relocation_required"),
        ({"country": "GR"}, "greece_based"),
        ({"location": "Athens", "arrangement": "hybrid"}, "greece_based"),
        ({"location": "Thessaloniki, Greece"}, "greece_based"),
        ({"location": "Athens, GA"}, "relocation_required"),
        ({"location": "Athens", "country": "US"}, "relocation_required"),
        ({"location": "Athens / Berlin"}, "relocation_required"),
        ({"location": "Nicosia, Greece"}, "relocation_required"),
        ({"location": "Λεμεσός, Κύπρος"}, "relocation_required"),
        ({"location": "Athens or Patras, Greece"}, "greece_based"),
        ({"location": "Athens or Sofia"}, "greece_needs_verification"),
        ({"location": "Remote - Europe, including Greece"}, "europe_remote_ambiguous"),
        (
            {"location": "Athens, Greece", "description": "Candidates must be based in London."},
            "greece_excluded",
        ),
        ({"description": "Eligible locations include Greece and Spain."}, "greece_needs_verification"),
        ({"description": "The founding team is based in Greece."}, "greece_needs_verification"),
        ({"location": "Remote, EMEA"}, "europe_remote_ambiguous"),
        ({"location": "Remote EU"}, "eu_eea_confirmed"),
        ({"arrangement": "remote", "description": "Work remotely from Greece."}, "greece_based"),
        (
            {"arrangement": "remote", "description": "Remote within the European Union."},
            "eu_eea_confirmed",
        ),
        (
            {"arrangement": "remote", "description": "Must reside in the United States."},
            "greece_excluded",
        ),
        (
            {"arrangement": "remote", "description": "Anywhere in the EU except Greece."},
            "greece_excluded",
        ),
        ({"location": "Remote"}, "greece_needs_verification"),
        ({"location": "Tokyo", "country": "JP"}, "relocation_required"),
        ({"location": "London"}, "relocation_required"),
        ({"location": None}, "greece_needs_verification"),
    ],
)
def test_geography(updates, expected):
    assert geography(advertisement(**updates))[0] == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("160k", 160000),
        ("160,000", 160000),
        ("160.000", 160000),
        ("1,234.50", 1234.5),
        ("1.234,50", 1234.5),
        ("15,5", 15.5),
        ("NaN", None),
        ("inf", None),
        ("not a value", None),
        (None, None),
        (True, None),
        (-1, None),
    ],
)
def test_amounts(raw, expected):
    assert parse_amount(raw) == expected


def test_salary_evidence():
    parsed = normalize_salary(advertisement(description="Annual base salary €160k–€185k."))
    assert parsed["annual_min_eur"] == 160000
    assert parsed["annual_max_eur"] == 185000
    assert parsed["type"] == "published_base"
    assert "evidence" in parsed


def test_non_base_salary_and_unknown():
    assert normalize_salary(advertisement())["type"] == "unknown"
    parsed = normalize_salary(advertisement(description="Annual total compensation EUR 190,000."))
    assert parsed["type"] == "published_total"
    assert rank(advertisement(), "greece_based", parsed, {}).criteria["compensation"] == "unknown"


def test_currency_conversion():
    salary = {
        "min": 180000,
        "max": 220000,
        "currency": "USD",
        "period": "year",
        "type": "published_base",
    }
    posting = advertisement(salary=salary)
    assert "annual_min_eur" not in normalize_salary(posting)
    assert "annual_min_eur" not in normalize_salary(
        posting, {"USD": {"eur_per_unit": 0.9, "date": "invalid"}}
    )
    assert "annual_min_eur" not in normalize_salary(
        posting, {"USD": {"eur_per_unit": 0.9, "date": "2026-12-01"}}
    )
    rate = {"eur_per_unit": 0.9, "date": "2026-12-01", "source": "fixture valuation"}
    converted = normalize_salary(posting, {"USD": rate})
    assert converted["annual_min_eur"] == 162000
    assert converted["annual_max_eur"] == 198000
    assert converted["fx"] == rate


def test_contract_and_inconsistent_salary():
    base = {"min": 1000, "max": 1200, "currency": "EUR", "period": "month", "type": "published_base"}
    assert "annual_min_eur" not in normalize_salary(
        advertisement(salary=base, employment_type="contract")
    )
    assert "annual_min_eur" not in normalize_salary(advertisement(salary={**base, "period": "day"}))
    assert normalize_salary(advertisement(salary=base))["annual_min_eur"] == 12000
    assert normalize_salary(advertisement(salary={**base, "max": 100}))["confidence"] == "conflicting"


def test_uncertain_compensation_and_mandatory_gate():
    profile = {
        "experience": [{"skills": ["CFD", "shipbuilding"]}],
        "independent_projects": [{"skills": ["Python"]}],
        "target_base_eur": 160000,
    }
    posting = advertisement(
        location="Athens",
        description="CFD and shipbuilding with Python.",
        mandatory=["Existing security clearance required."],
    )
    result = rank(posting, "greece_based", {}, profile)
    assert result.upper - result.lower == 20
    assert result.criteria["experience"] == ["CFD", "shipbuilding"]
    assert result.criteria["independent_projects"] == ["Python"]
    assert result.gate == "mandatory_evidence_required"
    salary = {"type": "published_base", "annual_min_eur": 160000}
    confirmed = rank(
        posting,
        "greece_based",
        salary,
        {**profile, "confirmed_qualifications": ["security clearance"]},
    )
    assert confirmed.upper == confirmed.lower
    assert confirmed.gate == "eligible"
    assert rank(posting, "greece_excluded", salary, profile).gate == "geography_ineligible"
    assert rank(advertisement(), "relocation_required", salary, {}).gate == "relocation_review"


def test_title_synonyms_and_exclusion():
    assert title_key("Τεχνικός Διευθυντής") == title_key("Technical Director")
    assert title_key("Defense Program Director") == title_key("Defence Programme Director")
    job = advertisement().model_copy(update={"title": "Junior Technical Manager"})
    assert rank(job, "greece_based", {}, {}).gate == "excluded_title"
    internships = job.model_copy(update={"title": "Internships"})
    assert rank(internships, "greece_based", {}, {}).gate == "excluded_title"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Senior Technical Project Manager - Space Business Unit", True),
        ("Technical Fleet Manager", True),
        ("Newbuildings & Plan Approval Engineer", True),
        ("Environmental Specialist", True),
        ("Digital, Data & AI Transformation Lead", True),
        ("Senior Accountant", False),
        ("Senior Account Manager - Maritime", False),
        ("Χειριστής Ελαστικοφόρου Φορτωτή", False),
        ("Senior Java Developer", False),
        ("Project Development & M&A Manager", False),
        ("Head of Internal Audit", False),
        ("Duty Baggage Services Supervisor", False),
        ("Senior SAP IT Project Manager", False),
        ("Senior Consultant – Pay Transparency, Reward & ESG (Social)", False),
        ("HR & ESG Manager", False),
    ],
)
def test_profile_scope(title, expected):
    posting = advertisement().model_copy(update={"title": title})
    assert rank(posting, "greece_based", {}, {}).criteria["profile_relevant"] is expected


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        ("Operations Manager", "Manage arrivals and room service.", False),
        ("Operation Manager – Dry Fleet", "Oversee our dry bulk fleet.", True),
        ("Operations Manager - Wet Fleet", "Coordinate the tanker fleet.", True),
        ("Operation Manager - Wet Fleet", "Manage a fleet of road trucks.", False),
        ("Head of Operations", "A shipping company in Piraeus.", True),
        ("Head of Operations", "Coordinate hotel and resort operations.", False),
        ("Head of Operations IT", "A shipping company in Piraeus.", False),
        ("Operations Manager", "Manage fleet operations and vessel schedules.", True),
        ("Senior Project Manager", "Manage delivery for wind farms.", True),
        ("General Manager", "Lead housekeeping and guest services.", False),
    ],
)
def test_generic_leadership_titles_require_role_context(title, description, expected):
    posting = advertisement().model_copy(update={"title": title, "description": description})
    profile = {"experience": [{"skills": ["delivery", "operations", "manage"]}]}
    assert rank(posting, "greece_based", {}, profile).criteria["profile_relevant"] is expected


@pytest.mark.parametrize(
    ("title", "description", "location", "work_skills", "project_skills", "expected"),
    [
        (
            "Senior Sustainability Advisor",
            "Lead environmental compliance engagements.",
            "Athens, Greece",
            ["Environmental management"],
            [],
            True,
        ),
        (
            "Senior Sustainability Advisor",
            "Lead environmental compliance engagements.",
            "Thessaloniki, Greece",
            ["Environmental management"],
            [],
            False,
        ),
        (
            "Senior Sustainability Advisor",
            "Lead environmental compliance engagements.",
            "Thessaloniki, Greece (Remote)",
            ["Environmental management"],
            [],
            False,
        ),
        (
            "Senior Sustainability Advisor",
            "Lead environmental compliance engagements.",
            "Remote Greece",
            ["Environmental management"],
            [],
            True,
        ),
        (
            "Senior Auditor - Shipping",
            "Audit financial statements of shipping companies.",
            "Athens, Greece",
            ["Marine engineering"],
            [],
            False,
        ),
        (
            "Sustainability Associates",
            "Prepare sustainability reports.",
            "Athens, Greece",
            ["Environmental management"],
            [],
            False,
        ),
        (
            "Senior Consultant",
            "Deliver industrial automation and engineering projects.",
            "Athens, Greece",
            ["Mechanical engineering"],
            [],
            True,
        ),
        (
            "Associate Partner",
            "Lead client projects in marine engineering and shipbuilding.",
            "Athens, Greece",
            ["Marine engineering"],
            [],
            True,
        ),
        (
            "Senior Consultant",
            "Deliver unrelated HR projects.",
            "Athens, Greece",
            ["Mechanical engineering"],
            [],
            False,
        ),
        (
            "AI Engineering Lead",
            "Deliver production-grade enterprise AI systems.",
            "Athens, Greece",
            ["Mechanical engineering"],
            ["Artificial intelligence"],
            False,
        ),
        (
            "AI Engineering Lead",
            "Deliver production-grade enterprise AI systems.",
            "Athens, Greece",
            ["AI engineering"],
            [],
            True,
        ),
    ],
)
def test_consulting_roles_require_athens_seniority_and_professional_domain(
    title, description, location, work_skills, project_skills, expected
):
    posting = advertisement(location=location, description=description).model_copy(
        update={"title": title, "company": "Boston Consulting Group"}
    )
    profile = {
        "experience": [{"skills": work_skills}],
        "independent_projects": [{"skills": project_skills}],
    }
    assert rank(posting, "greece_based", {}, profile).criteria["profile_relevant"] is expected


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        ("Deputy DPA / CSO", "A shipping company is recruiting for its Athens office.", True),
        ("Deputy DPA and CSO", "Oversee fleet audits under the ISM Code.", True),
        ("Deputy Designated Person Ashore", "", True),
        ("Company Security Officer", "Monitor shipboard security under ISPS.", True),
        ("Deputy DPA / CSO", "Oversee personal data privacy.", False),
        ("Company Security Officer", "Oversee office building security.", False),
        ("CSO", "A shipping company is expanding.", False),
    ],
)
def test_maritime_safety_leadership_matches_with_role_evidence(
    title, description, expected, monkeypatch
):
    rules = {**title_config(), "priority": ["Designated Person Ashore"]}
    monkeypatch.setattr("app.ranking.title_config", lambda: rules)
    posting = advertisement().model_copy(update={"title": title, "description": description})
    result = rank(posting, "greece_based", {}, {})
    assert result.criteria["profile_relevant"] is expected
    if expected:
        assert result.seniority == "senior"


def test_overseas_site_assignment_is_held_even_if_the_office_is_in_greece():
    posting = advertisement(location="Piraeus, Greece", country="GR").model_copy(
        update={"title": "New Buildings Site Supervisor for China NB projects"}
    )
    assert geography(posting)[0] == "greece_needs_verification"


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Join us to oversee construction at shipyards in China.", "greece_needs_verification"),
        (
            "You will join the team for shipbuilding projects in South Korea.",
            "greece_needs_verification",
        ),
        ("Past experience at shipyards in China preferred.", "greece_based"),
        ("You will oversee projects in Greece and visit shipyards abroad.", "greece_based"),
    ],
)
def test_site_manager_worksite_evidence_is_separate_from_experience(description, expected):
    posting = advertisement(location="Athens", description=description).model_copy(
        update={"title": "Newbuilding Site Manager"}
    )
    assert geography(posting)[0] == expected


def test_plant_location_overrides_the_recruiter_city_without_excluding_greek_macedonia():
    posting = advertisement(location="Thessaloniki, GR", country="GR").model_copy(
        update={"title": "Production Manager – Kumanovo Plant, North Macedonia"}
    )
    assert geography(posting)[0] == "greece_needs_verification"
    local = posting.model_copy(update={"title": "Production Manager – Plant, Central Macedonia"})
    assert geography(local)[0] == "greece_based"


def test_cybersecurity_leadership_requires_specific_candidate_experience():
    posting = advertisement().model_copy(
        update={
            "title": "Chief Information Security Officer",
            "description": "Conduct audits and lead cybersecurity controls.",
        }
    )
    profile = {"experience": [{"skills": ["audits"]}]}
    assert not rank(posting, "greece_based", {}, profile).criteria["profile_relevant"]
    profile["experience"][0]["skills"].append("information security")
    assert rank(posting, "greece_based", {}, profile).criteria["profile_relevant"]
