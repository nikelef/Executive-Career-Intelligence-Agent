import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import uuid4

from sqlalchemy import Engine, and_, case, func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.alert_import import import_search_alerts
from app.config import CONFIG, RECENT_VACANCY_DAYS, Settings, SourceSpec, load_yaml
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
from app.publisher_metrics import EXECUTIVE_DAYS, executive_route, executive_search_order
from app.ranking import GREECE_BASED
from app.registry import employer_for, excluded_source_ids, interval, normalize
from app.vacancies import ingest, profile_match_filter
from app.verification import apply_verification, check
from collectors.http import TRANSIENT, CollectionError, PublicHTTP
from collectors.registry import ADAPTERS

LOG = logging.getLogger(__name__)
SUCCESS = {"successful_with_vacancies", "successful_with_no_vacancies"}
NON_FAILURE_OUTCOMES = SUCCESS | {"running", "interrupted", "not_attempted"}
RETRY_DELAY = timedelta(minutes=15)
LEASE_MINUTES = 5


def scheduled_search_filter():
    return func.coalesce(SearchRun.scope["mode"].as_string(), "").in_(
        ("daily_registry", "daily_registry_retry")
    )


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
    source_ids: set[str] | None = None,
    onboarding_ids: set[str] | None = None,
    settings: Settings | None = None,
) -> SearchRun:
    query = select(Source).where(Source.id.not_in(excluded_source_ids()))
    now = utcnow()
    if source_id:
        query = query.where(Source.id == source_id)
    elif onboarding_ids is not None:
        query = query.where(Source.enabled.is_(False), Source.id.in_(onboarding_ids))
    elif source_ids is not None:
        query = query.where(Source.enabled.is_(True), Source.id.in_(source_ids))
    elif retry_run is not None:
        query = query.where(
            Source.enabled.is_(True),
            Source.id.in_(
                select(Execution.source_id).where(
                    Execution.run_id == retry_run,
                    Execution.finished_at.is_not(None),
                    Execution.outcome.not_in(SUCCESS | {"not_attempted"}),
                )
            ),
            Source.id.not_in(
                select(Execution.source_id).where(
                    Execution.run_id == retry_run,
                    Execution.outcome.in_(SUCCESS),
                )
            ),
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
            Source.id,
        )
    ).all()
    selected = [source.id for source in sources]
    if full_registry:
        settings = settings or Settings()
        routes = executive_search_order(
            session, EXECUTIVE_DAYS, settings.timezone, now, settings.environment
        )
        # Keep every selected source and the existing relative order of the remainder.
        rank = {sid: index for index, sid in enumerate(routes)}
        selected.sort(key=lambda sid: rank.get(sid, len(rank)))
    run = SearchRun(
        scope={
            "source_id": source_id,
            "sector": sector,
            "due_only": due_only,
            "retry_run": retry_run,
            "mode": mode,
            "full_registry": full_registry,
        },
        selected=selected,
        status="queued",
    )
    session.add(run)
    session.flush()
    return run


def queue_executive_search(session: Session, settings: Settings, days: int, ids: list[str]) -> SearchRun:
    """Rebuild the order on the server. Never expand a submitted selection."""
    selected = set(ids)
    if days not in {7, 30, 90} or not selected or len(ids) != len(selected):
        raise ValueError("Select distinct publishers from one performance period.")
    routes = executive_search_order(session, days, settings.timezone, utcnow(), settings.environment)
    if not selected <= routes.keys():
        raise ValueError("Publisher evidence or access changed. Refresh Source performance.")
    pending = select(SearchRun).where(SearchRun.status.in_(("running", "queued", "paused")))
    if any(selected.intersection(run.selected) for run in session.scalars(pending)):
        raise ValueError("A selected publisher already has a pending search. Check collection history.")
    run = enqueue(session, mode="executive_publishers", source_ids=selected)
    if set(run.selected) != selected:
        raise ValueError("Publisher selection changed. Refresh Source performance.")
    run.selected = [sid for sid in routes if sid in selected]
    run.scope = {
        **run.scope,
        "performance_days": days,
        "_executive_routes": {sid: routes[sid] for sid in run.selected},
    }
    return run


def registry_skip(
    run_id: int, source: Source, onboarding: SourceOnboarding | None = None, *, excluded: bool = False
) -> Execution:
    options = source.settings.get("options", {})
    research = options.get("website_research") or {}
    if excluded:
        reason = "Outside the monitoring scope"
    elif onboarding:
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
    retry_not_before: datetime | None = None


async def collect_one(engine: Engine, client: PublicHTTP, run_id: int, source_id: str) -> bool:
    with Session(engine) as session, session.begin():
        source = session.get(Source, source_id)
        run = session.get(SearchRun, run_id)
        if not run or run.cancel_requested:
            return False
        if not source:
            return True
        if source_id in excluded_source_ids():
            session.add(registry_skip(run_id, source, excluded=True))
            return True
        if not source.enabled:
            session.add(registry_skip(run_id, source))
            return True
        focused = run.scope.get("mode") == "executive_publishers"
        if focused:
            route = executive_route(
                source, session.get(SourcePolicy, source_id), utcnow(), client.settings.environment
            )
            if not route or route != run.scope.get("_executive_routes", {}).get(source_id):
                skip = registry_skip(run_id, source)
                skip.error = "Publisher route or availability changed after selection"
                session.add(skip)
                return True
        execution = Execution(run_id=run_id, source_id=source.id, outcome="running")
        session.add(execution)
        session.flush()
        execution_id = execution.id
        circuit_until = source.circuit_until
        if circuit_until and circuit_until > utcnow():
            execution.outcome = "not_attempted"
            execution.error = "Circuit breaker cooling down"
            execution.stats = {"retry_after_utc": circuit_until.isoformat()}
            execution.finished_at = utcnow()
            return True
        if (
            source.verification_status == "awaiting_advertisements"
            and source.next_due
            and source.next_due > utcnow()
            and not run.scope.get("source_id")
        ):
            execution.outcome = "not_attempted"
            execution.error = "Waiting for the next listing check"
            execution.stats = {"retry_after_utc": source.next_due.isoformat()}
            execution.finished_at = utcnow()
            return True
        source.last_attempt = execution.started_at
        try:
            spec = source_spec(session, source)
            if focused:
                spec = spec.model_copy(
                    update={"options": {**spec.options, "registered_redirects_only": True}}
                )
        except ValueError:
            execution.outcome = "configuration_missing"
            execution.error = "Invalid source configuration"
            execution.finished_at = utcnow()
            source.last_failure = execution.finished_at
            source.verification_status = execution.outcome
            source.operational_at = None
            return True
    data = None
    adapter = ADAPTERS.get(spec.adapter)
    try:
        if spec.options.get("local_only") and client.settings.environment != "local":
            raise CollectionError("access_prohibited", "Publisher permits individual local use only")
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
    except Exception as exc:
        LOG.error("Collector failed source=%s error_type=%s", source_id, type(exc).__name__)
        result = SourceResult("collector_failure", f"Collector failed: {type(exc).__name__}")
    if result.outcome in TRANSIENT or (data and data.retryable):
        result.retry_not_before = client.retry_not_before(spec)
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
            if data.advertiser_links and result.outcome in SUCCESS:
                from app.onboarding import record_advertisers

                record_advertisers(session, execution.run_id, spec, data.advertiser_links)
            for posting in data.postings:
                vacancy, event = ingest(session, posting, spec, profile)
                execution.inserted += int(event == "new")
                execution.discovered += int(vacancy is not None and vacancy.eligibility == GREECE_BASED)
            item_count = sum(
                ingest_item(session, spec, item, complete=result.outcome in SUCCESS)
                for item in data.items
            )
            execution.stats = {
                "pages": data.pages,
                **({"feed_entries": len(data.items)} if spec.adapter == "news_rss" else {}),
                **({"advertiser_links": len(data.advertiser_links)} if data.advertiser_links else {}),
                **({"listing_pages": data.listing_pages} if data.listing_pages else {}),
                **({"reused_details": data.reused_details} if data.reused_details else {}),
                "rejected": data.rejected,
                "skipped": data.skipped,
                **(
                    {"detail_pages_not_found": data.unavailable_details}
                    if data.unavailable_details
                    else {}
                ),
                "postings_fetched": len(data.postings),
                "postings_outside_scope": len(data.postings) - execution.discovered,
                "greece_only": True,
                "intelligence_or_discovery_items": item_count,
                **({"retryable": True} if data.retryable else {}),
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
            if result.retry_not_before:
                source.circuit_until = max(source.circuit_until or now, result.retry_not_before)
            if result.outcome in TRANSIENT or (
                result.outcome == "partial_success" and data and data.retryable
            ):
                source.next_due = max(now + RETRY_DELAY, source.circuit_until or now)
            if result.outcome == "partial_success" and data and data.pages:
                source.verification_status = "partial"
            if result.outcome in TRANSIENT | {
                "invalid_url",
                "awaiting_advertisements",
                "access_prohibited",
                "configuration_missing",
                "authentication_required",
                "subscription_required",
            }:
                source.verification_status = result.outcome
                source.operational_at = None
            if source.consecutive_failures >= 3 and result.outcome in TRANSIENT:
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
            pending = SearchRun.status.in_(("running", "queued"))
            if run_id is None:
                # Retire pending work from versions that scheduled searches automatically.
                for scheduled in session.scalars(
                    select(SearchRun).where(pending, scheduled_search_filter())
                ):
                    now = utcnow()
                    scheduled.cancel_requested = True
                    scheduled.status = "cancelled"
                    scheduled.finished_at = now
                    for execution in session.scalars(
                        select(Execution).where(
                            Execution.run_id == scheduled.id, Execution.outcome == "running"
                        )
                    ):
                        execution.outcome = "interrupted"
                        execution.finished_at = now
                        execution.error = "Automatic search retired after switching to manual searches"
                run = session.scalars(select(SearchRun).where(pending).order_by(SearchRun.id)).first()
            else:
                run = session.get(SearchRun, run_id)
            if not run or run.status not in {"queued", "running"}:
                return None
            active_id = run.id
            sources = list(run.selected)
            review_sites = run.scope.get("mode") == "site_review"
            check_alerts = (
                settings.linkedin_auto_import
                and run.scope.get("mode")
                in {"manual_registry", "recruiter_search", "collect", "full", "linkedin"}
                and not run.cancel_requested
                and "linkedin" not in run.scope
            )
            advance_onboarding = bool(run.scope.get("full_registry")) or (
                run.scope.get("mode")
                in {
                    "recruiter_onboarding",
                    "advertiser_review",
                    "advertiser_onboarding",
                    "publisher_onboarding",
                }
            )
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
        if check_alerts:
            await import_search_alerts(engine, settings, active_id)
        async with client_factory(settings, engine) as client:
            if review_sites:
                from app.site_review import run_reviews

                await run_reviews(engine, client, active_id)
                return active_id
            if advance_onboarding:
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
                                session.add(
                                    registry_skip(
                                        active_id,
                                        source,
                                        entry,
                                        excluded=source.id in excluded_source_ids(),
                                    )
                                )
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
                if sources:
                    from app.onboarding import sync_registry

                    sync_registry(session, set(sources))
                run.status = "cancelled" if run.cancel_requested else "completed"
                run.finished_at = utcnow()
        return active_id
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
        release(engine, key, owner)


async def reverify(
    engine: Engine,
    settings: Settings,
    limit: int = 30,
    *,
    force: bool = False,
    days: int = RECENT_VACANCY_DAYS,
) -> int:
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
                .join(Source, Source.id == Vacancy.source_id)
                .join(SourcePolicy, SourcePolicy.source_id == Source.id)
                .where(
                    Source.enabled.is_(True),
                    SourcePolicy.access == "approved_public",
                    or_(Source.circuit_until.is_(None), Source.circuit_until <= now),
                    Vacancy.status == "active",
                    Vacancy.eligibility == GREECE_BASED,
                    Vacancy.source_id != "local-job-alerts",
                    Vacancy.published_at.between(now - timedelta(days=days), now),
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
                if vacancy.source_id not in excluded_source_ids()
                and (source := session.get(Source, vacancy.source_id))
                and source.settings.get("access_policy") != "restricted"
            ]
        async with PublicHTTP(settings, engine) as client:
            records = await asyncio.gather(*(check(client, vacancy, spec) for vacancy, spec in tasks))
        with Session(engine) as session, session.begin():
            for record in records:
                current = session.get(Vacancy, record.vacancy_id)
                if (
                    current is None
                    or current.source_url != record.url
                    or current.source_id != record.evidence.get("source_id")
                ):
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
    # Keep the original records and their separate evidence in the registry.
    # A shared group website alone does not establish that employers are aliases.
    groups = load_yaml(CONFIG / "employers.yaml").get("shipping_reporting_aliases", {})
    aliases = {normalize(label): normalize(name) for label, name in groups.items()}
    names = session.scalars(
        select(Employer.normalized_name).where(
            Employer.country.in_(("GR", "Greece")),
            Employer.sector == "maritime",
            Employer.validated_at.is_not(None),
        )
    )
    return len({aliases.get(name, name) for name in names})
