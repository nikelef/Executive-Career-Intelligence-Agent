"""Publisher results from stored collection, vacancy and direct-check evidence."""

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Execution, Observation, Vacancy, Verification
from app.orchestration import NON_FAILURE_OUTCOMES, SUCCESS
from app.publisher_metrics import (
    discovery_counts,
    executive_routes,
    focus_sectors,
    publisher_points,
    publisher_sources,
    window_start,
)
from app.ranking import GREECE_BASED
from app.registry import is_direct_employer, is_operational
from app.vacancies import ARCHIVED_VACANCY_STATUSES


def percent(part: int, total: int) -> float | None:
    return round(100 * part / total, 2) if total else None


def publisher_performance(
    session: Session,
    days: int,
    timezone: str = "Europe/Athens",
    now: datetime | None = None,
    *,
    environment: str = "local",
) -> dict[str, Any]:
    if days not in {7, 30, 90}:
        raise ValueError("Choose 7, 30 or 90 days")
    now = now or utcnow()
    start = window_start(now, days, timezone)
    zone = ZoneInfo(timezone)
    start_day = start.replace(tzinfo=UTC).astimezone(zone).date()
    today = now.replace(tzinfo=UTC).astimezone(zone).date().isoformat()
    sources = publisher_sources(session)
    sectors = focus_sectors()
    stats = discovery_counts(session, sources, start, now)
    routes = executive_routes(session, sources, stats, now, environment)
    ranks = {sid: index for index, sid in enumerate(routes, 1)}
    durations: dict[str, list[float]] = defaultdict(list)
    latest = {}
    attempts = (
        select(
            Execution.source_id,
            Execution.outcome,
            Execution.started_at,
            Execution.finished_at,
            Execution.error,
            Execution.run_id,
        )
        .where(
            Execution.finished_at.between(start, now),
            Execution.outcome.not_in(NON_FAILURE_OUTCOMES - SUCCESS),
        )
        .order_by(Execution.finished_at, Execution.id)
    )
    for attempt in session.execute(attempts):
        sid = attempt.source_id
        if sid not in sources:
            continue
        latest[sid] = attempt
        stats[sid]["attempts"] += 1
        stats[sid]["completed"] += int(attempt.outcome in SUCCESS)
        if attempt.finished_at and attempt.finished_at >= attempt.started_at:
            durations[sid].append((attempt.finished_at - attempt.started_at).total_seconds())

    seen: dict[int, set[str]] = defaultdict(set)
    for vid, sid in session.execute(
        select(Observation.vacancy_id, Observation.source_id)
        .join(Vacancy, Vacancy.id == Observation.vacancy_id)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
            Vacancy.first_seen <= now,
            Observation.retrieved_at <= now,
            Observation.last_seen.between(start, now),
        )
        .distinct()
    ):
        if sid in sources:
            seen[vid].add(sid)
    for publishers in seen.values():
        for sid in publishers:
            stats[sid]["distinct"] += 1
            stats[sid]["shared"] += int(len(publishers) > 1)

    # Older checks did not store their publisher. Attribute only an exact surviving URL.
    checks = (
        select(
            Verification.vacancy_id,
            Verification.evidence["source_id"].as_string(),
            Verification.status,
            Verification.url,
            Vacancy.source_id,
            Vacancy.source_url,
        )
        .join(Vacancy, Vacancy.id == Verification.vacancy_id)
        .where(
            Verification.at.between(start, now),
            # Local expiry by deadline performs no direct request.
            Verification.evidence["closing_date"].as_string().is_(None),
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
        )
        .order_by(Verification.at, Verification.id)
    )
    outcomes = {}
    for vid, publisher, status, url, current_id, current_url in session.execute(checks):
        sid = publisher or (current_id if current_url == url else None)
        if sid in sources:
            outcomes[sid, vid] = status
    for (sid, _), status in outcomes.items():
        stats[sid]["checked"] += 1
        stats[sid]["verified"] += int(status == "verified_active")

    rows: list[dict[str, Any]] = []
    for sid, source in sources.items():
        if not source.enabled and sid not in stats:
            continue
        counts = stats[sid]
        points = publisher_points(counts, source.sector in sectors)
        run = latest.get(sid)
        seconds = durations[sid]
        rows.append(
            {
                "id": sid,
                "name": source.name,
                "review_score": round(sum(points.values()), 1),
                "executive_rank": ranks.get(sid),
                "executive": counts["executive"],
                "executive_top": counts["executive_top"],
                "strong_senior": counts["strong_senior"],
                "leadership_pct": percent(counts["executive"] + counts["strong_senior"], counts["new"]),
                "points": points,
                "exclusive": counts["distinct"] - counts["shared"],
                "market": source.settings.get("country"),
                "indexed": source.category == "indexed",
                "direct_employer": is_direct_employer(source),
                "sector": source.sector,
                "enabled": source.enabled,
                "operational": is_operational(source),
                **{
                    key: counts[key]
                    for key in (
                        "attempts",
                        "completed",
                        "distinct",
                        "shared",
                        "new",
                        "matches",
                        "strong",
                        "priority",
                        "checked",
                        "verified",
                    )
                },
                "reliability_pct": percent(counts["completed"], counts["attempts"]),
                "overlap_pct": percent(counts["shared"], counts["distinct"]),
                "verification_pct": percent(counts["verified"], counts["checked"]),
                "mean_seconds": round(sum(seconds) / len(seconds), 2) if seconds else None,
                "last_outcome": run.outcome if run else None,
                "last_run": run.run_id if run else None,
                "last_error": run.error if run else None,
                "last_finished_utc": run.finished_at if run else None,
                "retry_utc": source.circuit_until or source.next_due
                if not is_operational(source) and source.enabled
                else None,
            }
        )
    rows.sort(
        key=lambda r: (
            -r["review_score"],
            -r["matches"],
            -r["priority"],
            -r["strong"],
            -r["new"],
            r["name"],
            r["id"],
        )
    )
    operational = sum(is_operational(source) for source in sources.values())
    return {
        "days": days,
        "from_date": start_day.isoformat(),
        "to_date": today,
        "timezone": timezone,
        "as_of_utc": now,
        "focus_sectors": sorted(sectors),
        "executive_publishers": len(routes),
        "operational": operational,
        "enabled": sum(s.enabled for s in sources.values()),
        "distinct": len(seen),
        "rows": rows,
    }
