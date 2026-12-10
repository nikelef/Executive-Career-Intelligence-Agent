import asyncio
import logging
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from agents.local_evidence import extract_candidate, refresh
from app.career_discovery import DISCOVERY_ACTION, discover_career_pages
from app.config import CONFIG, Settings, SourceSpec, load_yaml
from app.db import utcnow
from app.mail import parse_email
from app.models import Application, ApplicationHistory, Match, ScheduledAction, SearchRun, Vacancy
from app.notifications import send
from app.orchestration import acquire, enqueue, heartbeat, interval, release, reverify, run_collection
from app.profile import get_profile
from app.ranking import GREECE_BASED
from app.registry import save_source
from app.reporting import generate, recent_active_vacancies
from app.vacancies import ingest, profile_match_filter

STATUSES = (
    "interested",
    "shortlisted",
    "applied",
    "recruiter_contacted",
    "interview_scheduled",
    "interview_completed",
    "offer_received",
    "rejected",
    "withdrawn",
    "closed",
)
LOG = logging.getLogger(__name__)


async def review_shortlist(engine: Engine, settings: Settings) -> dict[str, int]:
    if not settings.local_evidence_model:
        return {"reviewed": 0, "selected": 0, "abstained": 0, "cached": 0}
    owner = uuid4().hex
    lock = "local_role_evidence"
    if not acquire(engine, lock, owner):
        return {"reviewed": 0, "selected": 0, "abstained": 0, "cached": 0}
    pulse = asyncio.create_task(heartbeat(engine, lock, owner, asyncio.current_task()))
    try:
        with Session(engine) as session:
            candidates = [
                candidate
                for vacancy in session.scalars(
                    select(Vacancy)
                    .join(Match)
                    .where(
                        recent_active_vacancies(),
                        Vacancy.eligibility == GREECE_BASED,
                        profile_match_filter(),
                    )
                    .order_by(Vacancy.match_score.desc(), Vacancy.id)
                    .limit(settings.local_evidence_limit)
                )
                if (candidate := extract_candidate(vacancy))
            ]
        return await refresh(engine, settings, candidates)
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
        release(engine, lock, owner)


def record_application(session: Session, vacancy_id: int, state: str, notes: str) -> Application:
    if state not in STATUSES or len(notes) > 4000:
        raise ValueError("Invalid application status or notes")
    vacancy = session.get(Vacancy, vacancy_id)
    if not vacancy or vacancy.eligibility != GREECE_BASED:
        raise ValueError("Vacancy was not found")
    application = session.scalar(select(Application).filter_by(vacancy_id=vacancy_id))
    if application is None:
        application = Application(vacancy_id=vacancy_id, status=state)
        session.add(application)
    elif application.status == state and application.notes == notes:
        return application
    application.status = state
    application.notes = notes
    application.updated_at = utcnow()
    vacancy.application_status = state
    session.flush()
    session.add(ApplicationHistory(application_id=application.id, status=state, notes=notes))
    return application


def store_alerts(engine: Engine, messages: list[bytes]) -> tuple[int, int]:
    listings = [posting for message in messages for posting in parse_email(message)]
    owner = uuid4().hex
    if not acquire(engine, "collection", owner):
        raise ValueError("A collection is running. Retry after it completes.")
    try:
        with Session(engine) as session, session.begin():
            spec = SourceSpec(
                source_id="local-job-alerts",
                name="Authorised job-alert imports",
                category="indexed",
                collection_method="scoped mailbox or local EML",
                access_policy="manual",
            )
            save_source(session, spec, replace=False)
            profile = get_profile(session)
            return len(listings), sum(
                ingest(session, item, spec, profile)[1] == "new" for item in listings
            )
    finally:
        release(engine, "collection", owner)


def last_action(session: Session, action: str) -> datetime | None:
    checkpoint = session.get(ScheduledAction, action)
    return checkpoint.last_completed if checkpoint else None


async def alert_priority(engine: Engine, settings: Settings) -> None:
    if not settings.notification_enabled:
        return
    cutoff = utcnow() - timedelta(days=1)
    with Session(engine) as session:
        rows = [
            (job.id, job.company_name, job.title, job.application_url or job.source_url)
            for job in session.scalars(
                select(Vacancy)
                .join(Match)
                .where(
                    Vacancy.first_seen >= cutoff,
                    Vacancy.last_verified >= cutoff,
                    Vacancy.verification_status == "verified_active",
                    recent_active_vacancies(),
                    Vacancy.eligibility == GREECE_BASED,
                    Match.tier == "priority",
                    Match.gate == "eligible",
                    profile_match_filter(),
                )
            )
        ]
    for vacancy_id, company, title, url in rows:
        await asyncio.to_thread(
            send,
            engine,
            settings,
            f"priority:{vacancy_id}",
            "ECIA priority opportunity",
            f"{company} · {title}\n{url}",
        )


async def tick(engine: Engine, settings: Settings) -> None:
    owner = uuid4().hex
    if not acquire(engine, "scheduler", owner):
        return
    pulse = asyncio.create_task(heartbeat(engine, "scheduler", owner, asyncio.current_task()))
    try:
        with Session(engine) as session, session.begin():
            pending = session.scalar(
                select(SearchRun.id).where(SearchRun.status.in_(("running", "queued")))
            )
            last_search = last_action(session, "full_registry_search")
            now = utcnow()
            if pending is None and (
                last_search is None or last_search + interval("full_registry_search") <= now
            ):
                run = enqueue(session, full_registry=True, mode="daily_registry")
                if run.selected:
                    session.merge(ScheduledAction(name="full_registry_search", last_completed=now))
                else:
                    session.delete(run)
        run_id = await run_collection(engine, settings)
        with Session(engine) as session:
            previous_verification = last_action(session, "vacancy_reverification")
            previous_discovery = last_action(session, DISCOVERY_ACTION)
        if (
            run_id is not None
            or not previous_verification
            or previous_verification + interval("vacancy_reverification") <= utcnow()
        ):
            await reverify(engine, settings)
            with Session(engine) as session, session.begin():
                session.merge(ScheduledAction(name="vacancy_reverification", last_completed=utcnow()))
        if run_id is not None and settings.local_evidence_model:
            try:
                await review_shortlist(engine, settings)
            except (httpx.HTTPError, ValueError):
                LOG.warning("Local job evidence review was unavailable. Vacancy collection completed.")
        if not previous_discovery or previous_discovery + interval(DISCOVERY_ACTION) <= utcnow():
            await discover_career_pages(engine, settings)
        await alert_priority(engine, settings)
        zone = ZoneInfo(settings.timezone)
        local_now = datetime.now(zone)
        report_at = load_yaml(CONFIG / "schedules.yaml")["schedules"]["executive_report"]["time"]
        if local_now.strftime("%H:%M") < report_at:
            return
        with Session(engine) as session, session.begin():
            last_report = last_action(session, f"executive_report_{local_now.date()}")
            if last_report:
                return
            report = generate(session, settings.timezone, local_model=settings.local_evidence_model)
            report_day, markdown = report.day, report.markdown
            session.merge(
                ScheduledAction(name=f"executive_report_{local_now.date()}", last_completed=utcnow())
            )
        await asyncio.to_thread(
            send,
            engine,
            settings,
            f"daily-report:{report_day}",
            f"ECIA executive report · {report_day}",
            markdown,
        )
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
        release(engine, "scheduler", owner)


async def scheduler(engine: Engine, settings: Settings, once: bool) -> None:
    while True:
        try:
            await tick(engine, settings)
        except Exception as exc:
            if once:
                raise
            LOG.error("Scheduler cycle failed error_type=%s", type(exc).__name__)
        if once:
            return
        # Dashboard manual jobs are picked up in the same worker loop.
        await asyncio.sleep(15)
