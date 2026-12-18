import math
import re
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Any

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


def skill_hits(profile_items: list[dict], text: str) -> list[str]:
    skills = {str(skill) for item in profile_items for skill in item.get("skills", []) if skill}
    return sorted(skill for skill in skills if re.search(rf"\b{re.escape(normalize(skill))}\b", text))


def relevance_reason(
    title: str,
    *,
    priority: bool,
    senior: bool,
    contextual_leadership: str | None,
    description: str,
    profile: dict,
    consulting: bool = False,
) -> str | None:
    focus = title_config()["profile_focus"]
    # Associate partner and associate director are leadership grades in consulting.
    exclusion_title = (
        re.sub(r"\bassociate (?=(?:director|partner)\b)", "", title) if consulting else title
    )
    if any(re.search(rf"\b(?:{pattern})\b", exclusion_title) for pattern in focus["excluded"]):
        return None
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
                return domain["reason"]
        return None
    has_domain = any(
        re.search(rf"\b(?:{pattern})\b", f"{title} {description}")
        for pattern in focus["leadership_context"]
    )
    ambiguous_priority = any(
        re.search(rf"\b(?:{pattern})\b", title) for pattern in focus["ambiguous_priority"]
    )
    if priority and (not ambiguous_priority or has_domain):
        return "Matches a target leadership title"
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
            return "Leadership role with the required domain experience"
    if contextual_leadership:
        return contextual_leadership
    if any(re.search(rf"\b(?:{pattern})\b", title) for pattern in focus["direct"]):
        return "Role aligns with an engineering or environmental specialism"
    if senior and (
        any(re.search(rf"\b(?:{pattern})\b", title) for pattern in focus["leadership_domains"])
        or (
            has_domain
            and re.search(r"\b(?:project|programme|operations|o m|site|plant|facilities)\b", title)
        )
    ):
        return "Technical, project or operational leadership"
    return None


def rank(
    posting: Posting, eligibility: str, salary: dict, profile: dict, config: dict | None = None
) -> Rank:
    scoring = config or load_yaml(CONFIG / "scoring.yaml")
    title = title_key(posting.title)
    consulting = consulting_employer(posting.company)
    description = normalize(clean(posting.description) if consulting else posting.description)
    text = f"{normalize(posting.title)} {description}"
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
    contextual_leadership = next(
        (
            rule["reason"]
            for rule in focus["profile_focus"].get("contextual_leadership", [])
            if re.fullmatch(rule["title"], title) and re.search(rule["evidence"], job_context)
        ),
        None,
    )
    executive = bool(re.search(r"\b(?:director|vice president|chief|head of)\b", title))
    managerial = bool(
        contextual_leadership
        or re.search(r"\b(?:manager|lead|team leader|supervisor|principal|staff)\b", title)
    )
    seniority = "executive" if executive else "senior" if managerial or priority else "unclassified"
    experience = skill_hits(profile.get("experience", []), text)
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
            consulting=consulting,
        )
    )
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
    components: dict[str, float | None] = {
        "experience": min(100, 25 + len(experience) * 15) if experience else 0,
        "seniority": 100 if priority else 80 if executive else 65 if managerial else 20,
        "technical": min(100, len(experience) * 14 + len(projects) * 10),
        "compensation": None,
        "geography": location_scores[eligibility],
        "strategic": 90 if priority and executive else 75 if priority else 55 if executive else 30,
    }
    target = float(profile.get("target_base_eur") or scoring["default_target_eur"])
    minimum, maximum = salary.get("annual_min_eur"), salary.get("annual_max_eur")
    if salary.get("type") == "published_base" and minimum is not None:
        components["compensation"] = min(100, minimum / target * 100)
    low = sum(float(value or 0) * scoring["weights"][name] / 100 for name, value in components.items())
    maximum_comp = (
        min(100, maximum / target * 100)
        if (maximum is not None and salary.get("type") == "published_base" and minimum is None)
        else 100
    )
    high = (
        low + scoring["weights"]["compensation"] * maximum_comp / 100
        if (components["compensation"] is None)
        else low
    )
    score = round((low + high) / 2, 1)
    tier = next(
        (name for name in ("priority", "strong", "investigate") if score >= scoring["thresholds"][name]),
        "lower",
    )
    if (gate != "eligible" or not fit) and tier == "priority":
        tier = "review"
    return Rank(
        score,
        round(low, 1),
        round(high, 1),
        gate,
        tier,
        {
            "scores": components,
            "experience": experience,
            "independent_projects": projects,
            "profile_relevant": fit is not None,
            "profile_relevance": fit,
            "compensation": "unknown" if components["compensation"] is None else "published_base",
        },
        gaps,
        seniority,
    )
