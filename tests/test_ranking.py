import pytest

from app.ranking import (
    geography,
    normalize_salary,
    opportunity_tier,
    parse_amount,
    rank,
    title_config,
    title_key,
)
from collectors.base_collector import Posting


def advertisement(**updates):
    return Posting(
        company="Example employer",
        title="Engineering Director",
        url="https://example.com/jobs/1",
        **updates,
    )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Marine Superintendent", "senior"),
        ("Vetting Superintendent", "senior"),
        ("Drydock Superintendent Engineer", "senior"),
        ("Assistant Marine Superintendent", "unclassified"),
        ("Technical Superintendent Coordinator", "unclassified"),
        ("Junior Technical Superintendent", "unclassified"),
        ("Building Superintendent", "unclassified"),
    ],
)
def test_superintendent_scope(title, expected):
    role = advertisement().model_copy(update={"title": title})
    result = rank(role, "greece_based", {}, {})
    assert result.seniority == expected and result.tier != "priority"


def test_normalized_skill_variants_and_software_names():
    profile = {
        "experience": [
            {
                "skills": [
                    "site acceptance testing",
                    "site acceptance test",
                    "MS Project",
                    "project manager",
                    "logistics department",
                ]
            }
        ]
    }
    job = advertisement(
        description="Site acceptance tests in the logistics department. MS Project Manager."
    )
    result = rank(job, "greece_based", {}, profile)
    assert result.criteria["experience"] == ["MS Project", "site acceptance test"]
    assert result.criteria["priority_threshold"] == 80
    assert sum(result.criteria["weights"].values()) == 100
    assert result.upper == result.lower == result.score
    direct = job.model_copy(update={"description": "Work with the project manager on MS Project."})
    assert "project manager" in rank(direct, "greece_based", {}, profile).criteria["experience"]


def test_vessel_class_transfers_only_to_broader_experience():
    profile = {"experience": [{"skills": ["Handysize bulk carrier", "Panamax bulk carriers"]}]}
    job = advertisement(description="Maintenance of bulk carriers.", mandatory=["Licence required"])
    result = rank(job, "greece_based", {}, profile)
    assert result.criteria["related_experience"] == ["Bulk carrier experience"]
    assert result.criteria["experience"] == [] and result.criteria["scores"]["technical"] == 0
    assert result.gate == "mandatory_evidence_required"
    for text in ("Supramax bulk carriers", "Oil tankers", "Handysize bulk carrier"):
        role = job.model_copy(update={"description": text})
        assert not rank(role, "greece_based", {}, profile).criteria["related_experience"]
    projects = {"independent_projects": profile["experience"]}
    assert not rank(job, "greece_based", {}, projects).criteria["related_experience"]


def test_leadership_duties_use_only_employment_and_preserve_every_gate():
    history = [{"role": "Engineering Lead", "skills": ["Project delivery", "Purchasing"]}]
    job = advertisement(
        description="Lead the engineering team at a manufacturing plant. Compare supplier bids.",
        mandatory=["Professional licence required."],
    )
    baseline = rank(job, "greece_based", {}, {})
    assert not baseline.criteria["leadership_duties"]
    assert rank(job, "greece_based", {}, {"independent_projects": history}) == baseline
    result = rank(job, "greece_based", {}, {"experience": history * 2})
    assert result.criteria["leadership_duties"] == {
        "Engineering team supervision": "lead the engineering team",
        "Supplier and tender evaluation": "compare supplier bids",
    }
    assert result.criteria["experience"] == []
    assert result.criteria["scores"] == {**baseline.criteria["scores"], "experience": 55}
    assert result.gate == "mandatory_evidence_required" and result.gaps == job.mandatory
    assert rank(job, "greece_excluded", {}, {"experience": history}).gate == "geography_ineligible"
    assert result.criteria["profile_relevant"] == baseline.criteria["profile_relevant"]
    assert result.tier != "priority"


@pytest.mark.parametrize(
    "description",
    [
        "Coordinate the engineering team without direct reports.",
        "At the plant, manage the sales team.",
        "You will not manage the engineering team at the plant.",
        "Oversee projects in a software group within the budget.",
        "The plant needs your help with equipment and construction.",
        "",
    ],
)
def test_duty_matching_rejects_weak_and_conflicting_evidence(description):
    profile = {"experience": [{"role": "Engineering Lead"}, {"role": "Project Director"}]}
    scored = rank(advertisement(description=description), "greece_based", {}, profile)
    assert not scored.criteria["leadership_duties"]


def test_greek_project_and_equivalent_skill_evidence_do_not_count_twice():
    profile = {"experience": [{"role": "Project Director", "skills": ["Spare parts"]}]}
    job = advertisement(
        description="Διοίκηση τεχνικών έργων και παρακολούθηση προϋπολογισμού. Έλεγχος ανταλλακτικών."
    )
    result = rank(job, "greece_based", {}, profile)
    assert result.criteria["leadership_duties"] == {"Project delivery": "διοικηση τεχνικων εργων"}
    assert result.criteria["equivalent_skills"] == {"Spare parts": "ανταλλακτικων"}
    assert result.criteria["scores"]["technical"] == 14
    bilingual = job.model_copy(update={"description": job.description + " Spare parts."})
    repeated = rank(bilingual, "greece_based", {}, profile)
    assert repeated.criteria["equivalent_skills"] == {}
    assert result.score == repeated.score
    direct = {"experience": [{"skills": ["Project Director"]}]}
    full = job.model_copy(update={"title": "Project Director"})
    assert rank(full, "greece_based", {}, direct).criteria["related_experience"] == []


def test_shared_engineering_discipline_is_not_proof_of_a_qualification():
    profile = {"experience": [{"skills": ["Mechanical engineering"]}]}
    job = advertisement(
        description="Degree in Mechanical, Civil or Electrical Engineering.",
        mandatory=["Chartered status is required."],
    )
    result = rank(job, "greece_based", {}, profile)
    assert result.criteria["experience"] == ["Mechanical engineering"]
    assert result.gate == "mandatory_evidence_required"
    different = job.model_copy(update={"description": "Mechanical work. Degree in Civil Engineering."})
    assert not rank(different, "greece_based", {}, profile).criteria["experience"]


def test_maritime_duties_require_shipping_evidence_in_the_same_job():
    job = advertisement(description="Lead vessel operations in a shipping company.").model_copy(
        update={"title": "Head of Operations"}
    )
    prior = {"role": "Fleet superintendent", "skills": ["Ship management"]}
    valid = rank(job, "greece_based", {}, {"experience": [prior]})
    assert valid.criteria["related_experience"] == ["Vessel operations oversight"]
    assert valid.criteria["scores"]["technical"] == 0
    split = {"experience": [{"role": prior["role"]}, {"skills": prior["skills"]}]}
    assert not rank(job, "greece_based", {}, split).criteria["related_experience"]
    trucks = job.model_copy(update={"description": "Lead fleet operations at a truck depot."})
    result = rank(trucks, "greece_based", {}, {"experience": [prior]})
    assert not result.criteria["profile_relevant"] and not result.criteria["leadership_duties"]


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
    assert rank(advertisement(), "greece_based", parsed, {}) == rank(
        advertisement(), "greece_based", {}, {}
    )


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
    assert result.upper == result.lower == result.score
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
    assert confirmed.score == result.score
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


def test_fleet_title_order_and_senior_specialists():
    def role(title):
        return rank(advertisement().model_copy(update={"title": title}), "greece_based", {}, {})

    for level in ("Director", "Manager"):
        assert role(f"Technical Fleet {level}") == role(f"Fleet Technical {level}")
    assert role("Senior Satellite Systems Engineer").seniority == "senior"
    assert role("Senior Accountant").criteria["profile_relevant"] is False
    assert role("Ναυπηγός").criteria["profile_relevant"]
    assert role("Διευθύντρια Τεχνικών Έργων").seniority == "executive"
    assert role("Μηχανικός Περιβάλλοντος").criteria["profile_relevant"]
    assert not role("Intern Naval Architect").criteria["profile_relevant"]


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        ("Maintenance Senior Engineer", "", True),
        ("Senior HVAC Design Engineer", "", True),
        ("Principal Automation Specialist", "", True),
        ("Deputy MHSQE Manager", "", True),
        ("Health and Safety Manager", "", True),
        ("Technical Consultant", "Support renewable energy projects.", True),
        ("Τεχνικός Σύμβουλος", "Μελέτες για ενεργειακή απόδοση.", True),
        ("Υπεύθυνος Συντήρησης", "", True),
        ("Προϊσταμένη Τεχνικού Τμήματος", "", True),
        ("Department Manager", "Manage vessel maintenance.", True),
        ("Head of Production", "Manage a manufacturing plant.", True),
        ("Electrical Maintenance Engineer - Offshore Operations", "", True),
        ("Automation Specialist - PLC Programmer", "", True),
        ("Department Manager", "Work in a clothing store.", False),
        ("Technical Consultant", "Provide billing software support.", False),
        ("Junior Maintenance Manager", "Industrial maintenance.", False),
        ("Senior Sales Engineer", "Manage power generation accounts.", False),
        ("Senior Payroll Specialist", "Lead manufacturing operations.", False),
        ("Senior IT Support Specialist", "Mechanical engineering company.", False),
        ("Maintenance Engineer", "General repairs.", False),
    ],
)
def test_transferable_roles_are_domain_specific(title, description, expected):
    posting = advertisement(description=description).model_copy(update={"title": title})
    result = rank(posting, "greece_based", {}, {})
    assert result.criteria["profile_relevant"] is expected
    assert "compensation" not in result.criteria["scores"]
    assert result.upper == result.lower == result.score


@pytest.mark.parametrize(
    ("title", "description", "related"),
    [
        ("Equipment Division Manager", "Commissioning for marine equipment.", True),
        ("Equipment Division Manager", "Commissioning for office equipment.", False),
        ("Operations Manager", "Manage dry bulk carriers operations.", True),
        ("Operations Manager", "Run a logistics desk for tanker truck drivers.", False),
        ("Repairs Coordinator / Engineer", "Supervise dry-docking of vessels.", True),
        ("Technical Coordinator", "Set up internal training workshops.", False),
        ("Shift Operations Supervisor", "Εποπτεία του ενεργειακού κέντρου.", True),
        ("Operations Supervisor", "Oversee loading of liquid fuels.", True),
        ("Project Manager", "Συντονισμός βιομηχανικών έργων.", True),
        ("Project Manager", "Organise a trade fair for clients.", False),
        ("Project Manager | PV Projects", "", True),
        ("Operational Technology Lead", "Monitor SCADA networks.", True),
        ("Senior Trainer", "Continuous improvement at a plant using Lean 6σ.", True),
        ("Senior Trainer", "Salary negotiation and customer service.", False),
        ("Process Engineer", "Lead process improvements in manufacturing.", True),
        ("Process Engineer", "Our manufacturing company is growing.", False),
        ("Quality Engineer", "ISO 9001 and root cause analysis.", True),
        ("Quality Engineer", "Conduct routine product inspections.", False),
        ("Industrialisation Manager", "Manage industrial suppliers for aerospace.", True),
        ("Integrated Logistics Support Engineer", "Reliability and maintainability.", True),
        ("Application Support Engineer", "Advise on computational fluid dynamics.", True),
        ("Application Support Engineer", "Support enterprise accounts.", False),
        ("Junior Quality Engineer", "ISO 9001 and root cause analysis.", False),
        ("Assistant Equipment Division Manager", "Marine equipment commissioning.", False),
    ],
)
def test_related_roles_require_specific_scope(title, description, related):
    profile = {"experience": [{"skills": ["systems design"]}]}
    job = advertisement(description=description + " Systems design.").model_copy(update={"title": title})
    result = rank(job, "greece_based", {}, profile)
    assert result.criteria["related_role"] is related
    assert result.criteria["profile_relevant"] is related
    assert bool(result.criteria["profile_relevance"]) is related


def test_related_role_requires_work_history_and_preserves_score_and_gates():
    job = advertisement(
        description="ISO 9001, root cause analysis and equipment inspection.",
        mandatory=["Security clearance required."],
    ).model_copy(update={"title": "Quality Engineer"})
    skills = [{"skills": ["equipment inspection"]}]
    personal = rank(job, "greece_based", {}, {"independent_projects": skills})
    assert not personal.criteria["profile_relevant"]
    profile = {"experience": skills}
    related = rank(job, "greece_based", {}, profile)
    different = job.model_copy(update={"description": "Routine equipment inspection."})
    assert related.score == rank(different, "greece_based", {}, profile).score
    assert related.gate == "mandatory_evidence_required" and related.criteria["related_role"]
    clear = job.model_copy(update={"mandatory": []})
    assert rank(clear, "relocation_required", {}, profile).gate == "relocation_review"
    assert rank(job, "greece_excluded", {}, profile).gate == "geography_ineligible"
    consulting = job.model_copy(update={"company": "Deloitte", "location": "Athens"})
    assert not rank(consulting, "greece_based", {}, profile).criteria["profile_relevant"]
    assert not rank(advertisement(), "greece_based", {}, profile).criteria["related_role"]


def test_pay_and_target_cannot_change_role_ranking():
    job = advertisement(description="Lead testing and design.")
    profile = {"experience": [{"skills": ["testing", "design"]}]}
    expected = rank(job, "greece_based", {}, profile)
    assert expected.criteria["weights"] == {
        "experience": 31.25,
        "seniority": 25,
        "technical": 18.75,
        "geography": 12.5,
        "strategic": 12.5,
    }
    assert "below_target" not in expected.criteria
    assert expected.score == expected.lower == expected.upper
    for pay in (
        {"type": "published_base", "annual_min_eur": 100, "annual_max_eur": 200},
        {"type": "published_base", "annual_min_eur": 1000000},
        {"type": "published_base", "annual_max_eur": 25000},
        {"type": "published_total", "annual_max_eur": 1000},
        {"type": "published_base", "confidence": "conflicting", "annual_min_eur": 0},
    ):
        assert (
            rank(
                job.model_copy(update={"salary": pay}),
                "greece_based",
                pay,
                {**profile, "target_base_eur": 90000},
            )
            == expected
        )
    legacy = {
        "weights": {
            "experience": 25,
            "seniority": 20,
            "technical": 15,
            "compensation": 20,
            "geography": 10,
            "strategic": 10,
        },
        "thresholds": {"priority": 80, "strong": 65, "exploratory": 50},
    }
    assert rank(job, "greece_based", {}, profile, legacy) == expected


def test_opportunity_thresholds_and_priority_gate():
    criteria = rank(advertisement(), "greece_based", {}, {}).criteria
    thresholds = {name: criteria[f"{name}_threshold"] for name in ("priority", "strong", "exploratory")}
    assert [opportunity_tier(score, thresholds, True) for score in (80, 79.9, 65, 64.9, 50, 49.9)] == [
        "priority",
        "strong",
        "strong",
        "exploratory",
        "exploratory",
        "lower",
    ]
    assert opportunity_tier(85, thresholds, False) == "review"


def test_equivalent_skill_phrases_count_once_across_languages():
    profile = {"experience": [{"skills": ["Fleet Technical Manager", "Project Management"]}]}
    posting = advertisement(description="Διαχείριση έργων. Project management.")
    scores = [
        rank(posting.model_copy(update={"title": title}), "greece_based", {}, profile)
        for title in ("Technical Fleet Manager", "Fleet Technical Manager")
    ]
    assert scores[0] == scores[1]
    assert len(scores[0].criteria["experience"]) == 2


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
        ("Operations Manager – Wet & Dry Fleet", "Oversee fleet operations for bulk carriers.", True),
        ("General Manager – Wet & Dry Fleet", "Manage vessel activities for a shipping company.", True),
        ("Head Operator – Dry Fleet", "Lead fleet operations for a tanker shipping company.", True),
        ("Head Operator – Wet & Dry", "Oversee vessel operations in a shipping company.", True),
        ("Operations Manager – Wet & Dry Fleet", "Manage fleet operations for road trucks.", False),
        ("Head Operator – Dry Fleet", "A shipping company is recruiting.", False),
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
    ("title", "description", "level"),
    [
        (
            "Επικεφαλής Κατασκευής και Βαριάς Συντήρησης",
            "Συντονίζει τα συνεργεία και επιβλέπει τα έργα του αυτοκινητοδρόμου.",
            "executive",
        ),
        (
            "ΕΠΙΚΕΦΑΛΗΣ ΤΕΧΝΙΚΟΥ ΓΡΑΦΕΙΟΥ ΕΡΓΟΥ",
            "Συντονισμός εργοταξίου και επίβλεψη εργασιών.",
            "executive",
        ),
        (
            "Επικεφαλής Πολιτικός Μηχανικός Διαχείρισης Υποδομών",
            "Εποπτεύει εργασίες στον αυτοκινητόδρομο.",
            "senior",
        ),
        ("Επικεφαλής Μηχανικός Commissioning", "Δοκιμές ηλεκτρολογικού εξοπλισμού.", "senior"),
        (
            "Head of Construction (RES & New Technologies)",
            "Oversee renewable energy construction projects.",
            "executive",
        ),
        ("Construction Manager", "Supervise project delivery for aviation fuel terminals.", "senior"),
        (
            "Head of Utilities",
            "Lead technical interventions and preventive maintenance of utility systems.",
            "executive",
        ),
        (
            "Operations Manager",
            "Εποπτεία προσωπικού και έλεγχος παραγωγικής διαδικασίας του εργοστασίου.",
            "senior",
        ),
    ],
)
def test_infrastructure_leadership_needs_duties_and_respects_gates(title, description, level):
    role = advertisement(description=description).model_copy(update={"title": title})
    result = rank(role, "greece_based", {}, {})
    assert result.criteria["profile_relevant"]
    assert result.seniority == level
    assert result.criteria["scores"]["seniority"] == (80 if level == "executive" else 65)
    assert rank(role, "relocation_required", {}, {}).gate == "relocation_review"
    gated = role.model_copy(update={"mandatory": ["Professional licence required"]})
    assert rank(gated, "greece_based", {}, {}).gate == "mandatory_evidence_required"
    # A company name may indicate the sector, but cannot establish the duties.
    missing = role.model_copy(update={"company": description, "description": ""})
    assert not rank(missing, "greece_based", {}, {}).criteria["profile_relevant"]


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Επικεφαλής Επιχειρηματικού Κέντρου", "Συντονίζει και επιβλέπει έργα υποδομών."),
        ("Επικεφαλής Κατασκευής και Βαριάς Συντήρησης", "Συντονίζει επισκέψεις εργοταξίου."),
        ("Επικεφαλής Πολιτικός Μηχανικός", "Εποπτεία τραπεζικών συναλλαγών."),
        ("Head of Construction", "Oversee construction delivery for residential homes."),
        ("Head of Utilities", "Utility systems sales and billing."),
        ("Operations Manager", "Οργάνωση λειτουργίας καταστήματος και εποπτεία προσωπικού."),
    ],
)
def test_infrastructure_leadership_rejects_unrelated_or_incomplete_context(title, description):
    job = advertisement(description=description).model_copy(update={"title": title})
    result = rank(job, "greece_based", {}, {})
    assert not result.criteria["profile_relevant"]
    if title.startswith("Επικεφαλής"):
        assert result.seniority == "unclassified"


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
