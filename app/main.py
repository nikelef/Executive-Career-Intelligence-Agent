import secrets
from dataclasses import asdict
from datetime import timedelta
from html import escape
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.orm import Session

from agents.local_evidence import evidence_rows
from agents.local_fit import cv_evidence, review_rows
from app.alert_import import close_linkedin_lead, linkedin_alert_date, linkedin_fresh, linkedin_match
from app.assessments import ACTION_ORDER, assess
from app.config import RECENT_VACANCY_DAYS, VACANCY_SCOPE_HEADER, Settings, SourceSpec
from app.db import engine_for, utcnow
from app.intelligence import validate_employer
from app.linkedin_alerts import job_id, linkedin_postings
from app.mail import MAX_MESSAGE, parse_email
from app.models import (
    Application,
    ApplicationHistory,
    CandidateDocument,
    Discovery,
    Employer,
    Execution,
    Intelligence,
    Match,
    Observation,
    OnboardingAttempt,
    RecruiterPlatform,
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
    scheduled_search_filter,
    whole_registry_filter,
)
from app.profile import (
    MAX_DOCUMENT,
    Profile,
    delete_candidate,
    get_profile,
    save_profile,
    store_document,
)
from app.ranking import GREECE_BASED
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
from app.vacancies import profile_match_filter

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
def overview(session: DB):
    data = summary(session, settings.timezone)
    data["preview_days"] = RECENT_VACANCY_DAYS
    items = session.execute(vacancy_query()).all()
    data["recent_related"] = sum(bool(match.criteria.get("related_role")) for _, match in items)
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
    return data


@api.get("/api/coverage", dependencies=protected)
def audit(session: DB, window: Literal["daily", "weekly", "monthly"] = "daily"):
    start, end, _ = local_day(settings.timezone)
    return coverage(
        session, start - timedelta(days={"daily": 0, "weekly": 6, "monthly": 29}[window]), end
    )


@api.get("/api/sources", dependencies=protected)
def sources(session: DB):
    return source_rows(session)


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
    return [
        {
            "id": entry.source_id,
            "name": source.name,
            "sector": source.sector,
            "market": source.settings.get("country"),
            "vacancy_publisher": is_vacancy_publisher(source) and not entry.shared_source_id,
            "recruiter": is_recruiter(source),
            "route_review": review_details(entry),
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
            "retry_utc": entry.next_check_at,
            "reviewed_utc": entry.reviewed_at,
        }
        for entry, source in session.execute(
            select(SourceOnboarding, Source)
            .join(Source, Source.id == SourceOnboarding.source_id)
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
    session.commit()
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
    session.commit()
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


@api.put("/api/onboarding/{source_id}/{phase}", dependencies=protected)
def review_onboarding(
    session: DB, source_id: str, phase: Literal["homepage", "feed"], approval: OnboardingApproval
):
    source = session.get(Source, source_id)
    if source is None or source_id in excluded_source_ids():
        raise HTTPException(404, "Source does not exist")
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
    role_scope: Literal["core", "related"] | None = None,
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
        statement = statement.where(
            related.is_(True) if role_scope == "related" else related.is_not(True)
        )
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
    role_scope: Literal["core", "related"] | None = None,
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
        session.commit()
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
        full_registry=not (
            request.source_id or request.sector or request.due_only or request.retry_run is not None
        ),
    )
    session.commit()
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
        run = enqueue(session, full_registry=True, mode="manual_registry")
        session.commit()
    return {"run_id": run.id, "selected": len(run.selected), "status": run.status}


@api.get("/api/runs", dependencies=protected)
def runs(session: DB):
    recent = session.scalars(select(SearchRun).order_by(SearchRun.id.desc()).limit(80)).all()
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
            publisher_goal=f"{counts['operational']:,} / {publishers['target']:,}",
            **data["opportunity_levels"],
        )
        fields = {
            "publisher_reliability": "Enabled publishers searched successfully today",
            "publisher_reach": "Operational publishers in the registry",
            "publisher_goal": "Progress toward the publisher goal",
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
