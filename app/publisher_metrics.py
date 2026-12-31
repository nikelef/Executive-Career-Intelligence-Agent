"""Common definitions for coverage goals and first-discovery credit."""

from collections import Counter, defaultdict
from datetime import UTC, datetime, time, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import CONFIG, load_yaml
from app.models import (
    Match,
    Observation,
    OnboardingAttempt,
    Source,
    SourceOnboarding,
    SourcePolicy,
    Vacancy,
)
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, is_operational, is_vacancy_publisher
from app.source_websites import website_host
from app.vacancies import ARCHIVED_VACANCY_STATUSES, json_digest, profile_match_filter

GLOBAL_GOAL = 60
GREECE_GOAL = 90
EXECUTIVE_DAYS = 30


def goal(registered: int, operational: int, enabled: int, percent: int) -> dict[str, int]:
    target = (registered * percent + 99) // 100
    return dict(
        percent=percent,
        target=target,
        remaining=max(0, target - operational),
        minimum_new=max(0, target - enabled),
    )


def registrations_needed(registered: int, operational: int, percent: int) -> int:
    """Best case if every additional success also increases the registry size."""
    if not 0 < percent < 100:
        raise ValueError("A registration target must be between 0 and 100 percent")
    deficit = max(0, registered * percent - 100 * operational)
    return (deficit + 99 - percent) // (100 - percent)


def focus_sectors() -> set[str]:
    return set(load_yaml(CONFIG / "settings.yaml")["discovery"]["publisher_focus_sectors"])


def window_start(now: datetime, days: int, timezone: str) -> datetime:
    zone = ZoneInfo(timezone)
    day = now.replace(tzinfo=UTC).astimezone(zone).date() - timedelta(days=days - 1)
    return datetime.combine(day, time.min, zone).astimezone(UTC).replace(tzinfo=None)


def publisher_sources(session: Session, registry: list[Source] | None = None) -> dict[str, Source]:
    candidates = (
        registry
        if registry is not None
        else session.scalars(select(Source).where(Source.id.not_in(excluded_source_ids())))
    )
    return {s.id: s for s in candidates if is_vacancy_publisher(s) and s.id != "local-job-alerts"}


def discovery_counts(
    session: Session, sources: dict[str, Source], start: datetime, now: datetime
) -> dict[str, Counter]:
    # Only vacancies first seen during the window can contribute. Consider their ENTIRE
    # observation history so a later copy or edit cannot claim first discovery.
    counts: dict[str, Counter] = defaultdict(Counter)
    first: set[int] = set()
    for vid, sid, retrieved, relevant, tier, gate, seniority in session.execute(
        select(
            Observation.vacancy_id,
            Observation.source_id,
            Observation.retrieved_at,
            profile_match_filter(),
            Match.tier,
            Match.gate,
            Vacancy.seniority,
        )
        .join(Vacancy, Vacancy.id == Observation.vacancy_id)
        .outerjoin(Match, Match.vacancy_id == Vacancy.id)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
            Vacancy.first_seen.between(start, now),
            Observation.retrieved_at <= now,
        )
        .order_by(Observation.retrieved_at, Observation.id)
    ):
        if sid not in sources or vid in first:
            continue
        first.add(vid)
        if retrieved < start:
            continue
        counts[sid]["new"] += 1
        if relevant:
            counts[sid]["matches"] += 1
            if tier in ("priority", "strong"):
                counts[sid][tier] += 1
            if gate == "eligible":
                if seniority == "executive":
                    counts[sid]["executive"] += 1
                    if tier in ("priority", "strong"):
                        counts[sid]["executive_top"] += 1
                elif seniority == "senior" and tier in ("priority", "strong"):
                    counts[sid]["strong_senior"] += 1
    return counts


def executive_route(
    source: Source, policy: SourcePolicy | None, now: datetime, environment: str
) -> str | None:
    """Bind a focused search to the approved route that earned its place."""
    config = source.settings
    url = config.get("career_url")
    if (
        not is_operational(source)
        or not is_vacancy_publisher(source)
        or source.id == "local-job-alerts"
        or source.id in excluded_source_ids()
        or not policy
        or not policy.reviewed_at
        or policy.access != "approved_public"
        or config.get("access_policy") != policy.access
        or config.get("source_id") != source.id
        or config.get("allowed_hosts") != policy.allowed_hosts
        or config.get("collection_method") in {None, "", "manual"}
        or config.get("requires_authentication")
        or config.get("requires_subscription")
        or (environment != "local" and config.get("options", {}).get("local_only"))
        or (source.circuit_until and source.circuit_until > now)
        or not url
        or not website_host(url)
        or urlsplit(url).hostname not in policy.allowed_hosts
    ):
        return None
    return json_digest([config, policy.reviewed_at])


def executive_routes(
    session: Session,
    sources: dict[str, Source],
    counts: dict[str, Counter],
    now: datetime,
    environment: str,
) -> dict[str, str]:
    """Rank by eligible first discoveries. Raw listing volume earns no priority."""
    candidates = [sid for sid, row in counts.items() if row["executive"] or row["strong_senior"]]
    if not candidates:
        return {}
    policies = {
        p.source_id: p
        for p in session.scalars(select(SourcePolicy).where(SourcePolicy.source_id.in_(candidates)))
    }

    def order(sid: str):
        row = counts[sid]
        return (
            -row["executive_top"],
            -row["executive"],
            -row["strong_senior"],
            -(row["executive"] + row["strong_senior"]) / row["new"],
            sources[sid].name.casefold(),
            sid,
        )

    return {
        sid: route
        for sid in sorted(candidates, key=order)
        if (route := executive_route(sources[sid], policies.get(sid), now, environment))
    }


def executive_search_order(
    session: Session, days: int, timezone: str, now: datetime, environment: str
) -> dict[str, str]:
    sources = publisher_sources(session)
    stats = discovery_counts(session, sources, window_start(now, days, timezone), now)
    return executive_routes(session, sources, stats, now, environment)


def weekly_publishers(
    session: Session, timezone: str, now: datetime, *, registry: list[Source] | None = None
) -> dict:
    start = window_start(now, 7, timezone)
    sources = publisher_sources(session, registry)
    rows = discovery_counts(session, sources, start, now)
    reviewed = {
        sid
        for sid in session.scalars(
            select(OnboardingAttempt.source_id).where(
                OnboardingAttempt.phase.in_(("site_review", "homepage")),
                OnboardingAttempt.outcome != "skipped",
                OnboardingAttempt.checked_at.between(start, now),
            )
        )
        if sid in sources
    }
    activated = [
        sources[sid]
        for sid in session.scalars(
            select(SourceOnboarding.source_id).where(SourceOnboarding.activated_at.between(start, now))
        )
        if sid in sources
    ]
    return {
        "from_utc": start,
        "as_of_utc": now,
        "website_checks": len(reviewed),
        "activated": len(activated),
        "activated_operational": sum(is_operational(src) for src in activated),
        "publishers": sum(r["matches"] > 0 for r in rows.values()),
        **{k: sum(r[k] for r in rows.values()) for k in ("new", "matches", "strong", "priority")},
    }


def publisher_points(counts: Counter, focus: bool) -> dict[str, float]:
    """A review order, independent of the vacancy score and of collection permission."""
    exclusive = counts["distinct"] - counts["shared"]
    return {
        "Profile matches": min(30, 6 * counts["matches"]),
        "Strong and Priority": min(25, 10 * counts["strong"] + 15 * counts["priority"]),
        "Exclusive listings": min(15, 3 * exclusive),
        "Verified active": min(10, 5 * counts["verified"]),
        "Reliability": round(10 * counts["completed"] / max(3, counts["attempts"]), 1),
        "Focus sector": 10 if focus else 0,
    }
