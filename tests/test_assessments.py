from datetime import timedelta

import pytest

from app.assessments import assess
from app.db import utcnow
from app.models import Match, Vacancy
from app.ranking import GREECE_BASED


@pytest.fixture
def case():
    now = utcnow()
    job = Vacancy(
        title="Engineering Director",
        normalized_title="engineering director",
        description="Manage design, maintenance and supplier relationships. " * 5,
        status="active",
        eligibility=GREECE_BASED,
        seniority="executive",
        published_at=now - timedelta(days=1),
        verification_status="verified_active",
        last_verified=now,
        match_score=74,
        salary={"type": "unknown"},
    )
    match = Match(
        tier="strong",
        gate="eligible",
        lower=64,
        upper=84,
        criteria={"profile_relevant": True, "experience": ["engineering"], "exploratory_threshold": 50},
    )
    return job, match


def test_unknown_pay_neutral_and_missing_evidence_conservative(case):
    job, match = case
    result = assess(job, match)
    assert result.action == "Apply"
    assert "engineering" in result.experience and "leadership" in result.progression
    job.qualification_gaps = ["Licence required"]
    assert assess(job, match).action == "Investigate"
    job.qualification_gaps = []
    job.application_status = "applied"
    assert assess(job, match).action == "Skip"
    job.application_status = None
    match.criteria = {"profile_relevant": True, "exploratory_threshold": 50}
    match.upper = 49
    job.match_score = 49
    match.tier = "lower"
    assert assess(job, match).action == "Skip"
    job.description = "Read more…"
    assert assess(job, match).action == "Investigate"


@pytest.mark.parametrize("status", ["absent", "unreadable", "mismatch"])
def test_unavailable_cv_cannot_establish_a_match_or_mismatch(case, status):
    job, match = case
    missing = {"status": status, "work": []}
    assert assess(job, match, cv=missing).action == "Investigate"
    job.match_score = 49
    match.tier = "lower"
    match.criteria["experience"] = []
    review = assess(job, match, cv=missing)
    assert review.action == "Investigate" and "readable CV" in review.reason
    assert assess(job, match, cv={"status": "read", "work": []}).action == "Skip"
    job.status = "withdrawn"
    assert assess(job, match, cv=missing).action == "Skip"


@pytest.mark.parametrize(
    ("field", "value", "action"),
    [
        ("published_at", None, "Investigate"),
        ("verification_status", "recruiter_listed", "Investigate"),
        ("last_verified", utcnow() - timedelta(days=8), "Investigate"),
        ("closing_at", utcnow() - timedelta(minutes=1), "Skip"),
        ("status", "withdrawn", "Skip"),
        ("eligibility", "relocation_required", "Skip"),
    ],
)
def test_decisions_follow_current_evidence(case, field, value, action):
    job, match = case
    setattr(job, field, value)
    assert assess(job, match).action == action


def test_stated_experience_is_for_manual_review(case):
    job, match = case
    job.description += (
        "At least 7 years of professional experience in design, out of which min. 4 years in testing. "
        "Seagoing experience as engineer. Minimum 2 years in sales preferred. "
        "Προϋπηρεσία τουλάχιστον 3 ετών σε αντίστοιχη θέση."
    )
    result = assess(job, match)
    assert result.action == "Investigate"
    assert result.checks == [
        "At least 7 years of professional experience in design",
        "min. 4 years in testing",
        "Seagoing experience as engineer",
        "Προϋπηρεσία τουλάχιστον 3 ετών σε αντίστοιχη θέση",
    ]


def test_credentials_and_language_checks_are_separate_from_salary(case):
    job, match = case
    job.description += (
        "Bachelor's degree in engineering. Fluency in Greek and English. "
        "Πτυχίο μηχανολόγου μηχανικού. Άριστη γνώση αγγλικών. "
        "Master's degree preferred. Salary negotiable."
    )
    result = assess(job, match, cv={"work": ["engineering"]})
    assert result.action == "Investigate"
    assert result.checks == [
        "Bachelor's degree in engineering",
        "Fluency in Greek and English",
        "Πτυχίο μηχανολόγου μηχανικού",
        "Άριστη γνώση αγγλικών",
    ]


def test_pay_requests_are_not_qualification_checks(case):
    job, match = case
    job.mandatory_qualifications = [
        "State your salary expectations.",
        "Αναφέρετε τις επιθυμητές αποδοχές.",
        "Professional licence required. Confirm current pay.",
        "Motion compensation system design experience.",
    ]
    assert assess(job, match).checks == [
        "Professional licence required.",
        "Motion compensation system design experience.",
    ]


def test_adjacent_degree_bullets_preserve_required_and_preferred_distinction(case):
    job, match = case
    job.description += (
        "Bachelor’s degree in engineering Master’ degree in engineering will be considered an asset "
        "At least 4 years in manufacturing. Nice to have Postgraduate degree in operations."
    )
    assert assess(job, match).checks == [
        "Bachelor’s degree in engineering",
        "At least 4 years in manufacturing",
    ]


def test_company_history_and_nested_minimums(case):
    job, match = case
    job.description = (
        "Example has more than 35 years of experience in manufacturing. "
        "We have 18 years of experience in exports. "
        "At least 10 years of design experience, including a minimum of 4 years in planning."
    )
    assert assess(job, match).checks == [
        "At least 10 years of design experience",
        "minimum of 4 years in planning",
    ]


def test_legacy_pay_flags_cannot_change_recommendations(case):
    job, match = case
    before = assess(job, match)
    job.salary = {"type": "published_base", "annual_min_eur": 40000, "annual_max_eur": 60000}
    match.criteria["below_target"] = True
    result = assess(job, match)
    assert result == before and result.action == "Apply"
    assert assess(job, match, cv={"work": [], "projects": ["design"]}).action == "Investigate"
    job.application_status = "applied"
    assert assess(job, match).action == "Skip"
