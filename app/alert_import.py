"""Local mail imports run under the same collection lease as web collection."""

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import Engine, and_, func, or_, select
from sqlalchemy.orm import Session

from agents.local_fit import cv_evidence
from app.config import UNDATED_WINDOW_DAYS, Settings, SourceSpec
from app.db import utcnow
from app.mail import yahoo_search_batch
from app.models import Match, Observation, SearchRun, Vacancy, VacancyHistory
from app.profile import get_profile
from app.ranking import GREECE_BASED, geography, rank
from app.registry import save_source
from app.vacancies import digest, ingest, json_digest, profile_match_filter
from collectors.base_collector import Posting

LOG = logging.getLogger(__name__)


def linkedin_alert_date(*, for_window: bool = False):
    """Earliest UTC email timestamp, also available on previously imported leads."""
    data = Observation.evidence["evidence"]
    sent = data["alert_date"].as_string()
    value = func.coalesce(data["window_start"].as_string(), sent) if for_window else sent
    return (
        select(func.min(value))
        .where(
            Observation.vacancy_id == Vacancy.id,
            Observation.source_id == "local-job-alerts",
        )
        .correlate(Vacancy)
        .scalar_subquery()
    )


def linkedin_fresh():
    now = utcnow()
    cutoff = now - timedelta(days=UNDATED_WINDOW_DAYS)
    # Alert dates are stored as UTC ISO strings. A missing date (e.g. pasted
    # text) falls back to first discovery. A later import cannot reset the clock.
    return and_(
        Vacancy.first_seen > cutoff,
        Vacancy.first_seen <= now,
        or_(Vacancy.published_at.is_(None), Vacancy.published_at > cutoff),
        func.coalesce(linkedin_alert_date(for_window=True), now.isoformat()) > cutoff.isoformat(),
    )


def linkedin_match(*, recent: bool = True):
    """Keep email leads distinct from live publisher evidence."""
    now = utcnow()
    clauses = [
        Vacancy.source_id == "local-job-alerts",
        Vacancy.requisition_id.startswith("linkedin:"),
        Vacancy.eligibility == GREECE_BASED,
        Vacancy.status == "active",
        Vacancy.verification_status == "indexed_only",
        or_(Vacancy.application_status.is_(None), Vacancy.application_status != "closed"),
        Match.gate == "eligible",
        profile_match_filter(),
        or_(Vacancy.closing_at.is_(None), Vacancy.closing_at >= now),
    ]
    if recent:
        clauses.append(linkedin_fresh())
    return and_(*clauses)


def close_linkedin_lead(session: Session, job: Vacancy, reason: str) -> None:
    """Retain the original job ID for deduplication. Never claim a live verification."""
    if job.status != "active" or job.source_id != "local-job-alerts":
        return
    job.status = "withdrawn"
    job.updated_at = utcnow()
    session.add(
        VacancyHistory(
            vacancy_id=job.id,
            event="linkedin_closed",
            changes={"status": {"before": "active", "after": "withdrawn"}, "reason": reason},
        )
    )


def _repeat_alert(session: Session, job: Vacancy, item: Posting) -> None:
    """Keep earlier or more restrictive evidence without re-ingesting a closed vacancy."""
    if job.status != "active" or job.verification_status != "indexed_only":
        return
    if item.evidence.get("applications_closed"):
        close_linkedin_lead(session, job, "alert_reported_closed")
    start = item.evidence.get("window_start") or item.evidence.get("alert_date")
    if not start or start >= job.first_seen.isoformat():
        return
    previous = session.scalar(
        select(linkedin_alert_date(for_window=True)).select_from(Vacancy).where(Vacancy.id == job.id)
    )
    if previous and previous <= start:
        return
    payload = item.model_dump(mode="json")
    session.add(
        Observation(
            vacancy_id=job.id,
            source_id=job.source_id,
            identity=digest(item.requisition or item.url),
            payload_hash=json_digest(payload),
            evidence=payload,
        )
    )


def save_listings(session: Session, listings: list[Posting]) -> dict[str, int]:
    result = dict(parsed=len(listings), new=0, repeated=0, outside_greece=0, outside_focus=0)
    if not listings:
        return result
    spec = SourceSpec(
        source_id="local-job-alerts",
        name="Authorised job-alert imports",
        category="indexed",
        collection_method="scoped mailbox or local EML",
        access_policy="manual",
    )
    save_source(session, spec, replace=False)
    profile = get_profile(session)
    imported = {
        key: job_id
        for key, job_id in session.execute(
            select(Vacancy.requisition_id, Vacancy.id).where(
                Vacancy.source_id == spec.source_id,
                Vacancy.requisition_id.in_([item.requisition for item in listings if item.requisition]),
            )
        )
    }
    added: list[int] = []
    for item in listings:
        if item.evidence.get("provider") == "linkedin":
            eligibility, _ = geography(item)
            if eligibility != GREECE_BASED:
                result["outside_greece"] += 1
                continue
            if item.requisition in imported:
                existing = session.get(Vacancy, imported[item.requisition])
                if existing:
                    _repeat_alert(session, existing, item)
                result["repeated"] += 1
                continue
            match = rank(item, eligibility, {}, profile)
            if match.gate != "eligible" or not match.criteria["profile_relevant"]:
                result["outside_focus"] += 1
                continue
        job, event = ingest(session, item, spec, profile)
        if (
            job
            and item.evidence.get("provider") == "linkedin"
            and job.source_id == spec.source_id
            and job.requisition_id == item.requisition
        ):
            imported[item.requisition] = job.id
            if item.evidence.get("applications_closed"):
                close_linkedin_lead(session, job, "alert_reported_closed")
            if event == "new":
                added.append(job.id)
        result[event if event in {"new", "outside_greece"} else "repeated"] += 1
    if added:
        for active, fresh in session.execute(
            select(Vacancy.status == "active", linkedin_fresh()).where(Vacancy.id.in_(added))
        ):
            if not (active and fresh):
                bucket = "older" if active else "closed"
                result[bucket] = result.get(bucket, 0) + 1
                result["new"] -= 1
    return result


async def import_search_alerts(engine: Engine, settings: Settings, run_id: int) -> None:
    """Called once per search, with the collection lease held but no open transaction."""
    try:
        with Session(engine) as session:
            previous = session.scalar(
                select(SearchRun.scope)
                .where(SearchRun.scope["_linkedin_cursor"]["uid"].as_integer().is_not(None))
                .order_by(SearchRun.id.desc())
                .limit(1)
            )
        cursor = (previous or {}).get("_linkedin_cursor", {})
        batch = await asyncio.to_thread(yahoo_search_batch, settings, cursor)
        with Session(engine) as session, session.begin():
            run = session.get(SearchRun, run_id)
            if not run or run.cancel_requested or run.status != "running":
                return
            counts = save_listings(session, batch.listings)
            leads = session.scalars(select(Vacancy).join(Match).where(linkedin_match(recent=True))).all()
            evidence = cv_evidence(session, leads)
            run.scope = {
                **run.scope,
                "_linkedin_cursor": batch.cursor,
                "linkedin": {
                    **counts,
                    "status": "completed",
                    "checked_utc": utcnow().isoformat(),
                    "messages": batch.messages,
                    "empty_files": batch.empty_files,
                    "skipped": batch.skipped,
                    "pending": batch.pending,
                    "recent": len(leads),
                    "cv_checked": sum(item["status"] == "read" for item in evidence.values()),
                    "cv_work": sum(bool(item["work"]) for item in evidence.values()),
                },
            }
    except Exception as exc:
        # Never pass IMAP responses, mail contents, credentials or paths to the UI or logs.
        LOG.warning("LinkedIn alert import failed for search %d (%s)", run_id, type(exc).__name__)
        with Session(engine) as session, session.begin():
            run = session.get(SearchRun, run_id)
            if run and not run.cancel_requested:
                run.scope = {
                    **run.scope,
                    "linkedin": {"status": "failed", "checked_utc": utcnow().isoformat()},
                }
