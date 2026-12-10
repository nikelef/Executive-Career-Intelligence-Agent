import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import cast
from uuid import uuid4

from sqlalchemy import Engine, and_, case, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import RECENT_VACANCY_DAYS, Settings, SourceSpec
from app.db import utcnow
from app.intelligence import ingest_item
from app.models import (
    Employer,
    Execution,
    Lease,
    Match,
    SearchRun,
    Source,
    SourceOnboarding,
    SourcePolicy,
    Vacancy,
)
from app.profile import get_profile
from app.ranking import GREECE_BASED
from app.registry import employer_for, interval
from app.vacancies import ingest, profile_match_filter
from app.verification import apply_verification, check
from collectors.http import CollectionError, PublicHTTP
from collectors.registry import ADAPTERS

LOG = logging.getLogger(__name__)
SUCCESS = {"successful_with_vacancies", "successful_with_no_vacancies"}
LEASE_MINUTES = 5


def whole_registry_filter():
    scope = SearchRun.scope
    return and_(
        scope["full_registry"].as_boolean().is_(True),
        scope["source_id"].as_string().is_(None),
        scope["sector"].as_string().is_(None),
        scope["due_only"].as_boolean().is_(False),
        scope["retry_run"].as_integer().is_(None),
    )


def source_spec(session: Session, source: Source) -> SourceSpec:
    policy = session.get(SourcePolicy, source.id)
    data = dict(source.settings)
    if policy:
        data.update(access_policy=policy.access, allowed_hosts=policy.allowed_hosts)
    return SourceSpec.model_validate(data)


def acquire(engine: Engine, key: str, owner: str) -> bool:
    now = utcnow()
    expires = now + timedelta(minutes=LEASE_MINUTES)
    try:
        with Session(engine) as session, session.begin():
            updated = session.execute(
                update(Lease)
                .where(Lease.key == key, Lease.expires_at <= now)
                .values(owner=owner, expires_at=expires)
            )
            if cast(CursorResult, updated).rowcount:
                return True
            session.add(Lease(key=key, owner=owner, expires_at=expires))
        return True
    except IntegrityError:
        return False


def release(engine: Engine, key: str, owner: str) -> None:
    with Session(engine) as session, session.begin():
        lease = session.get(Lease, key)
        if lease and lease.owner == owner:
            session.delete(lease)


async def heartbeat(engine: Engine, key: str, owner: str, parent: asyncio.Task | None) -> None:
    while True:
        await asyncio.sleep(30)
        try:
            with Session(engine) as session, session.begin():
                updated = session.execute(
                    update(Lease)
                    .where(Lease.key == key, Lease.owner == owner)
                    .values(expires_at=utcnow() + timedelta(minutes=LEASE_MINUTES))
                )
                if not cast(CursorResult, updated).rowcount and parent:
                    parent.cancel()
                    return
        except Exception:
            if parent:
                parent.cancel()
            return


def enqueue(
    session: Session,
    *,
    source_id: str | None = None,
    sector: str | None = None,
    due_only=False,
    retry_run: int | None = None,
    mode="full",
    full_registry: bool = False,
) -> SearchRun:
    query = select(Source)
    now = utcnow()
    if source_id:
        query = query.where(Source.id == source_id)
    elif retry_run is not None:
        query = query.where(
            Source.id.in_(
                select(Execution.source_id).where(
                    Execution.run_id == retry_run,
                    Execution.outcome.not_in(SUCCESS | {"not_attempted"}),
                )
            )
        )
    elif not full_registry:
        query = query.where(Source.enabled.is_(True))
    if sector:
        query = query.where(Source.sector == sector)
    if due_only:
        query = query.where(or_(Source.next_due.is_(None), Source.next_due <= now))
    greek = Source.settings["country"].as_string() == "GR"
    greek_career_site = greek & Source.category.in_(("job_board", "recruiter", "executive_search"))
    search_order = case((greek_career_site, 0), (greek, 1), else_=2)
    sources = session.scalars(
        query.order_by(
            Source.enabled.desc(),
            search_order,
            Source.next_due.asc().nulls_first(),
            Source.priority.desc(),
        )
    ).all()
    run = SearchRun(
        scope={
            "source_id": source_id,
            "sector": sector,
            "due_only": due_only,
            "retry_run": retry_run,
            "mode": mode,
            "full_registry": full_registry,
        },
        selected=[source.id for source in sources],
        status="queued",
    )
    session.add(run)
    session.flush()
    return run


def registry_skip(run_id: int, source: Source, onboarding: SourceOnboarding | None = None) -> Execution:
    options = source.settings.get("options", {})
    research = options.get("website_research") or {}
    if onboarding:
        reason = onboarding.reason
    elif options.get("ignore_discoveries"):
        reason = "Directory intentionally disabled"
    elif source.settings.get("access_policy") == "manual" or source.id == "local-job-alerts":
        reason = "Manual import source"
    elif source.settings.get("career_url"):
        reason = "Collection disabled in source settings"
    elif research.get("careers_page"):
        reason = "Careers link recorded. Collector and access policy need review"
    elif (options.get("career_discovery") or {}).get("leads"):
        reason = "Careers discovery found a link awaiting review"
    elif source.settings.get("base_url"):
        reason = "Website recorded. Find and review a vacancy listing"
    else:
        reason = "Website and vacancy listing still need research"
    return Execution(
        run_id=run_id,
        source_id=source.id,
        outcome="not_attempted",
        error=reason,
        finished_at=utcnow(),
        stats={
            "registry_review": True,
            **({"onboarding_status": onboarding.status} if onboarding else {}),
        },
    )


@dataclass
class SourceResult:
    outcome: str
    error: str | None = None
    status: int | None = None


async def collect_one(engine: Engine, client: PublicHTTP, run_id: int, source_id: str) -> bool:
    with Session(engine) as session, session.begin():
        source = session.get(Source, source_id)
        run = session.get(SearchRun, run_id)
        if not run or run.cancel_requested:
            return False
        if not source:
            return True
        if run.scope.get("full_registry") and not source.enabled:
            session.add(registry_skip(run_id, source))
            return True
        spec = source_spec(session, source)
        execution = Execution(run_id=run_id, source_id=source.id, outcome="running")
        session.add(execution)
        session.flush()
        execution_id = execution.id
        source.last_attempt = execution.started_at
        circuit_until = source.circuit_until
    data = None
    adapter = ADAPTERS.get(spec.adapter)
    try:
        if circuit_until and circuit_until > utcnow():
            raise CollectionError("temporarily_unavailable", "Circuit breaker cooling down")
        if spec.requires_subscription:
            raise CollectionError("subscription_required", "Source requires a subscription")
        if spec.requires_authentication:
            raise CollectionError("authentication_required", "Source requires authorisation")
        if not adapter:
            raise CollectionError("operational_adapter_unavailable", "No configured collection adapter")
        if not spec.career_url:
            raise CollectionError("configuration_missing", "Collection URL is missing")
        data = await adapter.collect(client, spec)
        result = SourceResult(
            "partial_success"
            if data.rejected or data.partial_reason
            else ("successful_with_vacancies" if data.postings else "successful_with_no_vacancies"),
            data.partial_reason or (f"{data.rejected} invalid records" if data.rejected else None),
            data.response_status,
        )
        if data.rejected and not data.postings and not data.items:
            result.outcome = "parser_failure"
    except CollectionError as exc:
        result = SourceResult(exc.outcome, str(exc), exc.status)
    except (ValueError, KeyError, TypeError):
        result = SourceResult("configuration_missing", "Invalid adapter configuration")
    redirects = client.redirect_evidence(source_id)
    try:
        record_result(engine, execution_id, spec, result, data, redirects)
    except Exception as exc:
        LOG.error("Persistence failure source=%s error_type=%s", spec.source_id, type(exc).__name__)
        record_result(
            engine,
            execution_id,
            spec,
            SourceResult(
                "temporarily_unavailable", f"Persistence failed: {type(exc).__name__}", result.status
            ),
            None,
            redirects,
        )
    return True


def record_result(engine, execution_id, spec, result, data, redirects) -> None:
    with Session(engine) as session, session.begin():
        source = session.get(Source, spec.source_id)
        execution = session.get(Execution, execution_id)
        if not source or not execution:
            return
        now = utcnow()
        if data:
            profile = get_profile(session)
            for posting in data.postings:
                vacancy, event = ingest(session, posting, spec, profile)
                execution.inserted += int(event == "new")
                execution.discovered += int(vacancy is not None and vacancy.eligibility == GREECE_BASED)
            item_count = sum(ingest_item(session, spec, item) for item in data.items)
            execution.stats = {
                "pages": data.pages,
                **({"listing_pages": data.listing_pages} if data.listing_pages else {}),
                "rejected": data.rejected,
                "skipped": data.skipped,
                "postings_fetched": len(data.postings),
                "postings_outside_scope": len(data.postings) - execution.discovered,
                "greece_only": True,
                "intelligence_or_discovery_items": item_count,
            }
            if result.outcome in SUCCESS:
                result.outcome = (
                    "successful_with_vacancies"
                    if execution.discovered
                    else "successful_with_no_vacancies"
                )
        if redirects:
            execution.stats = {**execution.stats, "canonical_redirects": redirects}
        execution.outcome = result.outcome
        execution.error = result.error
        execution.response_status = result.status
        execution.finished_at = now
        source.next_due = now + interval(spec.schedule)
        if result.outcome in SUCCESS:
            source.last_success = now
            source.operational_at = now
            source.verification_status = "validated"
            source.consecutive_failures = 0
            source.circuit_until = None
        else:
            source.last_failure = now
            source.consecutive_failures += 1
            if result.outcome == "partial_success" and data and data.pages:
                source.verification_status = "partial"
            if result.outcome in {
                "invalid_url",
                "access_prohibited",
                "configuration_missing",
                "authentication_required",
                "subscription_required",
            }:
                source.verification_status = result.outcome
                source.operational_at = None
            if source.consecutive_failures >= 3 and result.outcome in {
                "rate_limited",
                "temporarily_unavailable",
            }:
                if not source.circuit_until or source.circuit_until <= now:
                    source.circuit_until = now + timedelta(hours=2)
                source.next_due = source.circuit_until
        if (
            result.outcome in SUCCESS | {"partial_success"}
            and spec.category == "employer"
            and (spec.options.get("employer") and spec.base_url)
        ):
            company = employer_for(session, spec.options["employer"], spec.sector)
            company.website = spec.base_url
            company.validated_at = now
            company.country = spec.country or company.country
            if spec.options.get("official_career_url"):
                company.career_url = spec.options["official_career_url"]


async def run_collection(
    engine: Engine, settings: Settings, run_id: int | None = None, *, client_factory=PublicHTTP
) -> int | None:
    owner = uuid4().hex
    key = "collection"
    if not acquire(engine, key, owner):
        return None
    pulse = asyncio.create_task(heartbeat(engine, key, owner, asyncio.current_task()))
    active_id = None
    try:
        with Session(engine) as session, session.begin():
            query = (
                select(SearchRun)
                .where(SearchRun.status.in_(("running", "queued")))
                .order_by(SearchRun.id)
            )
            run = session.get(SearchRun, run_id) if run_id else session.scalars(query).first()
            if not run or run.status not in {"queued", "running"}:
                return None
            active_id = run.id
            sources = list(run.selected)
            full_registry = bool(run.scope.get("full_registry"))
            run.status = "running"
            run.started_at = run.started_at or utcnow()
            completed = set(
                session.scalars(
                    select(Execution.source_id).where(
                        Execution.run_id == run.id,
                        Execution.finished_at.is_not(None),
                        Execution.outcome != "interrupted",
                    )
                )
            )
            for old in session.scalars(
                select(Execution).where(Execution.run_id == run.id, Execution.outcome == "running")
            ):
                old.outcome = "interrupted"
                old.finished_at = utcnow()
                old.error = "Worker stopped during collection; retrying source"
        async with client_factory(settings, engine) as client:
            if full_registry:
                from app.onboarding import advance_registry

                await advance_registry(engine, client, active_id)
                with Session(engine) as session, session.begin():
                    run = session.get(SearchRun, active_id)
                    if run and not run.cancel_requested:
                        skipped = set(sources) - completed
                        for source, entry in session.execute(
                            select(Source, SourceOnboarding)
                            .outerjoin(SourceOnboarding, SourceOnboarding.source_id == Source.id)
                            .where(Source.enabled.is_(False))
                        ):
                            if source.id in skipped:
                                session.add(registry_skip(active_id, source, entry))
                                completed.add(source.id)

            remaining = [source for source in sources if source not in completed]
            source_queue = iter(remaining)

            async def collect_next_sources(current_run_id: int) -> None:
                for source_id in source_queue:
                    if not await collect_one(engine, client, current_run_id, source_id):
                        return

            async with asyncio.TaskGroup() as workers:
                for _ in range(min(settings.http_concurrency, len(remaining))):
                    workers.create_task(collect_next_sources(active_id))
        with Session(engine) as session, session.begin():
            run = session.get(SearchRun, active_id)
            if run:
                if full_registry:
                    from app.onboarding import sync_registry

                    sync_registry(session, set(sources))
                run.status = "cancelled" if run.cancel_requested else "completed"
                run.finished_at = utcnow()
        return active_id
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
        release(engine, key, owner)


async def reverify(engine: Engine, settings: Settings, limit: int = 30, *, force: bool = False) -> int:
    owner = uuid4().hex
    key = "collection"
    if not acquire(engine, key, owner):
        return 0
    pulse = asyncio.create_task(heartbeat(engine, key, owner, asyncio.current_task()))
    try:
        now = utcnow()
        cutoff = now - interval("vacancy_reverification")
        with Session(engine) as session:
            query = (
                select(Vacancy)
                .outerjoin(Match)
                .where(
                    Vacancy.status == "active",
                    Vacancy.eligibility == GREECE_BASED,
                    Vacancy.published_at.between(now - timedelta(days=RECENT_VACANCY_DAYS), now),
                    profile_match_filter(),
                )
                .order_by(Vacancy.previously_reported.desc(), Vacancy.match_score.desc().nulls_last())
                .limit(limit)
            )
            if not force:
                query = query.where(
                    or_(
                        Vacancy.last_verified.is_(None),
                        Vacancy.last_verified <= cutoff,
                        Vacancy.updated_at > Vacancy.last_verified,
                    )
                )
            tasks = [
                (vacancy, source_spec(session, source))
                for vacancy in session.scalars(query)
                if (source := session.get(Source, vacancy.source_id))
            ]
        async with PublicHTTP(settings, engine) as client:
            records = await asyncio.gather(*(check(client, vacancy, spec) for vacancy, spec in tasks))
        with Session(engine) as session, session.begin():
            for record in records:
                current = session.get(Vacancy, record.vacancy_id)
                if current is None or current.source_url != record.url:
                    continue
                history = apply_verification(current, record)
                if history:
                    session.add(history)
                session.add(record)
        return len(records)
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
        release(engine, key, owner)


def validated_shipping_count(session: Session) -> int:
    return len(
        session.scalars(
            select(Employer.id).where(
                Employer.country.in_(("GR", "Greece")),
                Employer.sector == "maritime",
                Employer.validated_at.is_not(None),
            )
        ).all()
    )
