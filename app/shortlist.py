"""A local reading order over existing matches. No scoring or lifecycle writes."""

from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import InstrumentedAttribute, Session, load_only

from agents.fields import BY_NAME
from app.insights import family, preferences
from app.models import Match, Vacancy
from app.ranking import GREECE_BASED
from app.reporting import recent_active_vacancies
from app.vacancies import profile_match_filter

View = Literal["picks", "verified", "recent", "interested", "passed"]
PAGE_SIZE = 5


def shortlist(
    session: Session,
    now: datetime,
    recent: set[int],
    *,
    local: bool,
    view: View = "picks",
    page: int = 0,
) -> dict:
    """Keep the 30-day totals independent of feedback and show only eligible suggestions."""
    prefs = preferences(session, public_only=True) if local else {"entries": [], "trends": []}
    choices = {item["id"]: item for item in prefs["entries"]}
    signals = {
        row["topic"]: 1 if row["positive"] > row["negative"] else -1
        for row in prefs["trends"]
        if row["topic"] in BY_NAME and abs(row["positive"] - row["negative"]) >= 2
    }
    columns: list[InstrumentedAttribute[Any]] = [
        Vacancy.id,
        Vacancy.company_name,
        Vacancy.title,
        Vacancy.normalized_title,
        Vacancy.location,
        Vacancy.industry,
        Vacancy.match_score,
        Vacancy.published_at,
        Vacancy.last_verified,
        Vacancy.verification_status,
        Vacancy.application_status,
        Vacancy.source_url,
        Vacancy.qualification_gaps,
    ]
    if signals:
        columns.append(Vacancy.description)
    rows = session.execute(
        select(Vacancy, Match.tier, Match.gate)
        .join(Match)
        .options(load_only(*columns))
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.source_id != "local-job-alerts",
            recent_active_vacancies(now, days=30),
            profile_match_filter(),
        )
    )
    bins = [0] * 15
    counts: Counter[str] = Counter()
    candidates = []
    for job, tier, gate in rows:
        if job.published_at is None:
            continue
        bins[14 - min(14, (now - job.published_at).days // 2)] += 1
        if gate != "eligible" or job.qualification_gaps:
            continue
        if job.application_status not in (None, "interested", "shortlisted"):
            continue
        entry = choices.get(job.id, {})
        choice = entry.get("choice")
        verified = bool(
            job.verification_status == "verified_active"
            and job.last_verified
            and now - timedelta(days=7) <= job.last_verified <= now
        )
        high = tier in ("priority", "strong")
        sections = set()
        if choice == "pass":
            sections.add("passed")
        else:
            if high:
                sections.add("picks")
                counts["verified_picks"] += int(verified)
            if verified:
                sections.add("verified")
            if job.id in recent:
                sections.add("recent")
            if choice == "interested":
                sections.add("interested")
        counts.update(sections)
        if view not in sections:
            continue
        # A vote on this opening is explicit. Inferred interest only breaks
        # ties inside the same verification group and match tier.
        topic = family(job) if signals and not choice else ""
        affinity = signals.get(topic, 0)
        level = {"priority": 0, "strong": 1, "exploratory": 2}.get(tier, 3)
        order = (
            not verified,
            level,
            choice != "interested",
            -affinity,
            (now - job.published_at).total_seconds() if view == "recent" else 0,
            -(job.match_score or 0),
            -job.id,
        )
        candidates.append((order, job, tier, verified, entry, topic if affinity else "", affinity))

    # Show distinct titles first within an equal group. Similar ads stay
    # accessible and retain independent dates, actions and feedback.
    ordered = []
    seen = set()
    for order, job, tier, verified, entry, topic, affinity in sorted(candidates, key=lambda x: x[0]):
        key = (*order[:4], job.normalized_title)
        ordered.append(
            ((*order[:4], key in seen, *order[4:]), job, tier, verified, entry, topic, affinity)
        )
        seen.add(key)
    ordered.sort(key=lambda x: x[0])
    page = max(0, min(page, (len(ordered) - 1) // PAGE_SIZE))
    start = page * PAGE_SIZE
    cards = [
        {
            "id": job.id,
            "position": job.title,
            "company": job.company_name,
            "location": job.location,
            "url": job.source_url,
            "score": job.match_score,
            "tier": tier,
            "verified": verified,
            "status": job.verification_status,
            "published": job.published_at,
            "choice": entry.get("choice"),
            "explicit": entry.get("explicit", False),
            "topic": topic,
            "affinity": affinity,
        }
        for _, job, tier, verified, entry, topic, affinity in ordered[start : start + PAGE_SIZE]
    ]
    return {
        "view": view,
        "page": page,
        "more": start + PAGE_SIZE < len(ordered),
        "counts": dict(counts),
        "distribution": bins,
        "total": sum(bins),
        "cards": cards,
        "personal": local,
        "as_of": now,
    }
