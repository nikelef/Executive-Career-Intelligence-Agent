import pytest

from app.ranking import geography, normalize_salary, parse_amount, rank, title_key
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
        ({"location": "Athens, Greece"}, "greece_confirmed"),
        ({"location": "Πειραιάς"}, "greece_confirmed"),
        ({"country": "GR"}, "greece_confirmed"),
        ({"location": "Athens", "arrangement": "hybrid"}, "greece_confirmed"),
        ({"location": "Remote, EMEA"}, "europe_remote_ambiguous"),
        ({"location": "Remote EU"}, "eu_eea_confirmed"),
        ({"arrangement": "remote", "description": "Work remotely from Greece."}, "greece_confirmed"),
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
    assert rank(advertisement(), "greece_confirmed", parsed, {}).criteria["compensation"] == "unknown"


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
    result = rank(posting, "greece_confirmed", {}, profile)
    assert result.upper - result.lower == 20
    assert result.criteria["experience"] == ["CFD", "shipbuilding"]
    assert result.criteria["independent_projects"] == ["Python"]
    assert result.gate == "mandatory_evidence_required"
    salary = {"type": "published_base", "annual_min_eur": 160000}
    confirmed = rank(
        posting,
        "greece_confirmed",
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
    assert rank(job, "greece_confirmed", {}, {}).gate == "excluded_title"
