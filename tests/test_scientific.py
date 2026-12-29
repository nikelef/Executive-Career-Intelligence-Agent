import pytest

from app.db import utcnow
from app.models import Match
from app.ranking import GREECE_BASED, rank
from app.vacancies import ingest, rescore
from collectors.base_collector import Posting


def opening(title, duties="", company="Example Systems"):
    return Posting(
        title=title,
        description=duties,
        company=company,
        location="Athens",
        url="https://example.org/careers/science",
        published_at=utcnow(),
    )


def skills(*items, section="experience"):
    return {section: [{"skills": list(items)}]}


@pytest.mark.parametrize(
    ("title", "duties", "skill"),
    [
        ("Research Scientist", "Design robotic systems.", "Robotics"),
        ("Applied Scientist", "Model fluid dynamics.", "CFD"),
        ("Computational Scientist", "", "Finite element analysis"),
        ("Engineering Scientist", "", "Mechanical design"),
        ("Simulation Scientist", "", "Simulation"),
        ("Environmental Scientist", "", "Environmental monitoring"),
        ("R&D Scientist", "Develop energy storage systems.", "Energy systems"),
        ("Research Engineer", "Develop finite element models.", "FEA"),
        ("R&D Engineer", "Automate marine systems.", "Marine engineering"),
        ("AI Scientist", "Train LLMs.", "Language modelling"),
        ("Machine Learning Scientist", "", "Neural networks"),
        ("Data Scientist", "Forecast demand with time series analysis.", "Predictive modeling"),
        ("Επιστήμονας Περιβάλλοντος", "", "Environmental monitoring"),
        ("Ερευνήτρια", "Ανάπτυξη συστημάτων ρομποτικής", "Robotics"),
        ("Μηχανικός Έρευνας", "Μελέτη ρευστομηχανικής", "CFD"),
        ("Επιστήμονας Δεδομένων", "Μηχανική μάθηση", "Machine learning"),
    ],
)
def test_science_requires_matching_field_or_method(title, duties, skill):
    job = opening(title, duties)
    result = rank(job, GREECE_BASED, {}, skills(skill))
    assert result.criteria["profile_relevant"] and result.criteria["scientific_role"]
    assert not result.criteria["related_role"]
    assert "work history" in result.criteria["profile_relevance"]
    assert not rank(job, GREECE_BASED, {}, skills("Illustration")).criteria["profile_relevant"]


@pytest.mark.parametrize(
    ("title", "duties"),
    [
        ("Scientist", "Analyse results with Python"),
        ("Research Scientist", "Our company values environmental responsibility."),
        ("Data Scientist", "Build Python dashboards for a marine engineering group."),
        ("Applied Scientist", "Conduct clinical trials with machine learning."),
        ("Analytical R&D Scientist", "Test pharmaceutical products using computer vision."),
        ("Formulation Scientist", "Use simulation to analyse excipients."),
        ("Financial Risk Data Scientist", "Build machine learning models."),
        ("Junior AI Scientist", "Train vision models with computer vision."),
        ("Research Engineer Intern", "Use CFD."),
        ("Market Researcher", "Test machine learning insights."),
        ("Sales Assistant", "Support the environmental scientist with CFD."),
        ("Data Analyst", "Join a team of data scientists using machine learning."),
    ],
)
def test_scientific_false_positives(title, duties):
    profile = skills(
        "Python",
        "Marine engineering",
        "Environmental science",
        "CFD",
        "Computer vision",
        "Machine learning",
        "Research engineer",
    )
    result = rank(opening(title, duties), GREECE_BASED, {}, profile)
    assert not result.criteria["profile_relevant"]
    assert not result.criteria["scientific_role"]


def test_project_evidence_cannot_bypass_consulting_or_qualification_rules():
    job = opening("Senior AI Scientist", "Develop computer vision models.")
    job.mandatory = ["Security clearance is required"]
    projects = skills("Object detection", section="independent_projects")
    result = rank(job, GREECE_BASED, {}, projects)
    assert "independent projects" in result.criteria["profile_relevance"]
    assert result.criteria["experience"] == []
    assert result.gate == "mandatory_evidence_required" and result.tier != "priority"
    assert result.score == rank(job, GREECE_BASED, {}, {}).score
    assert rank(job, "greece_excluded", {}, projects).gate == "geography_ineligible"
    job.company = "EY"
    assert not rank(job, GREECE_BASED, {}, projects).criteria["profile_relevant"]
    professional = skills("Machine learning", "Computer vision")
    assert rank(job, GREECE_BASED, {}, professional).criteria["scientific_role"]
    job.location = "Thessaloniki"
    assert not rank(job, GREECE_BASED, {}, professional).criteria["profile_relevant"]


def test_method_match_without_an_exact_work_phrase_needs_review(session, source):
    from app.assessments import assess

    job = opening("Applied Scientist", "Design object detection pipelines. " * 6)
    profile = skills("Computer vision", section="independent_projects")
    vacancy, _ = ingest(session, job, source, profile)
    session.flush()
    match = session.get(Match, vacancy.id)
    assert match.criteria["scientific_role"] and not match.criteria["experience"]
    assert assess(vacancy, match).action == "Investigate"


def test_science_rescore_filter_and_report(session, source):
    from app.main import overview, vacancies
    from app.reporting import generate

    profile = skills("Machine learning") | skills("NLP", section="independent_projects")
    job = opening("Data Scientist", "Train machine learning models for NLP.")
    science, _ = ingest(session, job, source, {})
    session.flush()
    assert not vacancies(session)
    assert rescore(session, profile) == 1
    core, _ = ingest(
        session,
        opening("Technical Director").model_copy(update={"url": "https://example.org/core"}),
        source,
        profile,
    )
    session.flush()
    legacy = session.get(Match, core.id)
    legacy.criteria = {k: v for k, v in legacy.criteria.items() if k != "scientific_role"}
    session.flush()
    assert len(vacancies(session)) == 2
    assert [row["id"] for row in vacancies(session, role_scope="core")] == [core.id]
    assert not vacancies(session, role_scope="related")
    rows = vacancies(session, role_scope="scientific")
    assert [row["id"] for row in rows] == [science.id]
    assert rows[0]["role_scope"] == "scientific"
    assert "work history" in rows[0]["profile_match_reason"]
    assert "independent projects" in rows[0]["profile_match_reason"]
    assert not vacancies(session, role_scope="scientific", offset=1)
    data = overview(session)
    assert data["weekly_scientific"] == data["recent_scientific"] == 1
    assert "Scientific & research" in generate(session, "Europe/Athens", save=False).markdown
    assert rescore(session, {}) == 2
    session.flush()
    assert not vacancies(session, role_scope="scientific", include_excluded=True)
