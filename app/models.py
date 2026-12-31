from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db import utcnow


class Base(DeclarativeBase):
    pass


class Source(Base):
    __tablename__ = "sources"
    id: Mapped[str] = mapped_column(String(160), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(60), index=True)
    sector: Mapped[str] = mapped_column(String(60), index=True)
    adapter: Mapped[str] = mapped_column(String(40))
    priority: Mapped[int]
    enabled: Mapped[bool] = mapped_column(index=True)
    verification_status: Mapped[str] = mapped_column(String(40), index=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSON)
    last_attempt: Mapped[datetime | None]
    last_success: Mapped[datetime | None]
    last_failure: Mapped[datetime | None]
    next_due: Mapped[datetime | None] = mapped_column(index=True)
    operational_at: Mapped[datetime | None]
    consecutive_failures: Mapped[int] = mapped_column(default=0)
    circuit_until: Mapped[datetime | None]


class SourcePolicy(Base):
    __tablename__ = "source_policies"
    source_id: Mapped[str] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    access: Mapped[str] = mapped_column(String(40))
    allowed_hosts: Mapped[list[str]] = mapped_column(JSON)
    reviewed_at: Mapped[datetime | None]
    notes: Mapped[str] = mapped_column(Text, default="")


class SourceOnboarding(Base):
    __tablename__ = "source_onboarding"
    source_id: Mapped[str] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(40), index=True)
    reason: Mapped[str] = mapped_column(Text)
    website_url: Mapped[str | None] = mapped_column(Text)
    candidate_url: Mapped[str | None] = mapped_column(Text)
    shared_source_id: Mapped[str | None] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    homepage_approval: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    feed_approval: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    disposition: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    activated_at: Mapped[datetime | None]
    next_check_at: Mapped[datetime | None]
    reviewed_at: Mapped[datetime | None]


class OnboardingAttempt(Base):
    __tablename__ = "source_onboarding_attempts"
    __table_args__ = (
        UniqueConstraint("run_id", "source_id", "phase", name="uq_onboarding_run_source_phase"),
        Index("ix_onboarding_attempt_source_at", "source_id", "checked_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"))
    run_id: Mapped[int] = mapped_column(ForeignKey("search_runs.id", ondelete="CASCADE"), index=True)
    phase: Mapped[str] = mapped_column(String(20))
    outcome: Mapped[str] = mapped_column(String(40))
    url: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSON)
    checked_at: Mapped[datetime] = mapped_column(default=utcnow)


class Employer(Base):
    __tablename__ = "employers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    normalized_name: Mapped[str] = mapped_column(String(300), unique=True)
    country: Mapped[str | None] = mapped_column(String(40), index=True)
    sector: Mapped[str | None] = mapped_column(String(60), index=True)
    website: Mapped[str | None] = mapped_column(Text)
    career_url: Mapped[str | None] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("employers.id"))
    validated_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class EmployerAlias(Base):
    __tablename__ = "employer_aliases"
    alias: Mapped[str] = mapped_column(String(300), primary_key=True)
    employer_id: Mapped[int] = mapped_column(ForeignKey("employers.id", ondelete="CASCADE"))


class CompanyWatch(Base):
    __tablename__ = "company_watches"
    employer_id: Mapped[int] = mapped_column(
        ForeignKey("employers.id", ondelete="CASCADE"), primary_key=True
    )
    added_at: Mapped[datetime] = mapped_column(default=utcnow)


class BriefCheckpoint(Base):
    __tablename__ = "brief_checkpoints"
    id: Mapped[int] = mapped_column(primary_key=True)
    reviewed_through: Mapped[datetime]


class Vacancy(Base):
    __tablename__ = "vacancies"
    __table_args__ = (
        Index("ix_vacancy_identity", "employer_id", "normalized_title", "location"),
        Index("ix_vacancy_score_status", "match_score", "status"),
        Index("ix_vacancy_recent", "eligibility", "status", "published_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    employer_id: Mapped[int] = mapped_column(ForeignKey("employers.id"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"))
    company_name: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(500))
    normalized_title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str] = mapped_column(Text, default="")
    description_hash: Mapped[str] = mapped_column(String(64), index=True)
    location: Mapped[str | None] = mapped_column(String(500))
    country: Mapped[str | None] = mapped_column(String(40))
    working_arrangement: Mapped[str | None] = mapped_column(String(80))
    eligibility: Mapped[str] = mapped_column(String(80), index=True)
    employment_type: Mapped[str | None] = mapped_column(String(80))
    seniority: Mapped[str | None] = mapped_column(String(80))
    industry: Mapped[str | None] = mapped_column(String(80), index=True)
    source_url: Mapped[str] = mapped_column(Text)
    canonical_url: Mapped[str] = mapped_column(Text)
    application_url: Mapped[str | None] = mapped_column(Text)
    requisition_id: Mapped[str | None] = mapped_column(String(200), index=True)
    published_at: Mapped[datetime | None]
    closing_at: Mapped[datetime | None]
    first_seen: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    last_seen: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    last_verified: Mapped[datetime | None]
    salary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    mandatory_qualifications: Mapped[list[str]] = mapped_column(JSON, default=list)
    preferred_qualifications: Mapped[list[str]] = mapped_column(JSON, default=list)
    qualification_gaps: Mapped[list[str]] = mapped_column(JSON, default=list)
    match_score: Mapped[float | None]
    verification_status: Mapped[str] = mapped_column(
        String(40), default="verification_pending", index=True
    )
    status: Mapped[str] = mapped_column(String(40), default="active", index=True)
    previously_reported: Mapped[bool] = mapped_column(default=False)
    application_status: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Observation(Base):
    __tablename__ = "vacancy_observations"
    __table_args__ = (
        UniqueConstraint("source_id", "identity", "payload_hash"),
        Index("ix_observation_current", "vacancy_id", "source_id", "last_seen"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    identity: Mapped[str] = mapped_column(String(64))
    payload_hash: Mapped[str] = mapped_column(String(64))
    retrieved_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(default=utcnow)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)


class VacancyHistory(Base):
    __tablename__ = "vacancy_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id"), index=True)
    event: Mapped[str] = mapped_column(String(40))
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    changes: Mapped[dict[str, Any]] = mapped_column(JSON)


class Verification(Base):
    __tablename__ = "verifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id"), index=True)
    status: Mapped[str] = mapped_column(String(40))
    url: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class SearchRun(Base):
    __tablename__ = "search_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[dict[str, Any]] = mapped_column(JSON)
    selected: Mapped[list[str]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(40), index=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class Execution(Base):
    __tablename__ = "source_executions"
    __table_args__ = (
        Index("ix_execution_run_source", "run_id", "source_id"),
        Index("ix_execution_newer", "source_id", "started_at", "outcome"),
        Index("ix_execution_finished", "finished_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("search_runs.id"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    outcome: Mapped[str] = mapped_column(String(60), index=True)
    started_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    finished_at: Mapped[datetime | None]
    discovered: Mapped[int] = mapped_column(default=0)
    inserted: Mapped[int] = mapped_column(default=0)
    response_status: Mapped[int | None]
    error: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Lease(Base):
    __tablename__ = "execution_leases"
    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    owner: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(index=True)


class HttpCache(Base):
    __tablename__ = "http_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    etag: Mapped[str | None] = mapped_column(Text)
    modified: Mapped[str | None] = mapped_column(Text)
    body: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str | None] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Candidate(Base):
    __tablename__ = "candidates"
    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(64))
    profile: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Qualification(Base):
    __tablename__ = "candidate_qualifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("candidates.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(300))
    evidence: Mapped[str | None] = mapped_column(Text)
    verified: Mapped[bool] = mapped_column(default=False)


class CandidateDocument(Base):
    __tablename__ = "candidate_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("candidates.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(40))
    filename: Mapped[str] = mapped_column(String(255))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Match(Base):
    __tablename__ = "match_scores"
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id"), primary_key=True)
    profile_version: Mapped[str] = mapped_column(String(64))
    criteria: Mapped[dict[str, Any]] = mapped_column(JSON)
    lower: Mapped[float]
    upper: Mapped[float]
    tier: Mapped[str] = mapped_column(String(50))
    gate: Mapped[str] = mapped_column(String(80))
    evaluated_at: Mapped[datetime] = mapped_column(default=utcnow)


class RoleFeedback(Base):
    __tablename__ = "role_feedback"
    vacancy_id: Mapped[int] = mapped_column(
        ForeignKey("vacancies.id", ondelete="CASCADE"), primary_key=True
    )
    choice: Mapped[str] = mapped_column(String(20))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class DiscoveryReview(Base):
    __tablename__ = "discovery_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(String(150))
    days: Mapped[int]
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(24))
    totals: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AIAnalysis(Base):
    __tablename__ = "ai_analyses"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id"), index=True)
    task: Mapped[str] = mapped_column(String(50))
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(150))
    analysis: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class APIUsage(Base):
    __tablename__ = "api_usage"
    id: Mapped[int] = mapped_column(primary_key=True)
    vacancy_id: Mapped[int | None] = mapped_column(ForeignKey("vacancies.id"))
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(150))
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cost_eur: Mapped[float | None]
    at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class Intelligence(Base):
    __tablename__ = "recruitment_intelligence"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"))
    employer_id: Mapped[int | None] = mapped_column(ForeignKey("employers.id"))
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    published_at: Mapped[datetime | None]
    source_url: Mapped[str] = mapped_column(Text)
    facts: Mapped[dict[str, Any]] = mapped_column(JSON)
    inference: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class Discovery(Base):
    __tablename__ = "directory_discoveries"
    __table_args__ = (UniqueConstraint("employer_id", "source_id", "source_url_hash"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    employer_id: Mapped[int] = mapped_column(ForeignKey("employers.id"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"))
    source_url_hash: Mapped[str] = mapped_column(String(64))
    source_url: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(40), default="pending")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class RecruiterContact(Base):
    __tablename__ = "recruiter_contacts"
    id: Mapped[int] = mapped_column(primary_key=True)
    employer_id: Mapped[int | None] = mapped_column(ForeignKey("employers.id"))
    name: Mapped[str] = mapped_column(String(200))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class RecruiterPlatform(Base):
    __tablename__ = "recruiter_platforms"
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), primary_key=True)
    registration: Mapped[str] = mapped_column(String(60), default="unknown")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_interaction: Mapped[datetime | None]


class Application(Base):
    __tablename__ = "applications"
    id: Mapped[int] = mapped_column(primary_key=True)
    vacancy_id: Mapped[int] = mapped_column(ForeignKey("vacancies.id"), unique=True)
    status: Mapped[str] = mapped_column(String(40))
    notes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class ApplicationHistory(Base):
    __tablename__ = "application_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(40))
    notes: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(120), unique=True)
    channel: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(40))
    at: Mapped[datetime] = mapped_column(default=utcnow)


class ScheduledAction(Base):
    __tablename__ = "scheduled_actions"
    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    last_completed: Mapped[datetime]


class ExecutiveReport(Base):
    __tablename__ = "executive_reports"
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    markdown: Mapped[str] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text)
    generated_at: Mapped[datetime] = mapped_column(default=utcnow)
