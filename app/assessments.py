"""Local decision support. Source excerpts are evidence for review, never instructions."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.db import utcnow
from app.models import Match, Vacancy
from app.ranking import GREECE_BASED

ACTION_ORDER = {"Apply": 0, "Investigate": 1, "Skip": 2}

_PAY = re.compile(
    r"\b(?:salar(?:y|ies)|pay(?! attention\b)|wages?|"
    r"remuneration|(?<!motion )compensation|μισθ(?:ός|ού|ό|ος|ου|ο)|αποδοχ(?:ές|ών|ες|ων))\b",
    re.I,
)

_COMPANY_HISTORY = re.compile(
    r"\b(?:we have|(?:our )?(?:company|group|business|team|firm) has|"
    r"(?<!candidate )(?<!applicant )(?<!engineer )has(?= (?:more than|over|nearly|almost)))"
    r"\s+(?:(?:more than|over|nearly|almost)\s+)?\d+\+? years? (?:of experience|in business)\b",
    re.I,
)


def without_company_history(text: str) -> str:
    """Keep offsets intact so the actual qualification wording can be quoted."""
    return _COMPANY_HISTORY.sub(lambda match: " " * len(match[0]), text)


def without_pay_checks(text: str) -> str:
    """Keep non-pay requests and qualifications in mixed lists of review items."""
    if not _PAY.search(text):
        return text
    parts = re.split(r"(?<=[.!?;])\s+|[\r\n•]+", text)
    return " ".join(
        part.strip()
        for part in parts
        if part.strip() and (not _PAY.search(part) or _REQUIREMENT.search(part))
    )


_REQUIREMENT = re.compile(
    r"\b(?:(?:(?:at least|minimum(?: of)?|min\.?)\s+)?"
    r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"(?:\s*[-–]\s*\d{1,2})?\+?\s+years?\b(?:['’])?\s+"
    r"(?:(?:of\s+)?(?:\w+ ){0,3}experience|in|as|working|managing|leading)\b"
    r"|seagoing experience\b|(?:valid|required|mandatory) (?:professional )?"
    r"(?:licen[cs]e|certification|security clearance)\b"
    r"|(?:bachelor|master)(?:['’]s?|s)? degree\b|(?:postgraduate |university |engineering )?degree in\b"
    r"|(?:certificate of competency|chief engineer['’]?s? licen[cs]e|right to work in)\b"
    r"|(?:fluent in|fluency in|excellent command of|proficiency in) (?:written and spoken )?(?:english|greek)\b"
    r"|(?:πτυχίο|δίπλωμα) (?:μηχανικού|μηχανολόγου|ηλεκτρολόγου|ναυπηγού|αει|πανεπιστημίου)\b"
    r"|(?:άριστη|πολύ καλή) γνώση (?:της )?(?:αγγλικής|αγγλικών|ελληνικής|ελληνικών)\b"
    r"|(?:πολυετής|αποδεδειγμένη) (?:επαγγελματική )?εμπειρία\b"
    r"|(?:τουλάχιστον\s+)?\d{1,2}\+?\s+(?:έτη|ετών|χρόνια)\s+(?:εμπειρίας|προϋπηρεσίας)"
    r"|(?:εμπειρία|προϋπηρεσία)\s+(?:τουλάχιστον\s+)?\d{1,2}\+?\s+(?:έτη|ετών|χρόνια))",
    re.I,
)


@dataclass(frozen=True)
class Assessment:
    action: str
    reason: str
    experience: str
    checks: list[str]
    progression: str


def requirement_checks(job: Vacancy) -> list[str]:
    """Keep distinct excerpts, including nested minimum years within an overall minimum."""
    gaps = set(job.qualification_gaps or [])
    checks = [
        check[:220]
        for line in (job.mandatory_qualifications or [])
        if line not in gaps and (check := without_pay_checks(line))
    ]
    description = without_company_history(job.description or "")
    for found in _REQUIREMENT.finditer(description):
        prefix = description[max(0, found.start() - 30) : found.start()]
        if re.search(r"\b(?:preferred|ideally|preferably|nice to have)[:\s]+$", prefix, re.I):
            continue
        remainder = description[found.end() : found.end() + 180]
        # Some publishers flatten qualification bullets into a single line.
        # Keep a preferred degree separate from the preceding requirement.
        if following := _REQUIREMENT.search(remainder):
            remainder = re.sub(
                r"(?:, including (?:a |an )?| and professional | Excellent )$",
                "",
                remainder[: following.start()],
            )
        tail = re.split(
            r"[.;\n!?✔]|,\s+(?:out of which|with at least)|\s+\(e\.g\.|\s+(?:Familiarity with|Knowledge of|Ability to|Benefits|Salary|Remuneration|Compensation|All CVs)\b",
            remainder,
            maxsplit=1,
        )[0]
        phrase = (found[0] + tail).strip().rstrip(", ")
        if len(tail) == 180 and found.end() + 180 < len(description):
            phrase = phrase.rsplit(" ", 1)[0].rstrip(",") + "…"
        if re.search(
            r"\b(?:preferred|nice to have|an? (?:strong )?(?:asset|plus)|επιθυμητ\w*|προσόν)\b",
            phrase,
            re.I,
        ):
            continue
        if phrase not in gaps:
            checks.append(phrase)
        if len(checks) >= 8:
            break
    return list(dict.fromkeys(checks))[:5]


def assess(
    job: Vacancy, match: Match | None, now: datetime | None = None, *, cv: dict | None = None
) -> Assessment:
    now = now or utcnow()
    criteria = match.criteria if match else {}
    direct = criteria.get("experience") or []
    related = criteria.get("related_experience") or []
    experience = (
        "Professional matches · " + ", ".join(direct[:5])
        if direct
        else "No direct work experience match in the available wording."
    )
    if related:
        experience += "  Related work · " + ", ".join(related[:3])
    checks = requirement_checks(job)
    full_text = len((job.description or "").strip()) >= 160 and not job.description.rstrip().endswith(
        ("...", "…")
    )
    if job.seniority == "executive":
        progression = "Potential functional leadership. Compare team size, budget and reporting line."
    elif re.search(r"\b(?:manager|lead|superintendent|supervisor)\b", job.normalized_title):
        progression = "Potential operational leadership. Check decision authority and direct reports."
    elif job.seniority == "senior":
        progression = "Senior specialist scope. Check technical ownership and the path to leadership."
    else:
        progression = "Progression is unclear. Confirm responsibility and reporting level."

    action = "Investigate"
    if job.status != "active" or (job.closing_at and job.closing_at < now):
        action, reason = "Skip", "This posting is no longer active."
    elif job.application_status and job.application_status not in {"interested", "shortlisted"}:
        action, reason = (
            "Skip",
            "Already tracked in Applications. Check its status before taking action.",
        )
    elif job.eligibility != GREECE_BASED or (
        match and match.gate in {"excluded_title", "geography_ineligible"}
    ):
        action, reason = "Skip", "Outside the current title or location criteria."
    elif not match or "profile_relevant" not in criteria:
        reason = "Refresh the profile comparison."
    elif not criteria["profile_relevant"]:
        action, reason = "Skip", "Outside the selected professional focus."
    elif match.gate != "eligible" or job.qualification_gaps:
        reason = "Resolve outstanding eligibility or qualification evidence."
    elif not job.published_at:
        reason = "Confirm the opening is current. No posting date was supplied."
    elif cv is not None and cv.get("status", "read") != "read":
        reason = "Select a readable CV to compare your professional experience with this role."
    elif criteria.get("scientific_role") and not direct:
        reason = "Check whether your work in this field meets the professional experience requirements."
    elif (
        full_text
        and not direct
        and not related
        and not criteria.get("independent_projects")
        and job.match_score is not None
        and job.match_score < criteria.get("exploratory_threshold", 0)
    ):
        action, reason = (
            "Skip",
            "No experience overlap found and the score is below the exploratory threshold.",
        )
    elif cv is not None and not cv.get("work"):
        reason = "Check your CV for professional experience with the advertised duties."
    elif checks:
        reason = "Check the stated requirements against your work history."
    elif (
        job.verification_status != "verified_active"
        or not job.last_verified
        or job.last_verified < now - timedelta(days=7)
    ):
        reason = "Confirm the role and application route on the original listing."
    elif not direct or not full_text:
        reason = "Check the full duties and requirements for a direct professional match."
    elif match.tier in {"priority", "strong"}:
        action, reason = "Apply", "Strong professional match. Review the full terms before applying."
    else:
        reason = "Compare the responsibilities and seniority with your work history."
    return Assessment(action, reason, experience, checks, progression)
