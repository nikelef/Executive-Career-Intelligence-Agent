"""Bilingual duty families for advisory discovery. These never enter the ranking formula."""

import re
from dataclasses import dataclass

from agents.local_fit import REQUIREMENT, job_lines
from app.models import Vacancy
from app.ranking import consulting_employer, title_config
from app.registry import normalize


@dataclass(frozen=True)
class Field:
    name: str
    duties: str
    skills: str
    roles: str


FIELDS = (
    Field(
        "Simulation and modelling",
        r"digital twins?|finite elements?|fea|cfd|fluid dynamics|simulation|computational mechanics|numerical model\w*|προσομοιωσ\w*|ρευστομηχανικη\w*",
        r"simulation|computational mechanics|applied mechanics|cfd|fluid dynamics|finite element\w*|fea|προσομοιωσ\w*",
        "Simulation engineer, digital twin specialist",
    ),
    Field(
        "Industrial AI and vision",
        r"computer vision|image segmentation|machine vision|object detection|visual inspection|νευρωνικ\w* δικτυ\w*|μηχανικησ? ορασησ?",
        r"computer vision|machine vision|image processing|object detection|neural networks?|μηχανικησ? ορασησ?",
        "Machine vision engineer, applied scientist",
    ),
    Field(
        "Language technology",
        r"llms?|language models?|natural language processing|nlp|agentic ai|ai agents|γλωσσικ\w* μοντελ\w*",
        r"language models?|llms?|natural language processing|nlp|ai agents|γλωσσικ\w* μοντελ\w*",
        "Applied AI engineer, language technology researcher",
    ),
    Field(
        "Fleet engineering",
        r"dry ?dock\w*|class surveys?|vessel\w*|fleet maintenance|shipyard\w*|ship repair\w*|newbuild\w*|marine engineering|πλοι\w*|ναυπηγ\w*|δεξαμενισ\w*",
        r"marine engineering|shipbuilding|naval architect\w*|superintendent\w*|dry ?dock\w*|fleet management|bulk carriers?|ναυπηγ\w*",
        "Fleet technical manager, ship repair superintendent",
    ),
    Field(
        "Environmental performance",
        r"decarboni[zs]ation|emissions monitoring|ghg|carbon footprint|environmental (?:impact|compliance|permits?|management)|waste management|περιβαλλοντικ\w* (?:αδει\w*|επιπτωσ\w*|διαχειρισ\w*)|εκπομπων",
        r"environmental|emissions|decarboni[zs]ation|sustainability|περιβαλλον\w*",
        "Environmental lead, decarbonisation specialist",
    ),
    Field(
        "Energy systems",
        r"energy (?:efficiency|management|savings|performance|storage)|power plants?|renewable energy|wind farms?|ενεργειακ\w* (?:αποδοσ\w*|συστηματ\w*|εργ\w*)|φωτοβολταικ\w*",
        r"energy efficiency|energy management|energy systems|power plant\w*|renewable energy|mechanical engineering|ενεργειακ\w*",
        "Energy performance engineer, renewables project manager",
    ),
    Field(
        "Reliability and commissioning",
        r"commissioning|predictive maintenance|preventive maintenance|preventative maintenance|equipment reliability|asset integrity|root cause analysis|factory acceptance tests?|maintenance (?:plans?|program\w*|strateg\w*)|προληπτικ\w* συντηρησ\w*|θεσ\w* σε λειτουργια|συντηρησ\w* (?:του )?εξοπλισμου",
        r"maintenance|commissioning|reliability|mechanical engineering|acceptance tests?|technical operations|συντηρησ\w*",
        "Commissioning manager, reliability lead",
    ),
    Field(
        "Engineering delivery",
        r"engineering (?:projects?|design|teams?)|project execution|technical specifications|mechanical (?:systems?|design)|industrial (?:equipment|projects?)|τεχνικ\w* (?:προδιαγραφ\w*|εργ\w*)|μηχανολογικ\w* (?:εξοπλισμ\w*|μελετ\w*)",
        r"mechanical engineering|engineering design|engineering project\w*|project management|technical manager|technical director|μηχανολογ\w*",
        "Engineering delivery manager, technical project lead",
    ),
    Field(
        "Automation and robotics",
        r"robotics|robotic systems?|industrial automation|control systems?|ρομποτικ\w*|βιομηχανικ\w* αυτοματισμ\w*",
        r"robotics|control systems?|industrial automation|automation|ρομποτικ\w*",
        "Automation engineer, robotics lead",
    ),
)
BY_NAME = {f.name: f for f in FIELDS}
DUTY = (
    r"manage|oversee\w*|supervis\w+|responsib\w+ for|you will|conduct\w*|monitor\w*|design(?:s|ing)?|"
    r"develop(?:s|ing)?|implement\w*|lead|coordinate\w*|support(?:s|ing)?|perform\w*|"
    r"build\w*|deploy\w*|train(?:ing)?|optimi[sz]\w+|control(?:s|ling)?|follow up|maintain\w*|"
    r"αναλαμβαν\w*|διαχειριση|παρακολουθηση|συντονισμ\w*|σχεδιασμ\w*|υπευθυν\w*|επιβλεψ\w*|"
    r"υλοποιηση|εκπονηση|αρμοδιοτητ\w*|προετοιμασια|εκτελεση|αναπτυξη|εφαρμογη"
)


def contains(pattern: str, text: str) -> bool:
    return bool(re.search(rf"\b(?:{pattern})\b", text))


def field_skills(labels: dict) -> dict[str, tuple[str, str]]:
    result = {}
    for field in FIELDS:
        for group in ("work", "project"):
            skill = next(
                (s for s in labels.get(group, ()) if contains(field.skills, normalize(s))), None
            )
            if skill:
                result[field.name] = (group, skill)
                break
    return result


def eligible_title(job: Vacancy) -> bool:
    focus = title_config()["profile_focus"]
    title = job.normalized_title
    science = focus["scientific"]
    return not (
        consulting_employer(job.company_name)
        or any(contains(pattern, title) for pattern in focus["excluded"])
        or any(re.search(rule["title"], title) for rule in focus["requires_domain_evidence"])
        or re.search(science["excluded_title"], title)
        or re.search(science["excluded_field"], normalize(job.title + " " + job.description[:24000]))
        or contains(
            r"entry level|graduate trainee|phd student|υπαλληλοσ γραφειου|πρακτικη ασκηση|τεχνιτησ|συντηρητησ|μηχανοσυντηρητησ|ηλεκτρολογοσ μηχανηματων|τεχνικοσ επιμετρησεων|(?:it|ιτ) (?:specialist|engineer|support|applications|αpplications)|cybersecurity|business developer",
            title,
        )
    )


def duty_options(job: Vacancy, supported: dict) -> list[dict]:
    """Pair only actual posting text with corroborated skills. Never send the CV to discovery."""
    title = normalize(job.title)
    lines = job_lines(job)
    found = []
    for line in lines.values():
        text = normalize(line)
        if not contains(DUTY, text) or re.match(
            r"^(?:bachelor|master|degree|qualifications|minimum|experience|απαραιτητα προσοντα|πτυχιο|προυπηρεσια)\b",
            text,
        ):
            continue
        if contains(
            r"about us|our company|we are a|our client is|our mission|our values|our vision|equal opportunity|η εταιρεια μασ|δραστηριοποιειται|is a subsidiary|a subsidiary of|introduction about",
            text,
        ):
            continue
        for field in FIELDS:
            if field.name not in supported or not contains(field.duties, text):
                continue
            group, skill = supported[field.name]
            weight = 2 * contains(field.duties, title) + int(not REQUIREMENT.search(text))
            found.append((weight, dict(field=field.name, line=line, group=group, skill=skill)))
    return [entry for _, entry in sorted(found, key=lambda x: -x[0])[:3]]
