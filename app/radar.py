"""Employer-level reading priorities based on public, dated evidence in Greece."""

import re
from collections import Counter, defaultdict
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.briefing import group_jobs, link
from app.db import utcnow
from app.models import (
    CompanyWatch,
    Employer,
    EmployerAlias,
    Intelligence,
    Match,
    Source,
    Vacancy,
    VacancyHistory,
)
from app.publisher_discovery import named_company, specialty
from app.radar_sources import CATEGORY, MANUAL, SECTORS, feed_status
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, is_vacancy_publisher, normalize
from app.reporting import visible_employer
from app.source_websites import identity_key
from app.vacancies import ARCHIVED_VACANCY_STATUSES, canonical, profile_match_filter

GREEK_CONTEXT = re.compile(
    r"\b(?:greece|greek|hellenic|athens|thessaloniki|piraeus|ελλαδ\w*|ελληνικ\w*|αθηνα|πειραι\w*|θεσσαλονικ\w*)\b"
)
PRIORITY_SECTORS = set(SECTORS) - {"general"}
AGENCY = re.compile(
    r"\b(?:recruitment|staffing|executive search|hr services|human resource[s]? services|"
    r"manpowergroup|randstad|adecco|optimal business action|workforce solutions)\b"
)
NEXT_STEPS = {
    "executive_change": "Check the effective date and whether a successor has already been named.",
    "reorganisation": "Check which divisions are changing and whether leadership roles are affected.",
    "acquisition": "Review the integration plan and any stated changes to operations in Greece.",
    "investment": "Check the project location and whether funding is committed.",
    "funding": "Confirm the funded work and the next delivery milestone.",
    "industrial_facility": "Check commissioning dates and the local operations team.",
    "expansion": "Check the opening date and the local management structure.",
    "new_operations": "Confirm the new unit’s location and launch date.",
    "fleet_expansion": "Check vessel delivery dates and who will manage the fleet.",
    "engineering_contract": "Confirm the contractor, Greek work package and mobilisation dates.",
    "project_award": "Check the award decision, delivery partner and contract start date.",
    "contract_update": "Check which deliverables or dates changed under the existing contract.",
    "partnership_intent": "Check for a binding award before drawing hiring conclusions.",
}


def employer_index(companies: dict[int, Employer], aliases) -> dict[str, set[int]]:
    names: dict[str, set[int]] = defaultdict(set)
    for name, eid in [(c.name, c.id) for c in companies.values()] + list(aliases):
        key = identity_key(name)
        if eid in companies and len(key) >= 5 and named_company(name):
            names[key].add(eid)
    return names


def headline_company(headline: str, names: dict[str, set[int]]) -> int | None:
    # A name is a clue only. Never assign a multi-company announcement to one participant.
    words = normalize(headline[:500]).split()
    if "and" in words or "και" in words or "&" in headline:
        return None
    ids = set()
    for i in range(len(words)):
        for end in range(min(i + 8, len(words)), i, -1):
            if found := names.get(" ".join(words[i:end])):
                ids.update(found)
                break
    return next(iter(ids)) if len(ids) == 1 else None


def developments(
    session: Session, companies: dict[int, Employer], start: datetime, now: datetime, environment: str
):
    names = employer_index(
        companies, session.execute(select(EmployerAlias.alias, EmployerAlias.employer_id))
    )
    rows = []
    seen = set()
    for item, source in session.execute(
        select(Intelligence, Source)
        .join(Source, Source.id == Intelligence.source_id)
        .where(
            Source.category == CATEGORY,
            Source.id.not_in(excluded_source_ids()),
            Intelligence.published_at.between(start, now),
            Intelligence.created_at <= now,
        )
        .order_by(Intelligence.published_at.desc(), Intelligence.id.desc())
    ):
        manual = source.id == MANUAL
        if not manual and (not source.enabled or source.adapter != "news_rss"):
            continue
        if environment != "local" and (manual or source.settings.get("options", {}).get("local_only")):
            continue
        facts = item.facts
        headline = str(facts.get("headline") or "").strip()[:500]
        url = link(item.source_url)
        if not headline or not url or canonical(url) in seen:
            continue
        evidence = normalize(str(facts.get("source_evidence") or headline)[:4000])
        if source.id == "seed-athens-exchange" and not manual and not GREEK_CONTEXT.search(evidence):
            # A Greek listing alone does not place an issuer's foreign project in Greece.
            if not (
                item.employer_id
                or item.inference.get("reviewed_employer_id")
                or headline_company(headline, names)
            ):
                continue
        if manual:
            market = "Operator reviewed Greek relevance"
        elif GREEK_CONTEXT.search(evidence):
            market = "Greece mentioned"
        elif source.settings.get("country") == "GR":
            market = "Greek publisher · confirm project location"
        else:
            continue
        seen.add(canonical(url))
        reviewed = item.inference.get("reviewed_employer_id")
        if reviewed:
            eid, basis = reviewed, "Operator link"
        elif item.employer_id:
            eid, basis = item.employer_id, "Operator citation" if manual else "Publisher attribution"
        else:
            eid, basis = headline_company(headline, names), "Possible headline match"
        company = companies.get(eid) if eid else None
        sector = (
            company.sector
            if company and company.sector in PRIORITY_SECTORS
            else specialty(headline, facts.get("industry") or source.sector)
        )
        rows.append(
            {
                "id": item.id,
                "event": item.event_type,
                "headline": headline,
                "url": url,
                "published_utc": item.published_at,
                "sector": sector,
                "publisher": facts["channel"] if manual else source.name,
                "source_id": source.id,
                "market": market,
                "manual": manual,
                "employer_id": company.id if company else None,
                "company": company.name if company else None,
                "attribution": basis if company else "Unassigned",
                "reviewed": bool(reviewed),
                "follow_up": NEXT_STEPS.get(
                    item.event_type, "Check the announcement for local plans and dates before acting."
                ),
            }
        )
    return rows


def posting_activity(session: Session, start: datetime, now: datetime, companies: dict[int, Employer]):
    """Dated Greek publications, including later closures. Never infer a hire from a removal."""
    sources = {
        s.id: s
        for s in session.scalars(select(Source).where(Source.id.not_in(excluded_source_ids())))
        if s.id != "local-job-alerts" and is_vacancy_publisher(s)
    }
    jobs = []
    matches = set()
    reposts = select(VacancyHistory.vacancy_id).where(VacancyHistory.event == "reposted")
    for job, relevant in session.execute(
        select(Vacancy, profile_match_filter())
        .outerjoin(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
            Vacancy.published_at.between(start, now),
            Vacancy.first_seen <= now,
            Vacancy.id.not_in(reposts),
        )
    ):
        if job.employer_id not in companies or job.source_id not in sources or not link(job.source_url):
            continue
        jobs.append(job)
        if relevant:
            matches.add(job.id)

    activity: dict[int, list[dict]] = defaultdict(list)
    seen = set()
    for group in group_jobs(jobs):
        job = min(group, key=lambda j: (j.published_at, j.id))
        key = (job.employer_id, canonical(job.source_url))
        if key in seen:
            continue
        seen.add(key)
        activity[job.employer_id].append(
            {
                "id": job.id,
                "title": job.title,
                "published_utc": job.published_at,
                "url": job.source_url,
                "source_id": job.source_id,
                "publisher": sources[job.source_id].name,
                "match": any(j.id in matches for j in group),
                "executive": any(j.seniority == "executive" for j in group),
                "status": job.status,
                "verification": job.verification_status,
            }
        )
    return activity


def company_row(
    company: Employer,
    postings: list[dict],
    events: list[dict],
    start: datetime,
    watched: bool,
    *,
    include_activity: bool = False,
) -> dict[str, Any] | None:
    recent = sorted(
        (p for p in postings if p["published_utc"] >= start),
        key=lambda p: (not p["match"], not p["executive"], -p["published_utc"].toordinal(), p["id"]),
    )
    count = len(recent)
    baseline = [p for p in postings if p["published_utc"] < start]
    previous = len(baseline)
    previous_sources = {p["source_id"] for p in baseline}
    comparable = sum(p["source_id"] in previous_sources for p in recent)
    growing = previous > 0 and comparable >= previous + 2 and comparable * 2 >= previous * 3
    cluster = (
        count >= 3
        and not growing
        and (not previous or (count >= previous + 2 and count * 2 >= previous * 3))
    )
    if not (events or growing or cluster or (include_activity and count)):
        return None
    if not events and (
        not named_company(company.name)
        or company.sector in {"recruitment", "recruiter"}
        or AGENCY.search(normalize(company.name))
    ):
        return None
    matches = sum(p["match"] for p in recent)
    leaders = sum(p["executive"] for p in recent)
    sector = specialty(company.name, company.sector)
    if sector not in PRIORITY_SECTORS:
        labels = Counter(
            s
            for s in [*(e["sector"] for e in events), *(specialty(p["title"]) for p in recent)]
            if s in PRIORITY_SECTORS
        )
        if labels and (events or labels.most_common(1)[0][1] * 2 >= count):
            sector = labels.most_common(1)[0][0]
    points = {}
    if growing:
        points["Posting growth"] = 30
    elif cluster:
        points["Posting cluster"] = 14
    if events:
        # Manual and tentative name links are weaker than a reviewed feed attribution.
        strong = any(not e["manual"] and e["attribution"] != "Possible headline match" for e in events)
        points["Announcement"] = 25 if strong else 15
        if len({e["source_id"] for e in events if not e["manual"]}) > 1:
            points["Multiple feeds"] = 5
    if matches:
        points["Profile matches"] = 15
    if leaders:
        points["Executive postings"] = 10
    if watched:
        points["Watchlist"] = 10
    if sector in PRIORITY_SECTORS:
        points["Target sector"] = 5
    next_step = (
        events[0]["follow_up"]
        if events
        else "Review the dated listings and compare duties with the previous period."
        if growing
        else "Check whether the postings represent a new project or seasonal recruitment."
    )
    return {
        "employer_id": company.id,
        "company": company.name,
        "sector": sector,
        "watched": watched,
        "score": sum(points.values()),
        "points": points,
        "focus": watched or sector in PRIORITY_SECTORS or bool(leaders or matches or events),
        "momentum": "Rising" if growing else "Cluster" if cluster else "No rise established",
        "recent": count,
        "previous": previous,
        "comparable": comparable,
        "matches": matches,
        "executive": leaders,
        "announcements": events,
        "listings": recent,
        "baseline": baseline,
        "follow_up": next_step,
    }


def radar(
    session: Session,
    days: int = 14,
    timezone: str = "Europe/Athens",
    *,
    environment: str = "local",
    include_activity: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    if days not in {7, 14, 30}:
        raise ValueError("Choose 7, 14 or 30 days.")
    now = now or utcnow()
    zone = ZoneInfo(timezone)
    today = now.replace(tzinfo=UTC).astimezone(zone).date()

    def midnight(n: int):
        day = today - timedelta(days=n - 1)
        return datetime.combine(day, time.min, zone).astimezone(UTC).replace(tzinfo=None)

    start = midnight(days)
    prior = midnight(2 * days)
    companies = {e.id: e for e in session.scalars(select(Employer).where(visible_employer()))}
    watches = set(session.scalars(select(CompanyWatch.employer_id)))
    # Company news is usually less frequent than vacancy publication.
    events = developments(session, companies, midnight(30), now, environment)
    by_company: dict[int, list[dict]] = defaultdict(list)
    for event in events:
        if event["employer_id"]:
            by_company[event["employer_id"]].append(event)
    activity = posting_activity(session, prior, now, companies)
    rows = []
    for eid in activity.keys() | by_company.keys():
        item = company_row(
            companies[eid],
            activity.get(eid, []),
            by_company.get(eid, []),
            start,
            eid in watches,
            include_activity=include_activity,
        )
        if item:
            rows.append(item)
    rows.sort(key=lambda r: (-r["score"], -r["matches"], -r["recent"], r["company"], r["employer_id"]))
    return {
        "days": days,
        "timezone": timezone,
        "as_of_utc": now,
        "from_utc": start,
        "previous_utc": prior,
        "news_from_utc": midnight(30),
        "rows": rows,
        "announcements": events,
        "feeds": feed_status(session, environment),
        "local": environment == "local",
    }
