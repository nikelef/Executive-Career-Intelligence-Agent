"""Local reading list built from vacancy evidence. No ranking or lifecycle writes."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from rapidfuzz import fuzz
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.alert_import import linkedin_match
from app.db import utcnow
from app.models import (
    BriefCheckpoint,
    CompanyWatch,
    Employer,
    Match,
    Observation,
    Source,
    Vacancy,
    VacancyHistory,
    Verification,
)
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, normalize
from app.reporting import local_day, visible_employer
from app.source_websites import website_host
from app.vacancies import ARCHIVED_VACANCY_STATUSES, canonical, careernet_ad_id, profile_match_filter

EMAIL = "local-job-alerts"
MEANINGFUL_CHANGES = {
    "title",
    "location",
    "working_arrangement",
    "employment_type",
    "description",
    "mandatory_qualifications",
    "preferred_qualifications",
    "closing_at",
}


def watchlist(session: Session) -> dict[str, Any]:
    now = utcnow()
    counts = (
        select(
            Vacancy.employer_id.label("employer_id"),
            func.count().label("total"),
            func.max(Vacancy.first_seen).label("latest"),
        )
        .join(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.first_seen.between(now - timedelta(days=30), now),
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
            profile_match_filter(),
            Vacancy.source_id.not_in(excluded_source_ids()),
            Vacancy.source_id != EMAIL,
        )
        .group_by(Vacancy.employer_id)
        .subquery()
    )
    companies = []
    for employer, added, total, latest in session.execute(
        select(Employer, CompanyWatch.added_at, counts.c.total, counts.c.latest)
        .outerjoin(CompanyWatch, CompanyWatch.employer_id == Employer.id)
        .outerjoin(counts, counts.c.employer_id == Employer.id)
        .where(or_(visible_employer(), CompanyWatch.employer_id.is_not(None)))
        .order_by(Employer.name, Employer.id)
    ):
        companies.append(
            {
                "id": employer.id,
                "name": employer.name,
                "sector": employer.sector,
                "added_utc": added,
                "matches": total or 0,
                "latest_utc": latest,
            }
        )
    ranked = sorted(
        (r for r in companies if not r["added_utc"] and r["matches"]),
        key=lambda r: (-r["matches"], r["name"], r["id"]),
    )
    return {"companies": companies, "suggested": [r["id"] for r in ranked[:30]]}


def add_watches(session: Session, ids: set[int]) -> None:
    known = set(session.scalars(select(Employer.id).where(Employer.id.in_(ids), visible_employer())))
    if not ids or known != ids:
        raise ValueError("Select companies from the employer registry")
    present = set(
        session.scalars(select(CompanyWatch.employer_id).where(CompanyWatch.employer_id.in_(ids)))
    )
    session.add_all(CompanyWatch(employer_id=key) for key in sorted(ids - present))
    session.flush()


def remove_watch(session: Session, employer_id: int) -> None:
    session.execute(delete(CompanyWatch).where(CompanyWatch.employer_id == employer_id))


def acknowledge(session: Session, through: datetime) -> datetime:
    if through.tzinfo:
        through = through.astimezone(UTC).replace(tzinfo=None)
    if through > utcnow():
        raise ValueError("The reading position cannot be in the future")
    if session.get(BriefCheckpoint, 1) is None:
        session.add(BriefCheckpoint(id=1, reviewed_through=through))
        session.flush()
    else:
        session.execute(
            update(BriefCheckpoint)
            .where(BriefCheckpoint.id == 1, BriefCheckpoint.reviewed_through < through)
            .values(reviewed_through=through)
        )
    return (
        session.scalar(select(BriefCheckpoint.reviewed_through).where(BriefCheckpoint.id == 1))
        or through
    )


def link(url: str | None) -> str | None:
    return url if url and website_host(url) else None


def group_reason(a: Vacancy, b: Vacancy) -> str | None:
    """Conservative display grouping only. Never merge underlying applications or job IDs."""
    if (
        a.employer_id != b.employer_id
        or not a.normalized_title
        or a.normalized_title != b.normalized_title
    ):
        return None
    if a.source_id == b.source_id:
        return None
    if (
        a.employment_type
        and b.employment_type
        and normalize(a.employment_type) != normalize(b.employment_type)
    ):
        return None
    city = normalize(a.location or "")
    other = normalize(b.location or "")
    if city and other and city != other:
        return None
    # A generic application form alone cannot connect two separate vacancies.
    left = canonical(a.source_url)
    right = canonical(b.source_url)
    if (
        left == right
        or (a.application_url and canonical(a.application_url) == right)
        or (b.application_url and canonical(b.application_url) == left)
    ):
        return "Same listing URL"
    if (ad := careernet_ad_id(left)) and (other_ad := careernet_ad_id(right)) and ad != other_ad:
        return None
    if (
        a.requisition_id
        and b.requisition_id
        and a.requisition_id != b.requisition_id
        and website_host(left)
        and website_host(left) == website_host(right)
    ):
        return None
    if not city or not other or city in {"greece", "gr", "ελλαδα", "remote"}:
        return None
    published_a = a.published_at or a.first_seen
    published_b = b.published_at or b.first_seen
    if abs(published_a - published_b) > timedelta(days=14):
        return None
    if EMAIL in (a.source_id, b.source_id):
        return "Possible email copy"
    if min(len(a.description), len(b.description)) >= 160 and (
        a.description_hash == b.description_hash
        or fuzz.ratio(normalize(a.description), normalize(b.description), score_cutoff=95) >= 95
    ):
        return "Matching employer, role, location and description"
    return None


def group_jobs(jobs: list[Vacancy]) -> list[list[Vacancy]]:
    """Only group mutually matching public listings. Alerts cannot join two public groups."""
    by_title: dict[tuple[int, str], list[Vacancy]] = defaultdict(list)
    for job in sorted(jobs, key=lambda v: v.id):
        by_title[job.employer_id, job.normalized_title].append(job)
    result = []
    for batch in by_title.values():
        public = [j for j in batch if j.source_id != EMAIL]
        # Equal sets require every member to match every other member, and no
        # outside candidate to compete for any of them, regardless of arrival order.
        peers = {j: {j} for j in public}
        for i, job in enumerate(public):
            for other in public[:i]:
                if group_reason(job, other):
                    peers[job].add(other)
                    peers[other].add(job)
        groups: list[list[Vacancy]] = []
        seen: set[Vacancy] = set()
        for job in public:
            if job in seen:
                continue
            related = peers[job]
            group = (
                sorted(related, key=lambda j: j.id)
                if all(peers[j] == related for j in related)
                else [job]
            )
            groups.append(group)
            seen.update(group)
        copies: dict[int, list[Vacancy]] = defaultdict(list)
        for alert in (j for j in batch if j.source_id == EMAIL):
            matches = [i for i, group in enumerate(groups) if all(group_reason(alert, j) for j in group)]
            if len(matches) == 1:
                copies[matches[0]].append(alert)
            else:
                result.append([alert])
        for i, group in enumerate(groups):
            if len(copies[i]) == 1:
                group.extend(copies[i])
            else:
                result.extend([item] for item in copies[i])
            result.append(group)
    return result


def evidence_by_job(session: Session, ids: list[int]) -> dict[int, list[dict]]:
    """Keep distinct publication URLs. Revisions and repeated sightings do not add copies."""
    seen: dict[int, dict[tuple[str, str], dict]] = defaultdict(dict)
    for job_id, sid, name, url, first, last in session.execute(
        select(
            Observation.vacancy_id,
            Observation.source_id,
            Source.name,
            Observation.evidence["url"].as_string(),
            Observation.retrieved_at,
            Observation.last_seen,
        )
        .join(Source, Source.id == Observation.source_id)
        .where(Observation.vacancy_id.in_(ids), Observation.source_id.not_in(excluded_source_ids()))
        .order_by(Observation.retrieved_at, Observation.id)
    ):
        if not isinstance(url, str) or not link(url):
            continue
        key = (sid, canonical(url))
        entry = seen[job_id].setdefault(
            key,
            {
                "id": job_id,
                "publisher": name,
                "source_id": sid,
                "url": url,
                "first_utc": first,
                "last_utc": last,
                "email": sid == EMAIL,
            },
        )
        entry["last_utc"] = max(last, entry["last_utc"])
    return {k: list(values.values()) for k, values in seen.items()}


def vacancy_links(
    session: Session, jobs: list[Vacancy], evidence: dict[int, list[dict]] | None = None
) -> list[dict]:
    if evidence is None:
        evidence = evidence_by_job(session, [job.id for job in jobs])
    result = []
    for job in jobs:
        items = evidence.get(job.id, [])
        if link(job.source_url) and not any(
            i["source_id"] == job.source_id and canonical(i["url"]) == canonical(job.source_url)
            for i in items
        ):
            source = session.get(Source, job.source_id)
            items = [
                {
                    "id": job.id,
                    "publisher": source.name if source else job.source_id,
                    "source_id": job.source_id,
                    "url": job.source_url,
                    "first_utc": job.first_seen,
                    "last_utc": job.last_seen,
                    "email": job.source_id == EMAIL,
                },
                *items,
            ]
        for item in items:
            preferred = item["source_id"] == job.source_id and canonical(item["url"]) == canonical(
                job.source_url
            )
            result.append(
                {
                    **item,
                    "verification": job.verification_status if preferred and not item["email"] else None,
                    "preferred": preferred and job.id == jobs[0].id,
                }
            )
    return sorted(result, key=lambda r: (not r["preferred"], r["email"], r["publisher"], r["url"]))


def _in_scope(now: datetime):
    public = and_(Vacancy.source_id != EMAIL, Vacancy.source_id.not_in(excluded_source_ids()))
    return and_(
        Vacancy.eligibility == GREECE_BASED,
        Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
        Vacancy.first_seen <= now,
        or_(Vacancy.published_at.is_(None), Vacancy.published_at <= now),
        or_(public, linkedin_match()),
    )


def related_sources(session: Session, job: Vacancy) -> list[dict]:
    """The same publication trail is available outside the daily brief."""
    if job.status in ARCHIVED_VACANCY_STATUSES or job.source_id in excluded_source_ids():
        return []
    query = (
        select(Vacancy)
        .outerjoin(Match)
        .where(
            _in_scope(utcnow()),
            Vacancy.employer_id == job.employer_id,
            Vacancy.normalized_title == job.normalized_title,
            Vacancy.status == job.status,
        )
    )
    group = next((group for group in group_jobs(list(session.scalars(query))) if job in group), [job])
    return vacancy_links(session, [job, *[j for j in group if j.id != job.id]])


def daily_brief(
    session: Session,
    window: str = "unread",
    timezone: str = "Europe/Athens",
    now: datetime | None = None,
) -> dict:
    now = now or utcnow()
    start, _, today = local_day(timezone, now)
    checkpoint = session.get(BriefCheckpoint, 1)
    previous = checkpoint.reviewed_through if checkpoint else None
    if window == "unread":
        start = previous or now - timedelta(hours=72)
    elif window == "week":
        first_day = datetime.fromisoformat(today) - timedelta(days=6)
        start = first_day.replace(tzinfo=ZoneInfo(timezone)).astimezone(UTC).replace(tzinfo=None)
    elif window != "today":
        raise ValueError("Choose unread, today or week")

    def in_window(t):
        return bool(t and t <= now and (t > start if window == "unread" and previous else t >= start))

    watched = set(session.scalars(select(CompanyWatch.employer_id)))
    matches = {}
    jobs = []
    for job, relevant, tier in session.execute(
        select(Vacancy, profile_match_filter(), Match.tier)
        .outerjoin(Match)
        .where(_in_scope(now), or_(profile_match_filter(), Vacancy.employer_id.in_(watched)))
    ):
        jobs.append(job)
        if relevant:
            matches[job.id] = tier
    ids = [j.id for j in jobs]
    events: dict[int, list[tuple[datetime, str]]] = defaultdict(list)
    reposts: dict[int, int] = defaultdict(int)
    for vid, t, event, changes in session.execute(
        select(
            VacancyHistory.vacancy_id, VacancyHistory.at, VacancyHistory.event, VacancyHistory.changes
        ).where(
            VacancyHistory.vacancy_id.in_(ids),
            VacancyHistory.at <= now,
            or_(
                VacancyHistory.event == "reposted",
                and_(
                    VacancyHistory.at >= start,
                    VacancyHistory.event.in_(("updated", "reopened", "expired", "withdrawn")),
                ),
            ),
        )
    ):
        if event == "reposted":
            reposts[vid] += 1
        if not in_window(t):
            continue
        if event == "updated":
            if not MEANINGFUL_CHANGES.intersection(changes):
                continue
            if "closing_at" in changes:
                event = "deadline changed"
        events[vid].append((t, event))
    for vid, first in session.execute(
        select(Verification.vacancy_id, func.min(Verification.at))
        .where(Verification.vacancy_id.in_(ids), Verification.status == "verified_active")
        .group_by(Verification.vacancy_id)
    ):
        if in_window(first):
            events[vid].append((first, "first verified"))

    evidence = evidence_by_job(session, ids)
    items: list[dict[str, Any]] = []
    for group in group_jobs(jobs):
        # A closed copy cannot override a current employer listing.
        group.sort(
            key=lambda j: (
                j.status != "active" or bool(j.closing_at and j.closing_at < now),
                j.source_id == EMAIL,
                j.verification_status != "verified_active",
                j.id not in matches,
                -(j.match_score or 0),
                j.id,
            )
        )
        primary = group[0]
        active = primary.status == "active" and (not primary.closing_at or primary.closing_at >= now)
        deadline = primary.closing_at
        soon = bool(active and deadline and deadline <= now + timedelta(hours=72))
        first_seen = min(j.first_seen for j in group)
        updates = []
        is_new = in_window(first_seen)
        if is_new and active:
            updates.append((first_seen, "new"))
        if active:
            for j in group:
                for t, event in events[j.id]:
                    if event in ("expired", "withdrawn"):
                        continue
                    if event == "first verified" and (
                        j != primary or primary.verification_status != "verified_active"
                    ):
                        continue
                    updates.append((t, event))
            dates: dict[str, datetime] = {}
            for job in group:
                # The same advertisement may be found via a parent board and a filtered
                # account. A second search route alone does not make this a new listing.
                if not evidence.get(job.id) and link(job.source_url):
                    address = canonical(job.source_url)
                    dates[address] = min(dates.get(address, now), job.first_seen)
                for item in evidence.get(job.id, []):
                    address = canonical(item["url"])
                    dates[address] = min(dates.get(address, now), item["first_utc"])
            if not is_new and len(dates) > 1 and in_window(max(dates.values())):
                updates.append((max(dates.values()), "another listing"))
        else:
            for j in group:
                updates.extend((t, k) for t, k in events[j.id] if k in ("withdrawn", "expired"))
            if deadline and in_window(deadline):
                updates.append((deadline, "expired"))
        if not updates and not soon:
            continue
        links = vacancy_links(session, group, evidence)
        reasons = sorted({reason for _, reason in updates})
        similar = any(group_reason(primary, x) == "Possible email copy" for x in group[1:])
        items.append(
            {
                "id": primary.id,
                "employer_id": primary.employer_id,
                "company": primary.company_name,
                "position": primary.title,
                "location": primary.location,
                "verification": primary.verification_status,
                "url": link(primary.source_url),
                "score": primary.match_score,
                "tier": matches.get(primary.id),
                "profile_match": primary.id in matches,
                "watched": primary.employer_id in watched,
                "email": primary.source_id == EMAIL,
                "active": bool(active),
                "closing_utc": deadline,
                "due_soon": soon,
                "first_seen_utc": first_seen,
                "published_utc": primary.published_at,
                "changed_utc": max((t for t, _ in updates), default=None),
                "events": reasons,
                "reposts": sum(reposts[j.id] for j in group),
                "links": links,
                "possible_email_copy": similar,
                "vacancy_ids": [j.id for j in group],
            }
        )
    items.sort(
        key=lambda item: (
            not item["active"],
            not item["due_soon"],
            not item["watched"],
            not item["profile_match"],
            -(item["score"] or 0),
            -(item["changed_utc"] or datetime.min).toordinal(),
            item["id"],
        )
    )
    return {
        "as_of_utc": now,
        "window": window,
        "from_utc": start,
        "date": today,
        "timezone": timezone,
        "last_review_utc": previous,
        "watch_count": len(watched),
        "rows": items,
    }
