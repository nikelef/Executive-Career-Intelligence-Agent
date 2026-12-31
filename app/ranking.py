import math
import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Any, Literal

from app.config import CONFIG, load_yaml
from app.registry import normalize
from collectors.base_collector import Posting
from collectors.parsing import clean

GREECE_BASED = "greece_based"
GREEK_COUNTRIES = {"gr", "grc", "el", "greece", "hellas", "hellenic republic", "ελλαδα"}
GREECE = (
    r"\b(?:greece|hellas|athens|piraeus|attica|attiki|kifissia|thessaloniki|patras|heraklion|"
    r"chalandri|halandri|χαλανδρι|volos|larissa|ioannina|chania|kalamata|rhodes|crete|ελλαδα|αθηνα|αθηνεσ|πειραιασ|αττικη|"
    r"θεσσαλονικη|πατρα|ηρακλειο|βολοσ|λαρισα|ιωαννινα|χανια|καλαματα|ροδοσ|κρητη)\b"
)
US_ATHENS = re.compile(
    r"\bathens[\s,]+(?:us|usa|ga|georgia|oh|ohio|al|alabama|tx|texas|tn|tennessee)\b", re.I
)
GREECE_BASE_CLAUSE = re.compile(
    rf"\b(?:role is based in|position is based in|role based in|position based in|must be based in|"
    rf"work remotely from|remote from|remote within|remote in|location)\s+{GREECE}(?:\s+greece)?(?:\s+only)?$"
)
EU = r"\b(?:eu|eea|european union|european economic area)\b"
ABROAD = (
    r"\b(?:united states|usa|us only|united kingdom|london|canada|germany|berlin|france|paris|"
    r"switzerland|zurich|japan|australia|san francisco|new york|seattle|singapore|india|israel|"
    r"poland|netherlands|amsterdam|ireland|dublin|dubai|united arab emirates|spain|italy|sweden|"
    r"belgium|austria|portugal|cyprus|nicosia|limassol|larnaca|paphos|κυπροσ|κυπρο|λευκωσια|"
    r"λεμεσοσ|λεμεσο|λαρνακα|παφοσ|παφο|north macedonia|βορεια μακεδονια|skopje|kumanovo)\b"
)
SITE_ROLE = r"\b(?:site supervisor|site manager|site engineer|shipyard supervisor)\b"
OVERSEAS_WORKSITE = rf"(?:\bchina\b|\bsouth korea\b|\bvietnam\b|{ABROAD})"
OVERSEAS_SITE = re.compile(rf"(?:{SITE_ROLE}|\bplant\b|\bfactory\b).*{OVERSEAS_WORKSITE}")
OVERSEAS_ASSIGNMENT = re.compile(
    rf"\b(?:to|will) (?:join|oversee|supervise|lead|manage)\b(?: \w+){{0,10}} "
    rf"(?:shipyards?|shipbuilding projects?|newbuilding projects?) in {OVERSEAS_WORKSITE}"
)
EUR_LETTERS = r"(?:EUR|USD|GBP|CHF|CAD|AUD)"
NUMBER = r"\d[\d,.]*(?:\s*[kK])?"
SALARY_PATTERN = re.compile(
    rf"(?P<symbol>[€£$]|{EUR_LETTERS})\s*(?P<low>{NUMBER})"
    rf"(?:\s*(?:-|–|—|to)\s*(?:[€£$]|{EUR_LETTERS})?\s*(?P<high>{NUMBER}))?",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def title_config():
    return load_yaml(CONFIG / "job_titles.yaml")


def consulting_employer(company: str) -> bool:
    scope = title_config()["profile_focus"]["consulting"]
    return bool(re.search(scope["employers"], normalize(company)))


def title_key(title: str) -> str:
    value = normalize(title)
    for alias, canonical in title_config()["synonyms"].items():
        value = re.sub(rf"\b{re.escape(normalize(alias))}\b", normalize(canonical), value)
    return value


@lru_cache(maxsize=1)
def priority_keys(terms: tuple[str, ...]) -> tuple[str, ...]:
    # Only cache the public title configuration, never a vacancy or candidate.
    return tuple(title_key(term) for term in terms)


def geography(posting: Posting) -> tuple[str, str | None]:
    description = normalize(posting.description)
    location = normalize(posting.location or "")
    combined = " ".join((location, description))
    arrangement = normalize(posting.arrangement or "")
    if arrangement not in {"remote", "hybrid", "on site", "onsite"}:
        if re.search(r"\b(?:hybrid|υβριδικη)\b", location):
            arrangement = "hybrid"
        elif re.search(r"\bremote\b", location):
            arrangement = "remote"
        else:
            arrangement = ""
    if re.search(
        r"(?:excluding|except|not available in|cannot hire in|not eligible in)\s+greece\b", combined
    ):
        return "greece_excluded", arrangement or None
    if re.search(
        rf"\b(?:must (?:live|reside|be based) in|must relocate to)\s+(?:the\s+)?{ABROAD}",
        description,
    ):
        return "greece_excluded", arrangement or None
    title = normalize(posting.title)
    if OVERSEAS_SITE.search(title) or (
        re.search(SITE_ROLE, title) and OVERSEAS_ASSIGNMENT.search(description)
    ):
        return "greece_needs_verification", arrangement or None
    country = normalize(posting.country or "")
    if country and country not in GREEK_COUNTRIES | {"eu", "eea", "europe", "emea"}:
        return (
            "greece_excluded" if arrangement == "remote" else "relocation_required",
            arrangement or None,
        )
    locations = [
        normalize(part) for part in re.split(r"[|;/]|\s+or\s+", posting.location or "", flags=re.I)
    ]
    locations = [
        part for part in locations if part and part not in {"remote", "remote job", "hybrid", "on site"}
    ]
    conflicting_location = (
        re.search(ABROAD, location)
        or US_ATHENS.search(posting.location or "")
        or re.search(r"\b(?:including|worldwide|anywhere|global|europe|emea)\b", location)
        or (len(locations) > 1 and any(not re.search(GREECE, part) for part in locations))
    )
    local = not conflicting_location and (
        country in GREEK_COUNTRIES or bool(re.search(GREECE, location))
    )
    clauses = re.split(r"[.;!?\n]", posting.description)
    local_description = not locations and any(
        GREECE_BASE_CLAUSE.search(normalize(clause)) for clause in clauses
    )
    if local or local_description:
        return GREECE_BASED, arrangement or None
    if not arrangement and re.search(
        r"\b(?:fully remote|remote position|remote role|remote work from|work remotely from)\b",
        description,
    ):
        arrangement = "remote"
    if arrangement == "remote":
        only_abroad = re.search(
            rf"(?:must (?:live|reside|be based) in|remote (?:only )?in|remote from)"
            rf"\s+(?:the\s+)?{ABROAD}",
            combined,
        )
        if only_abroad or re.search(r"\b(?:us|uk|united states|united kingdom|canada) only\b", combined):
            return "greece_excluded", arrangement
        eu_scope = re.search(
            rf"(?:remote(?: work)? (?:from|within|in)|based in|eligible locations|anywhere in)"
            rf"\s+(?:the\s+)?{EU}",
            combined,
        )
        if eu_scope or re.fullmatch(r"(?:remote )?(?:eu|eea)(?: remote)?", location):
            return "eu_eea_confirmed", arrangement
        if re.search(r"\b(?:emea|europe|european)\b", combined):
            return "europe_remote_ambiguous", arrangement
        return "greece_needs_verification", arrangement
    if re.search(ABROAD, location) or US_ATHENS.search(posting.location or ""):
        return "relocation_required", arrangement or None
    return "greece_needs_verification", arrangement or None


def parse_amount(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        cleaned = str(value).strip().lower()
        multiplier = 1000 if cleaned.endswith("k") else 1
        cleaned = cleaned.rstrip("k").strip()
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cleaned):
            cleaned = cleaned.replace(",", "").replace(".", "")
        elif "," in cleaned and "." in cleaned:
            grouping = "," if cleaned.rindex(",") < cleaned.rindex(".") else "."
            cleaned = cleaned.replace(grouping, "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", ".")
        amount = float(cleaned) * multiplier
        return amount if math.isfinite(amount) and amount >= 0 else None
    except (ValueError, OverflowError):
        return None


def normalize_salary(posting: Posting, rates: dict[str, Any] | None = None) -> dict[str, Any]:
    salary = dict(posting.salary)
    if not salary:
        for match in SALARY_PATTERN.finditer(posting.description):
            evidence = posting.description[max(0, match.start() - 70) : match.end() + 55]
            context = normalize(evidence)
            if not re.search(
                r"\b(?:salary|pay range|compensation|hourly rate|daily rate|remuneration)\b", context
            ):
                continue
            symbol = match["symbol"].upper()
            currency = {"€": "EUR", "£": "GBP"}.get(symbol, symbol)
            if symbol == "$":
                currency = "USD" if re.search(r"\bUSD\b", evidence) else None
            period = next(
                (
                    name
                    for name, pattern in (
                        ("hour", r"hourly|per hour"),
                        ("day", r"daily|per day"),
                        ("month", r"monthly|per month"),
                        ("year", r"annually|annual|per year|yearly"),
                    )
                    if re.search(rf"\b(?:{pattern})\b", context)
                ),
                None,
            )
            kind = (
                "published_base"
                if re.search(r"\bbase (?:salary|pay|compensation)\b", context)
                else "published_range"
            )
            if "total compensation" in context:
                kind = "published_total"
            salary = {
                "currency": currency,
                "period": period,
                "type": kind,
                "min": match["low"],
                "max": match["high"],
                "evidence": evidence,
            }
            break
    if not salary:
        return {"type": "unknown", "confidence": "unknown"}
    salary["min"] = parse_amount(salary.get("min"))
    salary["max"] = parse_amount(salary.get("max"))
    if salary["min"] is not None and salary["max"] is not None and salary["max"] < salary["min"]:
        salary["confidence"] = "conflicting"
        return salary
    salary["confidence"] = (
        "published" if salary.get("type", "").startswith("published") else "unverified"
    )
    currency = str(salary.get("currency") or "").upper()
    period = normalize(str(salary.get("period") or ""))
    salary["currency"] = currency or None
    salary["period"] = period or None
    factor = {
        "annual": 1,
        "annually": 1,
        "yearly": 1,
        "year": 1,
        "per year": 1,
        "month": 12,
        "monthly": 12,
        "per month": 12,
    }.get(period)
    employment = normalize(posting.employment_type or "")
    if re.search(r"\b(?:contractor|contract|freelance|fixed term|temporary|consulting)\b", employment):
        return salary
    if factor and currency:
        fx: dict[str, Any] = (rates or {}).get(currency, {})
        rate = 1.0 if currency == "EUR" else parse_amount(fx.get("eur_per_unit"))
        if currency != "EUR":
            try:
                date.fromisoformat(str(fx.get("date")))
                if not fx.get("source"):
                    rate = None
            except ValueError:
                rate = None
        if rate:
            salary.update(
                {
                    f"annual_{bound}_eur": round(salary[bound] * factor * rate, 2)
                    for bound in ("min", "max")
                    if salary[bound] is not None
                }
            )
            if currency != "EUR":
                salary["fx"] = fx
    return salary


@dataclass
class Rank:
    score: float
    lower: float
    upper: float
    gate: str
    tier: str
    criteria: dict[str, Any]
    gaps: list[str]
    seniority: str


ACCEPTANCE_TEST = re.compile(r"\b(factory|site) acceptance (?:tests?|testing)\b")
VESSEL_CLASS = re.compile(
    r"\b(?:capesize|panamax|kamsarmax|handysize|handymax|supramax|ultramax|newcastlemax) "
    r"(?:dry )?bulk carriers?\b"
)


def skill_text(text: str) -> str:
    # Product names can contain role titles. Keep a separate mention of the role intact.
    text = re.sub(r"\b(?:ms|microsoft) project(?: manager)?\b", "microsoft project", text)
    text = re.sub(r"\btechnical fleet (manager|director)\b", r"fleet technical \1", text)
    if re.search("[α-ω]", text):
        for pattern, term in (
            (r"(?:διαχειριση|διοικηση) εργων", "project management"),
            (r"τεχνικοσ διευθυντησ|τεχνικη διευθυντρια", "technical director"),
            (r"μηχανικοσ περιβαλλοντοσ", "environmental engineer"),
            (r"ναυπηγοσ", "naval architect"),
            (r"συντηρησησ?", "maintenance"),
            (r"ενεργειακησ? αποδοσησ?", "energy efficiency"),
        ):
            text = re.sub(rf"\b(?:{pattern})\b", term, text)
    return ACCEPTANCE_TEST.sub(r"\1 acceptance test", text)


def skill_phrases(profile_items: list[dict]) -> dict[str, str]:
    """Prepare a private, request-local set of complete phrases for a batch."""
    skills: dict[str, str] = {}
    for label in sorted({str(s) for item in profile_items for s in item.get("skills", []) if s}):
        key = skill_text(normalize(label))
        if key and not key.endswith(" department"):
            skills.setdefault(f" {key} ", label)
    return skills


def phrase_hits(phrases: dict[str, str], text: str) -> list[str]:
    # Both sides have passed through normalize and skill_text. Whitespace is
    # the only separator left, so a substring cannot match part of a word.
    padded = f" {text} "
    return sorted(label for phrase, label in phrases.items() if phrase in padded)


def skill_hits(profile_items: list[dict], text: str) -> list[str]:
    return phrase_hits(skill_phrases(profile_items), text)


def vessel_experience(profile_items: list[dict], text: str, direct: list[str]) -> list[str]:
    """A vessel size can support a broader fleet match, never a different specific size."""
    if VESSEL_CLASS.search(text) or any("bulk carrier" in normalize(skill) for skill in direct):
        return []
    if not re.search(r"\b(?:bulk carriers?|dry bulk (?:fleet|vessels?|superintendent))\b", text):
        return []
    for item in profile_items:
        for skill in item.get("skills", []):
            if VESSEL_CLASS.fullmatch(normalize(str(skill))):
                return ["Bulk carrier experience"]
    return []


def leadership_evidence(
    history: list[dict], title: str, description: str, direct: list[str]
) -> dict[str, str]:
    """Return one supporting phrase per duty, without reusing a direct skill."""
    focus = title_config()["profile_focus"]
    jobs = [
        {normalize(str(label)) for label in [item.get("role", ""), *item.get("skills", [])]}
        for item in history
    ]
    credited = {normalize(label) for label in direct}
    evidence: dict[str, str] = {}
    for rule in focus["leadership_duties"]:
        if "title" in rule and not re.search(rule["title"], title):
            continue
        if any(key in rule and not re.search(rule[key], description) for key in ("domain", "context")):
            continue
        duty = next(
            (
                match
                for match in re.finditer(rule["duty"], description)
                if not ("exclude_duty" in rule and re.search(rule["exclude_duty"], match.group()))
                and not re.search(
                    r"\b(?:not|never|no need to|δεν|χωρισ να) (?:\w+ ){0,2}$",
                    description[max(0, match.start() - 40) : match.start()],
                )
            ),
            None,
        )
        if not duty or any(re.fullmatch(rule["work"], term) for term in credited):
            continue
        for job in jobs:
            if "field" in rule and not any(re.search(rule["field"], term) for term in job):
                continue
            supporting = {term for term in job if re.fullmatch(rule["work"], term)}
            if supporting:
                evidence[rule["label"]] = duty.group()
                credited.update(supporting)
                break
    return evidence


def equivalent_skills(history: list[dict], description: str, direct: list[str]) -> dict[str, str]:
    """Recognise equivalent wording only for a documented professional skill."""
    labels = sorted({str(s) for item in history for s in item.get("skills", []) if s})
    evidence: dict[str, str] = {}
    for rule in title_config()["profile_focus"]["equivalent_skills"]:
        if not (phrase := re.search(rule["posting"], description)):
            continue
        matching = [label for label in labels if re.fullmatch(rule["skill"], normalize(label))]
        if matching and not any(label in direct for label in matching):
            evidence[matching[0]] = phrase.group()
    return evidence


RoleScope = Literal["core", "related", "scientific"]


@dataclass(frozen=True)
class RoleMatch:
    reason: str
    scope: RoleScope = "core"


def scientific_match(
    title: str, description: str, profile: dict, rules: dict, *, work_only: bool
) -> RoleMatch | None:
    """Pair a discipline in the posting with evidence from one profile section."""
    text = f"{title} {description}"
    if re.search(rules["excluded_title"], title) or re.search(rules["excluded_field"], text):
        return None

    # A data/AI role needs a shared method, even at an engineering employer.
    methods = rules["methods"]
    domains = methods if re.search(rules["data_title"], title) else methods + rules["engineering"]
    supported = [
        domain
        for domain in domains
        if re.search(domain["posting"], text)
        or ("title" in domain and re.search(domain["title"], title))
    ]
    sections = [("experience", "work history")]
    if not work_only:
        sections.append(("independent_projects", "independent projects"))
    evidence: list[str] = []
    for section, label in sections:
        skills = [
            normalize(str(skill))
            for item in profile.get(section, [])
            for skill in item.get("skills", [])
        ]
        for domain in supported:
            pattern = domain.get("skill", domain["posting"])
            if any(re.search(pattern, skill) for skill in skills):
                evidence.append(f"{domain['name']} ({label})")
                break
    return RoleMatch(" · ".join(evidence), scope="scientific") if evidence else None


def relevance_reason(
    title: str,
    *,
    priority: bool,
    senior: bool,
    contextual_leadership: str | None,
    description: str,
    profile: dict,
    work_overlap: bool,
    consulting: bool = False,
) -> RoleMatch | None:
    focus = title_config()["profile_focus"]
    # Associate partner and associate director are leadership grades in consulting.
    exclusion_title = (
        re.sub(r"\bassociate (?=(?:director|partner)\b)", "", title) if consulting else title
    )
    if any(re.search(rf"\b(?:{pattern})\b", exclusion_title) for pattern in focus["excluded"]):
        return None
    science = focus["scientific"]
    scientific_title = re.search(science["title"], title)
    if consulting:
        scope = focus["consulting"]
        if not re.search(scope["role_level"], title) or re.search(scope["excluded"], title):
            return None
        work_skills = [
            normalize(str(skill))
            for item in profile.get("experience", [])
            for skill in item.get("skills", [])
        ]
        contextual_title = bool(re.fullmatch(scope["contextual_title"], title))
        for domain in scope["domains"]:
            if not (
                re.search(domain["title"], title)
                or (contextual_title and re.search(domain["description"], description))
            ):
                continue
            if any(re.search(domain["professional_skill"], skill) for skill in work_skills):
                if scientific_title:
                    return scientific_match(title, description, profile, science, work_only=True)
                return RoleMatch(domain["reason"])
        return None
    if scientific_title:
        return scientific_match(title, description, profile, science, work_only=False)
    # Generic references to fleet operations can also describe road transport.
    if not contextual_leadership and any(
        rule.get("required") and re.fullmatch(rule["title"], title)
        for rule in focus.get("contextual_leadership", ())
    ):
        return None
    has_domain = any(
        re.search(rf"\b(?:{pattern})\b", f"{title} {description}")
        for pattern in focus["leadership_context"]
    )
    ambiguous_priority = any(
        re.search(rf"\b(?:{pattern})\b", title) for pattern in focus["ambiguous_priority"]
    )
    if priority and (not ambiguous_priority or has_domain):
        return RoleMatch("Matches a target leadership title")
    for constraint in focus.get("requires_domain_evidence", []):
        if not re.search(constraint["title"], title):
            continue
        if not any(
            re.search(constraint["candidate_skill"], normalize(str(skill)))
            for group in ("experience", "independent_projects")
            for item in profile.get(group, [])
            for skill in item.get("skills", [])
        ):
            return None
        if senior:
            return RoleMatch("Leadership role with the required domain experience")
    if contextual_leadership:
        return RoleMatch(contextual_leadership)
    for role in focus["transferable_roles"]:
        if re.search(role["title"], title) and (not role.get("requires_context") or has_domain):
            return RoleMatch(role["reason"])
    if any(re.search(rf"\b(?:{pattern})\b", title) for pattern in focus["direct"]):
        return RoleMatch("Role aligns with an engineering or environmental specialism")
    if senior and (
        any(re.search(rf"\b(?:{pattern})\b", title) for pattern in focus["leadership_domains"])
        or (
            has_domain
            and re.search(r"\b(?:project|programme|operations|o m|site|plant|facilities)\b", title)
        )
    ):
        return RoleMatch("Technical, project or operational leadership")
    # Keep existing matches in their original group. Only the additional roles
    # use these narrow title and duty combinations, without any scoring bonus.
    for role in focus["related_roles"]:
        if role.get("work_overlap") and not work_overlap:
            continue
        if not re.fullmatch(role["title"], title):
            continue
        if all(re.search(rf"\b(?:{pattern})\b", description) for pattern in role.get("evidence", ())):
            return RoleMatch(role["reason"], scope="related")
    return None


def role_weights(scoring: dict) -> dict[str, float]:
    """Keep the five role factors proportional, including with older configuration files."""
    names = ("experience", "seniority", "technical", "geography", "strategic")
    values = {key: float(scoring["weights"][key]) for key in names}
    total = sum(values.values())
    if not math.isfinite(total) or total <= 0 or min(values.values()) < 0:
        raise ValueError("Role weights must be non-negative with a positive finite sum")
    return {key: value * 100 / total for key, value in values.items()}


def rank(
    posting: Posting, eligibility: str, salary: dict, profile: dict, config: dict | None = None
) -> Rank:
    # Keep the existing call signature for collectors. Compensation is never a ranking input.
    scoring = config or load_yaml(CONFIG / "scoring.yaml")
    title = title_key(posting.title)
    consulting = consulting_employer(posting.company)
    description = normalize(clean(posting.description) if consulting else posting.description)
    text = skill_text(f"{normalize(posting.title)} {description}")
    focus = title_config()
    consulting_location = True
    if consulting:
        location = normalize(posting.location or "")
        remote = (
            eligibility == GREECE_BASED
            and bool(re.search(r"\bremote\b", f"{location} {normalize(posting.arrangement or '')}"))
            and (
                not location
                or bool(
                    re.fullmatch(
                        r"(?:remote(?: (?:greece|gr|hellas|ελλαδα))?|(?:greece|gr|hellas|ελλαδα)(?: remote)?)",
                        location,
                    )
                )
            )
        )
        consulting_location = bool(
            re.search(focus["profile_focus"]["consulting"]["athens_location"], location) or remote
        )
    priority = any(
        re.search(rf"\b{re.escape(priority_key)}\b", title)
        for priority_key in priority_keys(tuple(focus["priority"]))
    )
    excluded = any(re.search(rf"\b{re.escape(normalize(term))}\b", title) for term in focus["excluded"])
    job_context = f"{normalize(posting.company)} {description}"
    leadership = next(
        (
            rule
            for rule in focus["profile_focus"].get("contextual_leadership", [])
            if re.fullmatch(rule["title"], title)
            and re.search(rule["evidence"], job_context)
            and all(re.search(pattern, description) for pattern in rule.get("duties", ()))
        ),
        None,
    )
    contextual_leadership = leadership["reason"] if leadership else None
    # A Greek lead engineer and a department head can both start with Επικεφαλής.
    # Keep the original title and vacancy identity independent of this distinction.
    executive = bool(
        re.search(r"\b(?:director|vice president|chief|head of)\b", title)
        or (leadership and leadership.get("executive"))
    )
    superintendent = bool(
        re.search(r"\bsuperintendent\b", title)
        and (
            re.search(
                r"\b(?:marine|technical|fleet|vessels?|drydock|dry bulk|vetting|hsqe|hseq|"
                r"superintendent engineer)\b",
                title,
            )
            or (
                title == "superintendent"
                and re.search(r"\b(?:ship management|shipmanagement|maritime|vessels?)\b", job_context)
            )
        )
        and not excluded
        and not re.search(r"\b(?:assistant|coordinator)\b", title)
    )
    managerial = bool(
        contextual_leadership
        or superintendent
        or re.search(r"\b(?:manager|lead|team leader|supervisor|principal|staff)\b", title)
    )
    specialist = bool(re.search(r"\bsenior\b", title) and not excluded)
    seniority = (
        "executive"
        if executive
        else "senior"
        if managerial or priority or specialist
        else "unclassified"
    )
    experience = skill_hits(profile.get("experience", []), text)
    related = vessel_experience(profile.get("experience", []), text, experience)
    projects = skill_hits(profile.get("independent_projects", []), text)
    fit = (
        None
        if excluded or (consulting and not consulting_location)
        else relevance_reason(
            title,
            priority=priority,
            senior=executive or managerial,
            contextual_leadership=contextual_leadership,
            description=description,
            profile=profile,
            work_overlap=bool(experience or related),
            consulting=consulting,
        )
    )
    # Keep these comparisons downstream of every role filter. Employment
    # evidence cannot make an unrelated, consulting or research role qualify.
    equivalents: dict[str, str] = {}
    duties: dict[str, str] = {}
    if fit and fit.scope != "scientific" and not consulting and (executive or managerial):
        history = profile.get("experience", [])
        equivalents = equivalent_skills(history, description, experience)
        experience = sorted([*experience, *equivalents])
        duties = leadership_evidence(history, title, description, experience)
        related.extend(duties)
    legal = [
        line
        for line in posting.mandatory
        if re.search(
            r"\b(?:security clearance|citizenship|licen[cs]e|licensed|right to work|chartered)\b",
            line,
            re.I,
        )
    ]
    confirmed = [normalize(str(item)) for item in profile.get("confirmed_qualifications", [])]
    gaps = [line for line in legal if not any(term and term in normalize(line) for term in confirmed)]
    gate = (
        "excluded_title"
        if excluded
        else "geography_ineligible"
        if eligibility == "greece_excluded"
        else (
            "mandatory_evidence_required"
            if gaps
            else "relocation_review"
            if eligibility == "relocation_required"
            else "eligibility_pending"
            if eligibility != GREECE_BASED
            else "eligible"
        )
    )
    location_scores = {
        GREECE_BASED: 100,
        "eu_eea_confirmed": 95,
        "europe_remote_ambiguous": 45,
        "greece_needs_verification": 35,
        "relocation_required": 20,
        "greece_excluded": 0,
    }
    # Transferable experience contributes to work history only. It cannot
    # establish a specific technical skill, licence or mandatory qualification.
    work_hits = len(experience) + len(related)
    components: dict[str, float] = {
        "experience": min(100, 25 + work_hits * 15) if work_hits else 0,
        "seniority": 100 if priority else 80 if executive else 65 if managerial or specialist else 20,
        "technical": min(100, len(experience) * 14 + len(projects) * 10),
        "geography": location_scores[eligibility],
        "strategic": 90 if priority and executive else 75 if priority else 55 if executive else 30,
    }
    weights = role_weights(scoring)
    score = round(sum(value * weights[name] for name, value in components.items()) / 100, 1)
    tier = opportunity_tier(score, scoring["thresholds"], gate == "eligible" and bool(fit))
    return Rank(
        score,
        score,
        score,
        gate,
        tier,
        {
            "scores": components,
            "weights": weights,
            "priority_threshold": scoring["thresholds"]["priority"],
            "strong_threshold": scoring["thresholds"]["strong"],
            "exploratory_threshold": scoring["thresholds"]["exploratory"],
            "experience": experience,
            "related_experience": related,
            "equivalent_skills": equivalents,
            "leadership_duties": duties,
            "independent_projects": projects,
            "profile_relevant": fit is not None,
            "profile_relevance": fit.reason if fit else None,
            "related_role": bool(fit and fit.scope == "related"),
            "scientific_role": bool(fit and fit.scope == "scientific"),
        },
        gaps,
        seniority,
    )


def opportunity_tier(score: float, thresholds: dict[str, float], priority_allowed: bool) -> str:
    for name in ("priority", "strong", "exploratory"):
        if score >= thresholds[name]:
            return "review" if name == "priority" and not priority_allowed else name
    return "lower"
