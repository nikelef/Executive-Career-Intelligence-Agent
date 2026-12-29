"""Announcement evidence and refresh access. No vacancy collection routes are granted here."""

from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import SourceSpec
from app.db import utcnow
from app.intelligence import EVENTS
from app.models import Employer, Execution, Intelligence, Source, SourcePolicy
from app.registry import excluded_source_ids, is_operational, save_source
from app.reporting import visible_employer
from app.source_websites import website_host
from app.vacancies import canonical, json_digest

CATEGORY = "sector_recruitment_signals"
MANUAL = "local-radar-announcements"
CHANNELS = (
    "Company press release",
    "Business news",
    "Exchange notice",
    "Diavgeia / procurement",
    "EU funding",
    "Industry news",
)
SECTORS = ("maritime", "aerospace", "energy", "industrial", "general")


def feed_status(session: Session, environment: str) -> list[dict]:
    result = []
    feeds = session.execute(
        select(Source, SourcePolicy)
        .outerjoin(SourcePolicy, Source.id == SourcePolicy.source_id)
        .where(
            Source.adapter == "news_rss",
            Source.category == CATEGORY,
            Source.id.not_in(excluded_source_ids()),
        )
        .order_by(Source.name)
    )
    for source, policy in feeds:
        cfg = source.settings
        url = cfg.get("career_url") or ""
        allowed = bool(
            source.enabled
            and policy
            and policy.reviewed_at
            and policy.access == cfg.get("access_policy") == "approved_public"
            and cfg.get("adapter") == "news_rss"
            and cfg.get("source_id") == source.id
            and cfg.get("collection_method") not in {None, "", "manual"}
            and website_host(url)
            and urlsplit(url).hostname in policy.allowed_hosts
            and not cfg.get("requires_authentication")
            and not cfg.get("requires_subscription")
            and (environment == "local" or not cfg.get("options", {}).get("local_only"))
        )
        latest = session.scalar(
            select(Execution)
            .where(Execution.source_id == source.id, Execution.outcome != "not_attempted")
            .order_by(Execution.id.desc())
            .limit(1)
        )
        stats = latest.stats if latest else {}
        result.append(
            {
                "id": source.id,
                "name": source.name,
                "allowed": allowed,
                "operational": allowed and is_operational(source),
                "latest_run": latest.run_id if latest else None,
                "outcome": latest.outcome if latest else None,
                "checked_utc": latest.finished_at if latest else None,
                "items": stats.get("feed_entries"),
                "added": stats.get("intelligence_or_discovery_items"),
                "retry_utc": source.circuit_until,
                "ready": allowed and (not source.circuit_until or source.circuit_until <= utcnow()),
            }
        )
    return result


def add_announcement(
    session: Session,
    *,
    employer_id: int,
    headline: str,
    url: str,
    channel: str,
    sector: str,
    event: str,
    published: date,
    timezone: str,
) -> Intelligence:
    """Save a public citation explicitly reviewed by the operator. Never visit its URL."""
    company = session.scalar(select(Employer).where(Employer.id == employer_id, visible_employer()))
    if not company or channel not in CHANNELS or sector not in SECTORS or event not in EVENTS:
        raise ValueError("Select an employer, source type, sector and event from the available options.")
    headline = " ".join(headline.split())
    if not 5 <= len(headline) <= 500 or not website_host(url) or len(url) > 2048:
        raise ValueError("Enter a headline and a public article URL without credentials.")
    now = utcnow()
    zone = ZoneInfo(timezone)
    today = now.replace(tzinfo=UTC).astimezone(zone).date()
    if not today - timedelta(days=29) <= published <= today:
        raise ValueError("Choose a publication date in the past 30 days.")
    timestamp = datetime.combine(published, time.min, zone).astimezone(UTC).replace(tzinfo=None)
    key = json_digest([MANUAL, canonical(url)])
    if session.scalar(select(Intelligence.id).where(Intelligence.key == key)):
        raise ValueError("This citation has already been saved.")
    urls = session.scalars(
        select(Intelligence.source_url)
        .join(Source)
        .where(
            Source.enabled.is_(True),
            Source.category == CATEGORY,
            Source.id.not_in(excluded_source_ids()),
            Intelligence.published_at >= now - timedelta(days=30),
        )
    )
    if any(website_host(other) and canonical(other) == canonical(url) for other in urls):
        raise ValueError(
            "This URL is already in the announcement feeds. Review its company link instead."
        )
    if not session.get(Source, MANUAL):
        save_source(
            session,
            SourceSpec(
                source_id=MANUAL,
                name="Operator-supplied public announcements",
                category=CATEGORY,
                access_policy="manual",
                options={"local_only": True},
                notes="Local reading only. No route for automated collection.",
            ),
        )
    record = Intelligence(
        key=key,
        source_id=MANUAL,
        employer_id=company.id,
        event_type=event,
        published_at=timestamp,
        source_url=url,
        facts={
            "headline": headline,
            "company": company.name,
            "industry": sector,
            "channel": channel,
            "publication_date": published.isoformat(),
            "date_only": True,
        },
        inference={"confidence": "Operator citation, unverified", "potential_future_roles": []},
    )
    session.add(record)
    session.flush()
    return record
