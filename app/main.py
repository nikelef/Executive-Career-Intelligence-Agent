import secrets
from dataclasses import asdict
from datetime import date, datetime, timedelta
from html import escape
from typing import Annotated, Literal

from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select, text, update
from sqlalchemy.orm import Session

from agents.discovery import discover
from agents.discovery import enabled as discovery_enabled
from agents.local_evidence import evidence_rows
from agents.local_fit import cv_evidence, review_rows
from app import insights
from app.advertisers import DIRECTORIES, account_for, pending_advertiser, ready_advertiser
from app.alert_import import close_linkedin_lead, linkedin_alert_date, linkedin_fresh, linkedin_match
from app.assessments import ACTION_ORDER, assess
from app.briefing import acknowledge, add_watches, daily_brief, related_sources, remove_watch, watchlist
from app.config import RECENT_VACANCY_DAYS, VACANCY_SCOPE_HEADER, Settings, SourceSpec
from app.db import engine_for, utcnow
from app.intelligence import validate_employer
from app.linkedin_alerts import job_id, linkedin_postings
from app.mail import MAX_MESSAGE, parse_email
from app.models import (
    Application,
    ApplicationHistory,
    CandidateDocument,
    CompanyWatch,
    Discovery,
    Employer,
    Execution,
    Intelligence,
    Match,
    Observation,
    OnboardingAttempt,
    RecruiterPlatform,
    RoleFeedback,
    SearchRun,
    Source,
    SourceOnboarding,
    SourcePolicy,
    Vacancy,
    Verification,
)
from app.onboarding import (
    approve_feed,
    approve_homepage,
    classify,
    get_entry,
    pending_recruiter,
    public_url,
    review_details,
    sync_registry,
)
from app.operations import record_application, store_alerts, store_listings
from app.orchestration import (
    NON_FAILURE_OUTCOMES,
    SUCCESS,
    enqueue,
    queue_executive_search,
    scheduled_search_filter,
    whole_registry_filter,
)
from app.performance import publisher_performance
from app.profile import (
    MAX_DOCUMENT,
    Profile,
    delete_candidate,
    get_profile,
    save_profile,
    store_document,
)
from app.publisher_discovery import public_history, stage_lead
from app.publisher_plan import expansion_rows, queue_due
from app.radar import radar
from app.radar_sources import CATEGORY, MANUAL, add_announcement, feed_status
from app.ranking import GREECE_BASED, RoleScope
from app.registry import (
    excluded_source_ids,
    is_operational,
    is_recruiter,
    is_vacancy_publisher,
    save_source,
)
from app.reporting import (
    coverage,
    export_table,
    generate,
    local_day,
    recent_active_vacancies,
    serialized_vacancy,
    source_rows,
    summary,
    visible_employer,
)
from app.shortlist import View, shortlist
from app.site_review import queue_reviews
from app.source_websites import identity_key
from app.vacancies import profile_match_filter
from app.worker_wakeup import notify_worker


def commit_search(session: Session) -> None:
    session.commit()
    notify_worker(session.get_bind().engine)


settings = Settings()
engine = engine_for(settings)
if settings.environment != "local" and len(settings.auth_token.get_secret_value()) < 32:
    raise RuntimeError("Set a 32-character or longer ECIA_AUTH_TOKEN for public deployment")
api = FastAPI(
    title="Executive Career Intelligence Agent", docs_url=None, redoc_url=None, openapi_url=None
)
security = HTTPBasic(auto_error=False)


def session_scope():
    with Session(engine) as session:
        yield session


DB = Annotated[Session, Depends(session_scope)]


def authorize(
    request: Request, credentials: Annotated[HTTPBasicCredentials | None, Depends(security)]
) -> None:
    token = settings.auth_token.get_secret_value()
    if not token:
        host = request.client.host if request.client else ""
        if settings.environment == "local" and host in {"127.0.0.1", "::1"}:
            return
    if (
        credentials
        and token
        and credentials.username == "ecia"
        and secrets.compare_digest(credentials.password.encode(), token.encode())
    ):
        return
    raise HTTPException(
        401, "Authentication required", headers={"WWW-Authenticate": 'Basic realm="ECIA"'}
    )


def protected_json(request: Request) -> None:
    if request.method in {"POST", "PUT", "DELETE"}:
        origin = request.headers.get("origin")
        if origin or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}:
            raise HTTPException(403, "Use the local dashboard or an authorised API client")


protected = [Depends(authorize), Depends(protected_json)]


@api.middleware("http")
async def response_headers(request: Request, call_next):
    if settings.environment == "local" and request.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        return Response("Invalid local Host header", status_code=400)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers[VACANCY_SCOPE_HEADER] = GREECE_BASED
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    )
    return response


@api.get("/health")
def health() -> dict:
    return {"status": "ok"}


@api.get("/ready")
def ready(session: DB):
    try:
        session.execute(text("SELECT 1 FROM sources LIMIT 1"))
    except Exception as exc:
        raise HTTPException(503, "Database not ready") from exc
    return {"status": "ready"}


@api.get("/api/overview", dependencies=protected)
def overview(session: DB, view: View = "picks", page: Annotated[int, Query(ge=0)] = 0):
    data = summary(session, settings.timezone)
    data["preview_days"] = RECENT_VACANCY_DAYS
    items = session.execute(vacancy_query()).all()
    data["recent_related"] = sum(bool(match.criteria.get("related_role")) for _, match in items)
    data["recent_scientific"] = sum(bool(match.criteria.get("scientific_role")) for _, match in items)
    evidence = cv_evidence(session, [job for job, _ in items])
    data["preview_cv_work"] = sum(bool(row["work"]) for row in evidence.values())
    choices = [(job, assess(job, match, cv=evidence[job.id]), match) for job, match in items]
    choices.sort(key=lambda pair: ACTION_ORDER[pair[1].action])
    data["preview"] = [
        {
            "id": job.id,
            "position": job.title,
            "company": job.company_name,
            "location": job.location,
            "url": job.source_url,
            "verified": job.verification_status == "verified_active",
            "action": assessment.action,
            "reason": assessment.reason,
            "check": assessment.checks[0]
            if assessment.checks and assessment.action == "Investigate"
            else None,
            "score": job.match_score,
            "tier": match.tier,
            "cv_evidence": evidence[job.id]["label"],
        }
        for job, assessment, match in choices[:3]
    ]
    data["shortlist"] = shortlist(
        session,
        utcnow(),
        {job.id for job, _ in items},
        local=settings.environment == "local",
        view=view,
        page=page,
    )
    return data


@api.get("/api/shortlist", dependencies=protected)
def shortlist_page(session: DB, view: View = "picks", page: Annotated[int, Query(ge=0)] = 0):
    """Update a single shortlist page without rebuilding publisher or CV reports."""
    recent = set(session.scalars(vacancy_query().with_only_columns(Vacancy.id).order_by(None)))
    return shortlist(
        session, utcnow(), recent, local=settings.environment == "local", view=view, page=page
    )


@api.get("/api/coverage", dependencies=protected)
def audit(session: DB, window: Literal["daily", "weekly", "monthly"] = "daily"):
    start, end, _ = local_day(settings.timezone)
    return coverage(
        session, start - timedelta(days={"daily": 0, "weekly": 6, "monthly": 29}[window]), end
    )


@api.get("/api/sources", dependencies=protected)
def sources(session: DB):
    return source_rows(session)


@api.get("/api/publishers/performance", dependencies=protected)
def source_performance(session: DB, days: int = 7):
    if days not in {7, 30, 90}:
        raise HTTPException(422, "Choose 7, 30 or 90 days")
    return publisher_performance(session, days, settings.timezone, environment=settings.environment)


class ExecutiveSelection(BaseModel):
    days: Literal[7, 30, 90]
    ids: list[str] = Field(min_length=1, max_length=100)


@api.post("/api/publishers/executive", dependencies=protected, status_code=202)
def search_executive_publishers(session: DB, selection: ExecutiveSelection):
    try:
        run = queue_executive_search(session, settings, selection.days, selection.ids)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


@api.get("/api/publishers/discovery", dependencies=protected)
def source_discovery(session: DB):
    return insights.prospect_rows(session, settings)


@api.get("/api/publishers/expansion", dependencies=protected)
def expansion(session: DB):
    return {"timezone": settings.timezone, "rows": expansion_rows(session, settings.environment)}


class CheckSelection(BaseModel):
    action: Literal["retry", "onboarding"]
    ids: list[str] = Field(min_length=1, max_length=50)


@api.post("/api/publishers/check", dependencies=protected, status_code=202)
def check_publishers(session: DB, selection: CheckSelection):
    try:
        run = queue_due(session, settings.environment, selection.action, set(selection.ids))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


class WebsiteSelection(BaseModel):
    source_id: str
    url: str = Field(min_length=8, max_length=2000)
    confirmed: Literal[True]


@api.post("/api/publishers/review", dependencies=protected, status_code=202)
def check_sites(session: DB, selection: list[WebsiteSelection]):
    sites = {row.source_id: row.url for row in selection}
    if not 1 <= len(sites) <= 30 or len(sites) != len(selection):
        raise HTTPException(422, "Choose one to 30 distinct websites.")
    try:
        run = queue_reviews(session, sites)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


class LeadSelection(BaseModel):
    name: str = Field(min_length=1, max_length=150)


@api.post("/api/publishers/discovery/{key}/stage", dependencies=protected)
def stage_publisher(session: DB, key: str, selection: LeadSelection):
    try:
        status = stage_lead(session, key, selection.name)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    return {"source_id": key, "status": status}


@api.get("/api/sources/{source_id}", dependencies=protected)
def source_detail(session: DB, source_id: str):
    source = session.get(Source, source_id)
    if not source:
        raise HTTPException(404, "Source does not exist")
    return {
        "configuration": source.settings,
        "executions": [
            {
                "run_id": row.run_id,
                "outcome": row.outcome,
                "at_utc": row.started_at,
                "status_code": row.response_status,
                "error": row.error,
                "vacancies": row.discovered,
                "stats": row.stats,
            }
            for row in session.scalars(
                select(Execution)
                .where(Execution.source_id == source_id)
                .order_by(Execution.started_at.desc())
                .limit(100)
            )
        ],
    }


@api.put("/api/sources/{source_id}", dependencies=protected)
def edit_source(session: DB, source_id: str, spec: SourceSpec):
    if source_id in excluded_source_ids():
        raise HTTPException(400, "Source is outside the monitoring scope")
    if source_id != spec.source_id:
        raise HTTPException(400, "Source IDs differ")
    current = session.get(Source, source_id)
    if (
        current
        and not current.enabled
        and account_for(current)
        and current.settings.get("access_policy") == "pending"
        and (spec.enabled or spec.access_policy.startswith("approved_"))
    ):
        raise HTTPException(409, "Review this advertiser in Source onboarding before validation")
    try:
        save_source(session, spec)
        session.flush()
        sync_registry(session, {source_id})
        session.commit()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"saved": source_id}


@api.get("/api/onboarding", dependencies=protected)
def onboarding_queue(session: DB):
    history = public_history(session, counts_only=True)

    def account(source, entry):
        lead = pending_advertiser(source, entry)
        if lead:
            previous = history.get(identity_key(lead["employer"]))
            lead.update(
                vacancies=previous.vacancies if previous else 0,
                matches=previous.matches if previous else 0,
            )
        return lead

    def approved_account(source, entry):
        approval = entry.feed_approval or {}
        if not approval.get("at_utc") or not (row := account_for(source)):
            return None
        if (
            approval.get("board_url") != row.url
            or approval.get("evidence_url") != DIRECTORIES[row.board]
        ):
            return None
        return {
            "board": row.board,
            "employer": row.advertiser,
            "url": row.url,
            "approved_utc": approval["at_utc"],
            "operational": is_operational(source),
        }

    return [
        {
            "id": entry.source_id,
            "name": source.name,
            "sector": source.sector,
            "market": source.settings.get("country"),
            "vacancy_publisher": is_vacancy_publisher(source) and not entry.shared_source_id,
            "recruiter": is_recruiter(source),
            "route_review": review_details(entry),
            "advertiser": account(source, entry),
            "advertiser_ready": ready_advertiser(source, entry, policy),
            "approved_advertiser": approved_account(source, entry),
            "pending_recruiter": pending_recruiter(source, entry),
            "enabled": source.enabled,
            "last_success_utc": source.operational_at if source.enabled else None,
            "last_failure_utc": source.last_failure if source.enabled else None,
            "collection_scope": (entry.feed_approval or {}).get("scope"),
            "public_board": source.settings.get("options", {}).get("official_career_url")
            or (
                source.settings.get("career_url")
                if source.enabled and source.adapter == "html"
                else None
            ),
            "status": status,
            "next_action": reason,
            "website_url": entry.website_url,
            "candidate_careers_url": entry.candidate_url,
            "shared_source": entry.shared_source_id,
            "retry_utc": (
                source.circuit_until or source.next_due
                if source.enabled and not is_operational(source)
                else entry.next_check_at
            ),
            "reviewed_utc": entry.reviewed_at,
        }
        for entry, source, policy in session.execute(
            select(SourceOnboarding, Source, SourcePolicy)
            .join(Source, Source.id == SourceOnboarding.source_id)
            .outerjoin(SourcePolicy, SourcePolicy.source_id == Source.id)
            .where(Source.id.not_in(excluded_source_ids()))
            .order_by(Source.priority.desc(), Source.name, Source.id)
        )
        for status, reason in [
            classify(source, entry, {}, None) if source.enabled else (entry.status, entry.reason)
        ]
    ]


Market = Literal["all", "greece", "international"]


def market_filter(market: Market):
    country = func.coalesce(Source.settings["country"].as_string(), "")
    if market == "greece":
        return country == "GR"
    if market == "international":
        return country != "GR"
    return True


@api.post("/api/onboarding/recruiters/search", dependencies=protected, status_code=202)
def search_recruiters(session: DB, market: Market = "all"):
    """Search approved active routes once, without re-running discovery or shared aliases."""
    sources = session.scalars(
        select(Source)
        .join(SourcePolicy)
        .where(
            Source.enabled.is_(True),
            SourcePolicy.access == "approved_public",
            Source.id.not_in(excluded_source_ids()),
            market_filter(market),
        )
    )
    selected = {
        source.id
        for source in sources
        if is_recruiter(source)
        and source.settings.get("career_url")
        and not source.settings.get("requires_authentication")
        and not source.settings.get("requires_subscription")
        and not (
            source.settings.get("options", {}).get("local_only") and settings.environment != "local"
        )
    }
    if not selected:
        return {"run_id": None, "selected": 0}
    active = session.scalars(
        select(SearchRun).where(
            SearchRun.status.in_(("queued", "running")),
            SearchRun.cancel_requested.is_(False),
            SearchRun.scope["mode"].as_string() == "recruiter_search",
        )
    )
    for existing in active:
        if set(existing.selected) == selected:
            return {"run_id": existing.id, "selected": len(selected), "status": existing.status}
    run = enqueue(session, mode="recruiter_search", source_ids=selected)
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected), "status": run.status}


@api.post("/api/onboarding/recruiters/check", dependencies=protected, status_code=202)
def queue_recruiter_checks(session: DB, market: Market = "all"):
    now = utcnow()
    query = (
        select(SourceOnboarding, Source)
        .join(Source, Source.id == SourceOnboarding.source_id)
        .where(
            Source.enabled.is_(False),
            market_filter(market),
            Source.id.not_in(excluded_source_ids()),
            or_(SourceOnboarding.next_check_at.is_(None), SourceOnboarding.next_check_at <= now),
            SourceOnboarding.status.in_(
                ("discovery_ready", "discovery_checked", "validation_ready", "validation_retry")
            ),
        )
    )
    selected = {
        source.id
        for entry, source in session.execute(query)
        if pending_recruiter(source, entry)
        and (entry.homepage_approval if entry.status.startswith("discovery") else entry.feed_approval)
    }
    if not selected:
        return {"run_id": None, "selected": 0}
    run = enqueue(session, mode="recruiter_onboarding", onboarding_ids=selected)
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


@api.post("/api/onboarding/advertisers/check", dependencies=protected, status_code=202)
def queue_advertiser_review(session: DB):
    """Search the approved parent boards without selecting any advertiser accounts."""
    for existing in session.scalars(
        select(SearchRun).where(SearchRun.status.in_(("queued", "running")))
    ):
        if not existing.cancel_requested and existing.scope.get("mode") == "advertiser_review":
            return {"run_id": existing.id, "selected": len(existing.selected)}
    run = enqueue(session, mode="advertiser_review", source_ids=set(DIRECTORIES))
    if not run.selected:
        session.rollback()
        return {"run_id": None, "selected": 0}
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


@api.post("/api/onboarding/advertisers/validate", dependencies=protected, status_code=202)
def validate_advertisers(session: DB):
    selected = {
        source.id
        for source, entry, policy in session.execute(
            select(Source, SourceOnboarding, SourcePolicy)
            .join(SourceOnboarding, Source.id == SourceOnboarding.source_id)
            .join(SourcePolicy, Source.id == SourcePolicy.source_id)
            .where(
                Source.enabled.is_(False),
                Source.id.not_in(excluded_source_ids()),
                SourceOnboarding.status.in_(("validation_ready", "validation_retry")),
            )
        )
        if ready_advertiser(source, entry, policy)
    }
    for existing in session.scalars(
        select(SearchRun).where(SearchRun.status.in_(("queued", "running")))
    ):
        if not existing.cancel_requested and existing.scope.get("mode") == "advertiser_onboarding":
            selected.difference_update(existing.selected)
    if not selected:
        return {"run_id": None, "selected": 0}
    run = enqueue(session, mode="advertiser_onboarding", onboarding_ids=selected)
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


@api.get("/api/onboarding/matches", dependencies=protected)
def onboarding_matches(session: DB):
    cutoff = utcnow() - timedelta(days=RECENT_VACANCY_DAYS)
    query = (
        vacancy_query()
        .add_columns(Observation.source_id)
        .outerjoin(
            Observation,
            and_(Observation.vacancy_id == Vacancy.id, Observation.last_seen >= cutoff),
        )
    )
    jobs = {}
    for vacancy, match, observed_source in session.execute(query):
        if vacancy.id not in jobs:
            record = serialized_vacancy(vacancy, match)
            jobs[vacancy.id] = {
                "id": vacancy.id,
                "company": record["company"],
                "position": record["position"],
                "job_description_url": record["job_description_url"],
                "application_url": record["application_url"],
                "location": record["location"],
                "publication_date": record["publication_date"],
                "verification": record["verification"],
                "source_id": vacancy.source_id,
                "source_ids": {vacancy.source_id},
            }
        if observed_source:
            jobs[vacancy.id]["source_ids"].add(observed_source)
    return list(jobs.values())


@api.get("/api/onboarding/{source_id}", dependencies=protected)
def onboarding_details(session: DB, source_id: str):
    entry = session.get(SourceOnboarding, source_id)
    if not entry:
        raise HTTPException(404, "Registry entry has not been reviewed")
    return {
        "homepage_approval": entry.homepage_approval,
        "feed_approval": entry.feed_approval,
        "disposition": entry.disposition,
        "history": [
            {
                "run_id": attempt.run_id,
                "phase": attempt.phase,
                "outcome": attempt.outcome,
                "source_url": attempt.url,
                "reason": attempt.reason,
                "checked_utc": attempt.checked_at,
                "details": attempt.details,
            }
            for attempt in session.scalars(
                select(OnboardingAttempt)
                .where(OnboardingAttempt.source_id == source_id)
                .order_by(OnboardingAttempt.checked_at.desc())
                .limit(50)
            )
        ],
    }


class OnboardingApproval(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    evidence_url: str = Field(min_length=8, max_length=2000)
    confirmed: Literal[True]


class AdvertiserApproval(OnboardingApproval):
    source_id: str


@api.post("/api/onboarding/advertisers/approve", dependencies=protected)
def review_advertisers(session: DB, approvals: list[AdvertiserApproval]):
    if not approvals or len({a.source_id for a in approvals}) != len(approvals):
        raise HTTPException(422, "Choose distinct accounts")
    for item in approvals:
        source = session.get(Source, item.source_id)
        entry = session.get(SourceOnboarding, item.source_id)
        policy = session.get(SourcePolicy, item.source_id)
        lead = pending_advertiser(source, entry) if source and entry else None
        if (
            not source
            or not lead
            or not policy
            or policy.access != "pending"
            or item.source_id in excluded_source_ids()
            or item.url != lead["url"]
            or item.evidence_url != lead["listing"]
        ):
            raise HTTPException(409, "The selection changed. Refresh before approving these accounts.")
        try:
            approve_feed(session, source, item.url, item.evidence_url)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    session.commit()
    return {"approved": len(approvals)}


@api.put("/api/onboarding/{source_id}/{phase}", dependencies=protected)
def review_onboarding(
    session: DB, source_id: str, phase: Literal["homepage", "feed"], approval: OnboardingApproval
):
    source = session.get(Source, source_id)
    if source is None or source_id in excluded_source_ids():
        raise HTTPException(404, "Source does not exist")
    if phase == "feed" and (account := account_for(source)) and approval.url == account.url:
        review_advertisers(session, [AdvertiserApproval(source_id=source_id, **approval.model_dump())])
        return {"source_id": source_id, "status": "validation_ready"}
    action = approve_homepage if phase == "homepage" else approve_feed
    try:
        result = action(session, source, approval.url, approval.evidence_url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    session.commit()
    return {"source_id": source_id, "status": result.status}


class OnboardingDecision(BaseModel):
    status: Literal["manual_alert", "no_public_listings", "excluded", "shared_feed"]
    reason: str = Field(min_length=5, max_length=1000)
    evidence_url: str = Field(min_length=8, max_length=2000)
    shared_source_id: str | None = None


@api.post("/api/onboarding/{source_id}/decision", dependencies=protected)
def onboarding_decision(session: DB, source_id: str, decision: OnboardingDecision):
    source = session.get(Source, source_id)
    if source is None or source.enabled or source_id in excluded_source_ids():
        raise HTTPException(400, "Choose an entry outside the configured search")
    try:
        public_url(decision.evidence_url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if decision.status == "shared_feed":
        target = session.get(Source, decision.shared_source_id) if decision.shared_source_id else None
        if not target or target.id in excluded_source_ids() or not is_operational(target):
            raise HTTPException(400, "Choose an operational source for the shared feed")
    elif decision.shared_source_id:
        raise HTTPException(400, "A shared source is only valid for a shared feed")
    entry = get_entry(session, source)
    entry.disposition = decision.model_dump()
    session.flush()
    sync_registry(session, {source_id})
    session.commit()
    return {"source_id": source_id, "status": entry.status}


def vacancy_query(
    sector=None,
    query="",
    minimum=0,
    eligibility=None,
    verification=None,
    include_excluded=False,
    *,
    days=RECENT_VACANCY_DAYS,
    source_id: str | None = None,
    indexed_source_id: str | None = None,
    include_linkedin: bool = False,
    undated: bool = False,
    tier: str | None = None,
    role_scope: RoleScope | None = None,
):
    visible = recent_active_vacancies(days=days, indexed_source_id=indexed_source_id, undated=undated)
    if include_linkedin and not (undated or source_id or indexed_source_id or sector):
        visible = or_(visible, linkedin_match(recent=True))
    statement = (
        select(Vacancy, Match)
        .outerjoin(Match)
        .where(Vacancy.eligibility == GREECE_BASED, visible)
        .order_by(Vacancy.match_score.desc().nulls_last(), Vacancy.first_seen.desc(), Vacancy.id)
    )
    if not include_excluded or role_scope:
        statement = statement.where(profile_match_filter())
    if role_scope:
        related = Match.criteria["related_role"].as_boolean()
        scientific = Match.criteria["scientific_role"].as_boolean()
        if role_scope == "scientific":
            statement = statement.where(scientific.is_(True))
        elif role_scope == "related":
            statement = statement.where(related.is_(True))
        else:
            statement = statement.where(related.is_not(True), scientific.is_not(True))
    if sector:
        statement = statement.where(Vacancy.industry == sector)
    if source_id is not None:
        statement = statement.where(
            or_(
                Vacancy.source_id == source_id,
                exists().where(
                    Observation.vacancy_id == Vacancy.id,
                    Observation.source_id == source_id,
                    Observation.last_seen >= utcnow() - timedelta(days=days),
                ),
            )
        )
    if query:
        statement = statement.where(
            or_(
                Vacancy.title.icontains(query, autoescape=True),
                Vacancy.company_name.icontains(query, autoescape=True),
            )
        )
    if minimum:
        statement = statement.where(Vacancy.match_score >= minimum)
    if tier:
        statement = statement.where(Match.tier == tier)
    if eligibility:
        statement = statement.where(Vacancy.eligibility == eligibility)
    if verification:
        statement = statement.where(Vacancy.verification_status == verification)
    return statement


@api.get("/api/vacancies", dependencies=protected)
def vacancies(
    session: DB,
    sector: str | None = None,
    query: str = "",
    minimum: float = 0,
    eligibility: str | None = None,
    verification: str | None = None,
    offset: int = 0,
    days: Annotated[int, Query(ge=3, le=30)] = RECENT_VACANCY_DAYS,
    source_id: str | None = None,
    include_excluded: bool = False,
    include_linkedin: bool = False,
    undated: bool = False,
    tier: Literal["priority", "strong", "exploratory", "lower", "review"] | None = None,
    role_scope: RoleScope | None = None,
):
    if source_id in excluded_source_ids():
        return []
    indexed_source_id = None
    if (
        source_id
        and (source := session.get(Source, source_id))
        and source.enabled
        and source.category == "ai_recruiter"
    ):
        indexed_source_id = source.id
    items = session.execute(
        vacancy_query(
            sector,
            query[:200],
            minimum,
            eligibility,
            verification,
            include_excluded,
            days=days,
            source_id=source_id,
            indexed_source_id=indexed_source_id,
            include_linkedin=include_linkedin,
            undated=undated,
            tier=tier,
            role_scope=role_scope,
        )
        .offset(max(0, offset))
        .limit(500)
    ).all()
    reviews = review_rows(session, [job for job, _ in items], settings.profile_review_model)
    evidence = cv_evidence(session, [job for job, _ in items])
    rows = []
    for job, match in items:
        row = serialized_vacancy(job, match, evidence[job.id])
        if job.source_id == "local-job-alerts":
            row["lead_source"] = "LinkedIn"
        row["action"] = assess(job, match, cv=evidence[job.id]).action
        if settings.profile_review_model:
            review = reviews.get(job.id, {})
            row.update(local_fit=review.get("fit"), assessed_scope=review.get("scope"))
        rows.append(row)
    return rows


@api.get("/api/vacancies/{vacancy_id}", dependencies=protected)
def vacancy_detail(session: DB, vacancy_id: int):
    vacancy = session.get(Vacancy, vacancy_id)
    if vacancy is None or vacancy.eligibility != GREECE_BASED:
        raise HTTPException(404)
    match = session.get(Match, vacancy_id)
    cv = cv_evidence(session, [vacancy])[vacancy.id]
    return {
        **serialized_vacancy(vacancy, match, cv),
        "preference": session.scalar(
            select(RoleFeedback.choice).where(RoleFeedback.vacancy_id == vacancy.id)
        )
        if settings.environment == "local"
        else None,
        "employer_id": vacancy.employer_id,
        "watched": session.get(CompanyWatch, vacancy.employer_id) is not None,
        "publications": related_sources(session, vacancy),
        "cv_comparison": cv,
        "assessment": asdict(assess(vacancy, match, cv=cv)),
        "seniority": vacancy.seniority,
        "scoring": match.criteria if match else {},
        "description": vacancy.description,
        "mandatory": vacancy.mandatory_qualifications,
        "preferred": vacancy.preferred_qualifications,
        "gaps": vacancy.qualification_gaps,
        "profile_review": review_rows(session, [vacancy], settings.profile_review_model).get(vacancy.id),
        "role_evidence": evidence_rows(session, [vacancy], settings.local_evidence_model).get(
            vacancy.id
        ),
        "evidence": [
            {"status": record.status, "url": record.url, "at_utc": record.at, **record.evidence}
            for record in session.scalars(
                select(Verification)
                .filter_by(vacancy_id=vacancy_id)
                .order_by(Verification.at.desc())
                .limit(20)
            )
        ],
    }


class WatchSelection(BaseModel):
    employer_ids: list[int] = Field(min_length=1)


class ReadingPosition(BaseModel):
    through_utc: datetime


@api.get("/api/watchlist", dependencies=protected)
def company_watches(session: DB):
    return {**watchlist(session), "timezone": settings.timezone}


@api.post("/api/watchlist", dependencies=protected)
def watch_companies(session: DB, selection: WatchSelection):
    ids = set(selection.employer_ids)
    try:
        add_watches(session, ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return {"watching": sorted(ids)}


@api.delete("/api/watchlist/{employer_id}", dependencies=protected)
def unwatch_company(session: DB, employer_id: int):
    remove_watch(session, employer_id)
    session.commit()
    return {"removed": employer_id}


@api.get("/api/brief", dependencies=protected)
def brief(session: DB, window: Literal["today", "unread", "week"] = "unread"):
    return daily_brief(session, window, settings.timezone)


@api.put("/api/brief/reviewed", dependencies=protected)
def mark_brief_reviewed(session: DB, reading: ReadingPosition):
    try:
        through = acknowledge(session, reading.through_utc)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return {"reviewed_through_utc": through}


@api.get("/api/employers", dependencies=protected)
def employers(session: DB, query: str = "", offset: int = 0, greek_shipping: bool = False):
    statement = select(Employer).where(
        Employer.name.icontains(query[:200], autoescape=True), visible_employer()
    )
    if greek_shipping:
        statement = statement.where(
            Employer.country.in_(("GR", "Greece")),
            Employer.sector == "maritime",
            Employer.validated_at.is_not(None),
        )
    return [
        {
            "id": e.id,
            "company": e.name,
            "sector": e.sector,
            "country": e.country,
            "website": e.website,
            "career_url": e.career_url,
            "parent_id": e.parent_id,
            "validated": e.validated_at,
        }
        for e in session.scalars(statement.order_by(Employer.name).offset(max(0, offset)).limit(500))
    ]


@api.get("/api/employers/{employer_id}/discoveries", dependencies=protected)
def employer_discoveries(session: DB, employer_id: int):
    return [
        {**record.evidence, "status": record.status, "retrieved_utc": record.created_at}
        for record in session.scalars(
            select(Discovery).where(Discovery.employer_id == employer_id, Discovery.status != "ignored")
        )
    ]


class EmployerReview(BaseModel):
    website: str
    career_url: str | None = None
    country: str | None = None
    sector: str | None = None


@api.put("/api/employers/{employer_id}", dependencies=protected)
def approve_employer(session: DB, employer_id: int, review: EmployerReview):
    try:
        company = validate_employer(session, employer_id, **review.model_dump())
        session.commit()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"validated": company.id}


def local_insights():
    if settings.environment != "local":
        raise HTTPException(403, "Discovery reviews are available on the local installation.")


insight_access = [*protected, Depends(local_insights)]


@api.get("/api/insights", dependencies=insight_access)
def discovery_insights(session: DB, days: int = 7):
    if days not in (3, 7, 30):
        raise HTTPException(422, "Choose 3, 7 or 30 days.")
    return insights.second_chance(session, settings, days)


@api.post("/api/insights/review", dependencies=insight_access, status_code=202)
def review_discovery(session: DB, tasks: BackgroundTasks, days: int = 7):
    if days not in (3, 7, 30):
        raise HTTPException(422, "Choose 3, 7 or 30 days.")
    if not discovery_enabled(settings):
        raise HTTPException(409, "Enable local discovery and local CV review first.")
    if insights.busy(session):
        return {"status": "busy"}
    tasks.add_task(discover, engine, settings, days)
    return {"status": "requested"}


@api.get("/api/insights/sources", dependencies=insight_access)
def discovery_sources(session: DB):
    return insights.sources(session, settings)


@api.get("/api/insights/outlook", dependencies=insight_access)
def hiring_outlook(session: DB):
    return insights.outlook(session, settings)


@api.get("/api/insights/feedback", dependencies=insight_access)
def personal_feedback(session: DB):
    return insights.preferences(session)


class Preference(BaseModel):
    choice: Literal["interested", "pass", "clear"]


@api.put("/api/insights/feedback/{vacancy_id}", dependencies=insight_access)
def record_feedback(session: DB, vacancy_id: int, preference: Preference):
    if not session.scalar(select(Vacancy.id).where(Vacancy.id == vacancy_id, insights.available())):
        raise HTTPException(404, "Vacancy unavailable.")
    existing = session.get(RoleFeedback, vacancy_id)
    if preference.choice == "clear":
        if existing:
            session.delete(existing)
    else:
        session.merge(RoleFeedback(vacancy_id=vacancy_id, choice=preference.choice, updated_at=utcnow()))
    session.commit()
    return {"choice": preference.choice}


@api.get("/api/radar", dependencies=protected)
def employer_radar(session: DB, days: int = 14):
    if days not in {7, 14, 30}:
        raise HTTPException(422, "Choose 7, 14 or 30 days.")
    return radar(session, days, settings.timezone, environment=settings.environment)


@api.post("/api/radar/refresh", dependencies=protected, status_code=202)
def refresh_radar(session: DB):
    feeds = {f["id"] for f in feed_status(session, settings.environment) if f["ready"]}
    if not feeds:
        return {"run_id": None, "selected": 0}
    for existing in session.scalars(
        select(SearchRun).where(SearchRun.status.in_(("queued", "running")))
    ):
        if not existing.cancel_requested and feeds.issubset(existing.selected):
            return {"run_id": existing.id, "selected": len(feeds)}
    run = enqueue(session, mode="radar_refresh", source_ids=feeds)
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected)}


class RadarCitation(BaseModel):
    employer_id: int = Field(gt=0)
    channel: str
    event: str
    sector: str
    published: date
    headline: str = Field(min_length=5, max_length=500)
    url: str = Field(max_length=2048)
    confirmed: Literal[True]


@api.post("/api/radar/announcements", dependencies=protected, status_code=201)
def save_citation(session: DB, citation: RadarCitation):
    if settings.environment != "local":
        raise HTTPException(403, "Manual citations are local only.")
    try:
        record = add_announcement(
            session, timezone=settings.timezone, **citation.model_dump(exclude={"confirmed"})
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    return {"id": record.id}


@api.delete("/api/radar/announcements/{item_id}", dependencies=protected)
def remove_citation(session: DB, item_id: int):
    item = session.get(Intelligence, item_id)
    if settings.environment != "local" or not item or item.source_id != MANUAL:
        raise HTTPException(404, "Local citation not found.")
    session.delete(item)
    session.commit()
    return {"removed": item_id}


class RadarAttribution(BaseModel):
    employer_id: int | None = Field(gt=0)


@api.put("/api/radar/announcements/{item_id}/company", dependencies=protected)
def link_signal(session: DB, item_id: int, link: RadarAttribution):
    item = session.get(Intelligence, item_id)
    source = session.get(Source, item.source_id) if item else None
    if (
        settings.environment != "local"
        or not item
        or not source
        or item.employer_id
        or source.id in excluded_source_ids()
        or not source.enabled
        or source.adapter != "news_rss"
        or source.category != CATEGORY
    ):
        raise HTTPException(404, "No editable announcement found.")
    if link.employer_id and not session.scalar(
        select(Employer.id).where(Employer.id == link.employer_id, visible_employer())
    ):
        raise HTTPException(422, "Choose a company in the registry.")
    item.inference = {
        **item.inference,
        "reviewed_employer_id": link.employer_id,
        "reviewed_at_utc": utcnow().isoformat(),
    }
    session.commit()
    return {"id": item_id, "employer_id": link.employer_id}


@api.get("/api/intelligence", dependencies=protected)
def signals(session: DB, sector: Literal["maritime", "aerospace", "energy"]):
    query = (
        select(Intelligence, Source)
        .join(Source, Intelligence.source_id == Source.id)
        .where(
            Source.id.not_in(excluded_source_ids()),
            Source.category == "sector_recruitment_signals",
            Source.sector == sector,
        )
    )
    return [
        {
            "event_type": row.event_type,
            "source_url": row.source_url,
            "published_at": row.published_at,
            "publisher": source.name,
            **row.facts,
            **row.inference,
        }
        for row, source in session.execute(
            query.order_by(Intelligence.published_at.desc().nulls_last(), Intelligence.id.desc()).limit(
                300
            )
        )
    ]


@api.get("/api/platforms", dependencies=protected)
def platforms(session: DB):
    return [
        {
            "id": source.id,
            "platform": source.name,
            "registration": entry.registration,
            "public_jobs_url": source.settings.get("options", {}).get("official_career_url"),
            "collection_enabled": source.enabled,
            "last_interaction": entry.last_interaction,
            **entry.details,
        }
        for entry, source in session.execute(
            select(RecruiterPlatform, Source)
            .join(Source)
            .where(Source.id.not_in(excluded_source_ids()))
            .order_by(Source.name)
        )
    ]


class PlatformEdit(BaseModel):
    registration: str = Field(max_length=60)
    profile_completeness: str = Field("", max_length=100)
    integration: str = Field("", max_length=200)
    latest_opportunities: str = Field("", max_length=2000)
    introductions: str = Field("", max_length=2000)
    greece_eligibility: str = Field("", max_length=200)
    compensation_model: str = Field("", max_length=200)
    engagement: str = Field("", max_length=200)
    approval_required: str = Field("", max_length=500)


@api.put("/api/platforms/{source_id}", dependencies=protected)
def edit_platform(session: DB, source_id: str, edit: PlatformEdit):
    from app.db import utcnow

    platform = session.get(RecruiterPlatform, source_id)
    if platform is None:
        raise HTTPException(404)
    platform.registration = edit.registration
    platform.details = edit.model_dump(exclude={"registration"})
    platform.last_interaction = utcnow()
    session.commit()
    return {"saved": platform.source_id}


@api.get("/api/profile", dependencies=protected)
def read_profile(session: DB):
    return {
        "profile": get_profile(session),
        "documents": [
            {"id": document.id, "filename": document.filename, "kind": document.kind}
            for document in session.scalars(select(CandidateDocument))
        ],
    }


@api.put("/api/profile", dependencies=protected)
def update_profile(session: DB, profile: Profile):
    from app.vacancies import rescore

    save_profile(session, profile)
    total = rescore(session, get_profile(session))
    session.commit()
    return {"saved": True, "vacancies_rescored": total}


@api.delete("/api/profile", dependencies=protected)
def remove_profile(session: DB):
    delete_candidate(session)
    session.commit()
    return {"deleted": True}


@api.post("/api/profile/documents/{kind}", dependencies=protected)
async def upload_document(
    session: DB, kind: Literal["cv", "portfolio"], file: Annotated[UploadFile, File()]
):
    try:
        doc = store_document(session, file.filename or "", await file.read(MAX_DOCUMENT + 1), kind)
        session.commit()
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": doc.id, "filename": doc.filename}


@api.get("/api/profile/documents/{document_id}", dependencies=protected)
def download_document(session: DB, document_id: int):
    from urllib.parse import quote

    doc = session.get(CandidateDocument, document_id)
    if not doc:
        raise HTTPException(404)
    return Response(
        doc.content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}"},
    )


@api.post("/api/mail/eml", dependencies=protected)
async def import_message(file: Annotated[UploadFile, File()]):
    try:
        parsed, inserted = store_alerts(engine, [await file.read(MAX_MESSAGE + 1)])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"parsed": parsed, "new": inserted}


@api.post("/api/mail/linkedin", dependencies=protected)
async def import_linkedin(files: Annotated[list[UploadFile], File()]):
    """Local job-alert files only. A text file can also contain pasted alert cards."""
    if not 1 <= len(files) <= 10:
        raise HTTPException(400, "Select up to ten LinkedIn alerts at a time.")
    listings = []
    empty = 0
    try:
        for file in files:
            data = await file.read(MAX_MESSAGE + 1)
            if len(data) > MAX_MESSAGE:
                raise HTTPException(400, "Each alert must be at most 3 MiB.")
            if (file.filename or "").lower().endswith(".txt"):
                jobs = linkedin_postings(data.decode("utf-8-sig"))
            else:
                jobs = parse_email(data, linkedin_only=True)
            listings.extend(jobs)
            empty += int(not jobs)
    except (ValueError, LookupError, TypeError) as exc:
        raise HTTPException(400, "Use an original EML or UTF-8 alert text.") from exc
    try:
        result = store_listings(engine, listings)
    except ValueError as exc:
        raise HTTPException(400, "Unable to import. Check the alert or retry after collection.") from exc
    return {**result, "empty_files": empty}


@api.post("/api/mail/linkedin/sync", dependencies=protected, status_code=202)
def queue_linkedin(session: DB):
    """Request a dedicated Yahoo check, without accepting credentials or folder names."""
    if not settings.linkedin_auto_import:
        raise HTTPException(400, "Local Yahoo import is not configured.")
    run = session.scalar(
        select(SearchRun).where(
            SearchRun.status.in_(("queued", "running")),
            SearchRun.cancel_requested.is_(False),
            SearchRun.scope["mode"].as_string() == "linkedin",
        )
    )
    if run is None:
        run = enqueue(session, mode="linkedin", source_ids=set())
        commit_search(session)
    return {"run_id": run.id, "status": run.status}


@api.post("/api/mail/linkedin/{vacancy_id}/close", dependencies=protected)
def mark_linkedin_closed(session: DB, vacancy_id: int):
    job = session.get(Vacancy, vacancy_id)
    if not job or job.source_id != "local-job-alerts" or job.verification_status != "indexed_only":
        raise HTTPException(404, "LinkedIn lead not found")
    identifier = job_id(job.source_url)
    if not identifier or job.requisition_id != f"linkedin:{identifier}":
        raise HTTPException(404, "LinkedIn lead not found")
    close_linkedin_lead(session, job, "user_reported_closed")
    session.commit()
    return {"id": job.id, "status": job.status}


@api.get("/api/mail/linkedin", dependencies=protected)
def linkedin_leads(session: DB, history: bool = False):
    """Keep email evidence out of the verified feed, even when titles coincide."""
    items = session.execute(
        select(Vacancy, Match, linkedin_alert_date())
        .join(Match)
        .where(linkedin_match(recent=False), ~linkedin_fresh() if history else linkedin_fresh())
        .order_by(Vacancy.first_seen.desc(), Vacancy.id.desc())
        .limit(500)
    ).all()
    if not items:
        return []
    now = utcnow()
    # This is a comparison with existing evidence only. Never fetch an alert URL
    # or merge two vacancies just because their company and title match.
    comparable: dict[tuple[int, str], Vacancy] = {}
    for candidate in session.scalars(
        select(Vacancy)
        .where(
            Vacancy.employer_id.in_({job.employer_id for job, _, _ in items}),
            Vacancy.normalized_title.in_({job.normalized_title for job, _, _ in items}),
            Vacancy.source_id != "local-job-alerts",
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status == "active",
            Vacancy.verification_status == "verified_active",
            Vacancy.last_verified.between(now - timedelta(days=7), now),
            or_(Vacancy.closing_at.is_(None), Vacancy.closing_at >= now),
            Vacancy.source_id.not_in(excluded_source_ids()),
        )
        .order_by(Vacancy.last_verified.desc(), Vacancy.id)
    ):
        comparable.setdefault((candidate.employer_id, candidate.normalized_title), candidate)
    evidence = cv_evidence(session, [job for job, _, _ in items] + list(comparable.values()))
    leads = []
    for job, match, sent in items:
        identifier = job_id(job.source_url)
        if not identifier or job.requisition_id != f"linkedin:{identifier}":
            continue
        other = comparable.get((job.employer_id, job.normalized_title))
        leads.append(
            {
                "id": job.id,
                "position": job.title,
                "company": job.company_name,
                "location": job.location,
                "linkedin_url": f"https://www.linkedin.com/jobs/view/{identifier}",
                "alert_utc": sent,
                "imported_utc": job.first_seen,
                "reason": match.criteria.get("profile_relevance"),
                "title_work_skills": evidence[job.id]["work"],
                "cv_status": evidence[job.id]["status"],
                "cv_evidence": evidence[job.id]["label"],
                "compare_url": other.source_url if other else None,
                "compare_location": other.location if other else None,
                "compare_work_skills": evidence[other.id]["work"] if other else [],
                "verification": "indexed_only",
            }
        )
    return leads


class ApplicationUpdate(BaseModel):
    status: str
    notes: str = Field("", max_length=4000)


@api.get("/api/applications", dependencies=protected)
def applications(session: DB):
    return [
        {
            "application_id": record.id,
            "vacancy_id": vacancy.id,
            "company": vacancy.company_name,
            "position": vacancy.title,
            "status": record.status,
            "notes": record.notes,
            "updated_utc": record.updated_at,
        }
        for record, vacancy in session.execute(
            select(Application, Vacancy)
            .join(Vacancy)
            .where(Vacancy.eligibility == GREECE_BASED)
            .order_by(Application.updated_at.desc())
        )
    ]


@api.put("/api/applications/{vacancy_id}", dependencies=protected)
def track(session: DB, vacancy_id: int, item: ApplicationUpdate):
    try:
        record = record_application(session, vacancy_id, item.status, item.notes)
        session.commit()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"id": record.id, "state": record.status}


@api.get("/api/applications/{application_id}/history", dependencies=protected)
def application_history(session: DB, application_id: int):
    return [
        {"status": entry.status, "notes": entry.notes, "at_utc": entry.at}
        for entry in session.scalars(
            select(ApplicationHistory)
            .join(Application, ApplicationHistory.application_id == Application.id)
            .join(Vacancy, Application.vacancy_id == Vacancy.id)
            .where(Application.id == application_id, Vacancy.eligibility == GREECE_BASED)
            .order_by(ApplicationHistory.at)
        )
    ]


class RunRequest(BaseModel):
    source_id: str | None = None
    sector: str | None = None
    due_only: bool = False
    retry_run: int | None = None


@api.post("/api/runs", dependencies=protected, status_code=202)
def queue_run(session: DB, request: RunRequest):
    if request.source_id in excluded_source_ids():
        raise HTTPException(400, "Source is outside the monitoring scope")
    run = enqueue(
        session,
        **request.model_dump(),
        settings=settings,
        mode="publisher_repair" if request.source_id else "full",
        full_registry=not (
            request.source_id or request.sector or request.due_only or request.retry_run is not None
        ),
    )
    commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected), "status": run.status}


@api.post("/api/search", dependencies=protected, status_code=202)
def search_now(session: DB):
    run = session.scalar(
        select(SearchRun)
        .where(
            SearchRun.status.in_(("queued", "running")),
            SearchRun.cancel_requested.is_(False),
            ~scheduled_search_filter(),
            whole_registry_filter(),
        )
        .order_by(SearchRun.id)
    )
    if run is None:
        run = enqueue(session, full_registry=True, mode="manual_registry", settings=settings)
        commit_search(session)
    return {"run_id": run.id, "selected": len(run.selected), "status": run.status}


@api.get("/api/runs", dependencies=protected)
def runs(session: DB, compact: bool = False):
    recent = session.scalars(select(SearchRun).order_by(SearchRun.id.desc()).limit(80)).all()
    if compact and recent:
        # The Overview only needs current work, the latest full run and last mail summary.
        keep = {recent[0].id}
        full = next(
            (
                r
                for r in recent
                if r.scope.get("full_registry")
                and not any(r.scope.get(key) for key in ("source_id", "sector", "due_only", "retry_run"))
            ),
            None,
        )
        mail = next((r for r in recent if r.scope.get("linkedin")), None)
        keep.update(r.id for r in (full, mail) if r)
        recent = [r for r in recent if r.id in keep or r.status in ("paused", "running", "queued")]
    outcomes: dict[int, dict[str, int]] = {}
    for run_id, outcome, count in session.execute(
        select(Execution.run_id, Execution.outcome, func.count(func.distinct(Execution.source_id)))
        .where(Execution.run_id.in_([item.id for item in recent]))
        .group_by(Execution.run_id, Execution.outcome)
    ):
        outcomes.setdefault(run_id, {})[outcome] = count
    return [
        {
            "id": run.id,
            "status": run.status,
            "sources": len(run.selected),
            "created_utc": run.created_at,
            "finished_utc": run.finished_at,
            "completed": sum(outcomes.get(run.id, {}).get(status, 0) for status in SUCCESS),
            "not_searched": outcomes.get(run.id, {}).get("not_attempted", 0),
            "failed_or_partial": sum(
                count
                for status, count in outcomes.get(run.id, {}).items()
                if status not in NON_FAILURE_OUTCOMES
            ),
            "cancel_requested": run.cancel_requested,
            **{key: value for key, value in run.scope.items() if not key.startswith("_")},
        }
        for run in recent
    ]


@api.post("/api/runs/resume", dependencies=protected, status_code=202)
def resume_searches(session: DB, run_ids: Annotated[list[int], Body(min_length=1, max_length=80)]):
    """Requeue the saved selections together, leaving their permissions and progress intact."""
    if len(set(run_ids)) != len(run_ids):
        raise HTTPException(422, "Each paused search can be selected once.")
    resumed = session.scalars(
        update(SearchRun)
        .where(
            SearchRun.id.in_(run_ids),
            SearchRun.status == "paused",
            SearchRun.cancel_requested.is_(False),
            SearchRun.finished_at.is_(None),
            SearchRun.scope["_paused_by"].as_string() == "operator",
            SearchRun.scope["mode"].as_string().in_(("manual_registry", "advertiser_onboarding")),
        )
        .values(status="queued")
        .returning(SearchRun.id)
        .execution_options(synchronize_session=False)
    ).all()
    if len(resumed) != len(run_ids):
        session.rollback()
        raise HTTPException(409, "The paused searches changed. Refresh Overview and try again.")
    commit_search(session)
    return {"run_ids": sorted(resumed), "status": "queued"}


@api.get("/api/runs/{run_id}/issues", dependencies=protected)
def run_issues(session: DB, run_id: int):
    if session.get(SearchRun, run_id) is None:
        raise HTTPException(404, "Collection run does not exist")
    return [
        {
            "source_id": source.id,
            "source": source.name,
            "market": source.settings.get("country"),
            "outcome": execution.outcome,
            "http_status": execution.response_status,
            "details": execution.error,
            "operational_now": is_operational(source),
            "can_retry": source.enabled
            and not is_operational(source)
            and execution.outcome == "temporarily_unavailable"
            and (not source.circuit_until or source.circuit_until <= utcnow()),
        }
        for execution, source in session.execute(
            select(Execution, Source)
            .join(Source, Execution.source_id == Source.id)
            .where(Execution.run_id == run_id, Execution.outcome.not_in(NON_FAILURE_OUTCOMES))
            .order_by(Source.name, Execution.id)
        )
    ]


@api.post("/api/runs/{run_id}/cancel", dependencies=protected)
def cancel_run(session: DB, run_id: int):
    run = session.get(SearchRun, run_id)
    if not run:
        raise HTTPException(404)
    if run.status in {"queued", "running"}:
        run.cancel_requested = True
        session.commit()
    return {"run_id": run_id, "cancel_requested": run.cancel_requested}


@api.get("/api/exports/{table}/{kind}", dependencies=protected)
def export(session: DB, table: Literal["vacancies", "sources"], kind: Literal["csv", "xlsx"]):
    if table == "sources":
        rows = source_rows(session)
    else:
        jobs = session.execute(vacancy_query().limit(50000)).all()
        evidence = cv_evidence(session, [job for job, _ in jobs])
        rows = [serialized_vacancy(job, match, evidence[job.id]) for job, match in jobs]
    content = export_table(rows, kind)
    mime = (
        "text/csv"
        if kind == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(
        content,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{table}.{kind}"'},
    )


@api.post("/api/report", dependencies=protected)
def produce_report(session: DB):
    report = generate(
        session,
        settings.timezone,
        local_model=settings.local_evidence_model,
        profile_model=settings.profile_review_model,
    )
    session.commit()
    return {"date": report.day}


@api.get("/api/report/{kind}", dependencies=protected)
def read_report(session: DB, kind: Literal["md", "html"]):
    report = generate(
        session,
        settings.timezone,
        save=False,
        local_model=settings.local_evidence_model,
        profile_model=settings.profile_review_model,
    )
    return Response(
        report.html if kind == "html" else report.markdown,
        media_type="text/html" if kind == "html" else "text/markdown",
    )


STYLE = """
*{box-sizing:border-box}body{background:#f2f5f8;color:#14263a;font:16px/1.5 system-ui;margin:0}
header{background:#0e2440;color:#fff;padding:1.75rem max(1.25rem,calc((100vw - 1200px)/2))}
header a{color:#c3e4ff;margin-right:1rem}main{max-width:1200px;margin:2rem auto;padding:0 1.25rem}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:1rem}
article,section{background:white;border:1px solid #dfe7ef;border-radius:12px;padding:1.15rem}
article strong{display:block;font-size:1.85rem;color:#087e83}section{overflow:auto}
table{width:100%;border-collapse:collapse;font-size:.95rem}th,td{text-align:left;padding:.75rem;
border-bottom:1px solid #e1eaf2}th{background:#e8f0f7}h1{margin-top:0;font-size:1.8rem}
"""


@api.get("/", response_class=HTMLResponse, dependencies=protected)
def home(session: DB, view: Literal["overview", "vacancies", "sources", "employers"] = "overview"):
    nav = "".join(
        f'<a href="/?view={route}">{label}</a>'
        for route, label in (
            ("overview", "Overview"),
            ("vacancies", "Vacancies"),
            ("sources", "Source coverage"),
            ("employers", "Employers"),
        )
    )
    if view == "overview":
        data = summary(session, settings.timezone)
        publishers = data["vacancy_publisher_coverage"]
        counts = publishers["all"]
        data.update(
            publisher_reliability=f"{counts['completed']:,} / {counts['enabled']:,}",
            publisher_reach=f"{counts['operational']:,} / {counts['registered']:,}",
            greek_reach=f"{publishers['greece']['operational']:,} / {publishers['greece']['registered']:,}",
            global_goal=publishers["goals"]["all"]["remaining"],
            greek_goal=publishers["goals"]["greece"]["remaining"],
            productive=data["weekly_publishers"]["publishers"],
            strong_week=data["weekly_publishers"]["strong"],
            priority_week=data["weekly_publishers"]["priority"],
            outside_search=counts["outside_daily_search"],
            **data["opportunity_levels"],
        )
        fields = {
            "publisher_reliability": "Enabled publishers searched successfully today",
            "publisher_reach": "Operational publishers in the registry",
            "greek_reach": "Greek publishers operational",
            "global_goal": "Additional publishers needed for 60% global coverage",
            "greek_goal": "Additional publishers needed for 90% Greek coverage",
            "productive": "Publishers with new matches in seven calendar days",
            "strong_week": "New Strong discoveries in seven calendar days",
            "priority_week": "New Priority discoveries in seven calendar days",
            "outside_search": "Publishers outside automatic search",
            "discovered": "Registered sources",
            "operational": "Operational",
            "attempted": "Attempted today",
            "successful": "Successful today",
            "new_vacancies": "Active profile matches posted in 3 days",
            "verified_active": "Verified active",
            "priority": "Priority opportunities",
            "strong": "Strong opportunities",
            "exploratory": "Exploratory opportunities",
            "new_directory_records": "New directory records",
            "intelligence_signals": "Recruitment signals",
        }
        content = (
            '<div class="grid">'
            + "".join(
                f"<article><strong>{data[field]}</strong>{label}</article>"
                for field, label in fields.items()
            )
            + "</div>"
        )
    else:
        columns: tuple[str, ...]
        if view == "vacancies":
            rows = vacancies(session, include_linkedin=True)[:100]
            for row in rows:
                if row.get("lead_source") == "LinkedIn":
                    row["verification"] = "LinkedIn email lead"
            columns = ("company", "position", "location", "tier", "score", "cv_evidence", "verification")
        elif view == "sources":
            rows = source_rows(session)
            columns = ("name", "adapter", "operational", "outcome", "last_attempt_utc", "error")
        else:
            rows, columns = employers(session), ("company", "sector", "country", "validated")
        content = (
            "<section><table><thead><tr>"
            + "".join(f"<th>{escape(key.replace('_', ' ').title())}</th>" for key in columns)
            + "</tr></thead><tbody>"
            + "".join(
                "<tr>"
                + "".join(
                    f"<td>{escape(str(row.get(key) if row.get(key) is not None else '—'))}</td>"
                    for key in columns
                )
                + "</tr>"
                for row in rows
            )
            + "</tbody></table></section>"
        )
    return (
        f"<!doctype html><meta charset=utf-8><title>ECIA</title><style>{STYLE}</style>"
        f"<header><h1>Executive Career Intelligence Agent</h1>{nav}"
        f'<a href="/api/report/html">Latest report</a></header><main>{content}</main>'
    )
