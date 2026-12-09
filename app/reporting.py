import csv
import io
from datetime import UTC, datetime, time, timedelta
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import (
    APIUsage,
    Discovery,
    Employer,
    Execution,
    ExecutiveReport,
    Intelligence,
    Match,
    RecruiterPlatform,
    SearchRun,
    Source,
    Vacancy,
)
from app.orchestration import SUCCESS, validated_shipping_count
from app.ranking import GREECE_BASED
from app.registry import slug
from app.vacancies import ARCHIVED_VACANCY_STATUSES, profile_match_filter


def visible_employer():
    ignored = exists().where(Discovery.employer_id == Employer.id, Discovery.status == "ignored")
    greek_vacancy = exists().where(
        Vacancy.employer_id == Employer.id, Vacancy.eligibility == GREECE_BASED
    )
    return or_(~ignored, Employer.validated_at.is_not(None), greek_vacancy)


def local_day(timezone: str) -> tuple[datetime, datetime, str]:
    zone = ZoneInfo(timezone)
    day = datetime.now(zone).date()
    start = datetime.combine(day, time.min, zone)
    end = datetime.combine(day + timedelta(days=1), time.min, zone)
    return (
        start.astimezone(UTC).replace(tzinfo=None),
        end.astimezone(UTC).replace(tzinfo=None),
        day.isoformat(),
    )


def coverage(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    sources = session.scalars(select(Source)).all()
    enabled = {source.id for source in sources if source.enabled}
    now = utcnow()
    current_due = {
        source.id
        for source in sources
        if source.enabled and (source.next_due is None or source.next_due <= now)
    }
    due_selections = set()
    for run in session.scalars(
        select(SearchRun).where(SearchRun.created_at >= start, SearchRun.created_at < end)
    ):
        if run.scope.get("due_only"):
            due_selections.update(run.selected)
    attempts = session.scalars(
        select(Execution)
        .where(Execution.started_at >= start, Execution.started_at < end)
        .order_by(Execution.started_at, Execution.id)
    ).all()
    attempted = {item.source_id for item in attempts}
    successful = {item.source_id for item in attempts if item.outcome in SUCCESS}
    latest = {item.source_id: item.outcome for item in attempts}
    partial = {key for key, value in latest.items() if value == "partial_success"} - successful
    inaccessible = {
        key
        for key, value in latest.items()
        if value not in SUCCESS | {"partial_success", "running", "interrupted"}
    } - successful
    denominator = due_selections or current_due

    def percent(numerator: int, total: int) -> float | None:
        return round(numerator * 100 / total, 2) if total else None

    return {
        "discovered": len(sources),
        "validated": sum(source.verification_status == "validated" for source in sources),
        "enabled": len(enabled),
        "operational": sum(bool(source.operational_at and source.enabled) for source in sources),
        "due_now": len(current_due),
        "due": len(denominator),
        "attempted": len(attempted),
        "successful": len(successful),
        "partial": len(partial),
        "inaccessible": len(inaccessible),
        "not_attempted_enabled": len(enabled - attempted),
        "not_attempted_total": len(sources) - len(attempted),
        "not_attempted_due": len(denominator - attempted),
        "coverage_due_pct": percent(len(successful & denominator), len(denominator)),
        "coverage_enabled_pct": percent(len(successful & enabled), len(enabled)),
        "denominator_due": "Distinct sources selected in due-only runs during this window"
        if due_selections
        else "Currently due enabled sources, because this window has no due-only selections",
        "denominator_enabled": "Current enabled registry, including sources never attempted",
        "overdue_sources": [source.name for source in sources if source.id in current_due],
    }


def serialized_vacancy(vacancy: Vacancy, match: Match | None) -> dict[str, Any]:
    return {
        "id": vacancy.id,
        "company": vacancy.company_name,
        "position": vacancy.title,
        "job_description_url": vacancy.source_url,
        "application_url": vacancy.application_url,
        "industry": vacancy.industry,
        "location": vacancy.location,
        "working_arrangement": vacancy.working_arrangement,
        "remote_eligibility": vacancy.eligibility,
        "salary": vacancy.salary,
        "publication_date": vacancy.published_at,
        "first_seen_utc": vacancy.first_seen,
        "verification": vacancy.verification_status,
        "status": vacancy.status,
        "score": vacancy.match_score,
        "score_min": match.lower if match else None,
        "score_max": match.upper if match else None,
        "tier": match.tier if match else None,
        "eligibility_gate": match.gate if match else None,
        "profile_match_reason": match.criteria.get("profile_relevance") if match else None,
        "application_status": vacancy.application_status,
        "source_url": vacancy.source_url,
    }


def source_rows(session: Session) -> list[dict]:
    latest = {}
    for record in session.scalars(select(Execution).order_by(Execution.started_at, Execution.id)):
        latest[record.source_id] = record
    sources = session.scalars(select(Source).order_by(Source.priority.desc(), Source.name)).all()
    mapped_seeds: dict[str, list[str]] = {}
    for source in sources:
        company = source.settings.get("options", {}).get("employer")
        if company and source.settings.get("career_url"):
            mapped_seeds.setdefault(f"seed-{slug(company)}", []).append(source.id)
    relevant = dict(
        session.execute(
            select(Vacancy.source_id, func.count())
            .join(Match)
            .where(
                Vacancy.eligibility == GREECE_BASED, Vacancy.status == "active", profile_match_filter()
            )
            .group_by(Vacancy.source_id)
        )
        .tuples()
        .all()
    )
    rows = []
    now = utcnow()
    for source in sources:
        execution = latest.get(source.id)
        links = mapped_seeds.get(source.id, [])
        options = source.settings.get("options", {})
        research = options.get("website_research") or {}
        website = research.get("website_url") or source.settings.get("base_url")
        careers = research.get("careers_page") or options.get("official_career_url")
        if source.enabled:
            audit_status = "operational" if source.operational_at else "awaiting_successful_collection"
            if (
                not source.operational_at
                and execution
                and execution.outcome not in {"running", "interrupted"}
            ):
                audit_status = execution.outcome
        elif links:
            audit_status = "separately_configured_feed"
        elif source.settings.get("options", {}).get("ignore_discoveries"):
            audit_status = "directory_ignored"
        elif source.id == "local-job-alerts":
            audit_status = "manual_alert_import"
        elif careers:
            audit_status = "careers_page_identified"
        elif website and not source.settings.get("career_url"):
            audit_status = "website_identified_needs_careers_url"
        else:
            audit_status = (
                "disabled" if source.settings.get("career_url") else "needs_verified_career_url"
            )
        rows.append(
            {
                "id": source.id,
                "name": source.name,
                "category": source.category,
                "sector": source.sector,
                "enabled": source.enabled,
                "priority": source.priority,
                "adapter": source.adapter,
                "audit_status": audit_status,
                "related_feed_ids": links,
                "website_url": website,
                "published_careers_page": careers,
                "website_evidence_kind": research.get("kind"),
                "website_evidence_url": research.get("evidence_url"),
                "website_recorded_utc": research.get("recorded_utc"),
                "career_url": source.settings.get("career_url"),
                "access_method": source.settings.get("collection_method"),
                "access_policy": source.settings.get("access_policy"),
                "verification": source.verification_status,
                "operational": bool(source.operational_at and source.enabled),
                "last_attempt_utc": source.last_attempt,
                "last_success_utc": source.last_success,
                "next_due_utc": source.next_due,
                "due": source.enabled and (source.next_due is None or source.next_due <= now),
                "outcome": execution.outcome if execution else "not_attempted",
                "response_status": execution.response_status if execution else None,
                "greece_based_vacancies": (
                    execution.discovered if execution and execution.stats.get("greece_only") else None
                ),
                "profile_matched_open": relevant.get(source.id, 0),
                "error": execution.error if execution else None,
            }
        )
    return rows


def summary(session: Session, timezone: str) -> dict:
    start, end, _ = local_day(timezone)
    visible = (
        select(Vacancy)
        .outerjoin(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
            profile_match_filter(),
        )
    )
    active = visible.where(Vacancy.status == "active")
    salary = [
        row
        for row in session.scalars(active)
        if row.salary.get("type") == "published_base" and (row.salary.get("annual_min_eur") is not None)
    ]
    return {
        **coverage(session, start, end),
        "new_vacancies": session.scalar(
            select(func.count()).select_from(visible.where(Vacancy.first_seen >= start).subquery())
        ),
        "verified_active": session.scalar(
            select(func.count()).select_from(
                active.where(Vacancy.verification_status == "verified_active").subquery()
            )
        ),
        "priority": session.scalar(
            select(func.count())
            .select_from(Match)
            .join(Vacancy)
            .where(
                Match.tier == "priority",
                Match.gate == "eligible",
                Vacancy.status == "active",
                Vacancy.eligibility == GREECE_BASED,
                profile_match_filter(),
            )
        ),
        "published_base_salary_with_eur_minimum": len(salary),
        "new_employers": session.scalar(
            select(func.count())
            .select_from(Employer)
            .where(Employer.created_at >= start, visible_employer())
        ),
        "new_directory_records": session.scalar(
            select(func.count())
            .select_from(Discovery)
            .where(Discovery.created_at >= start, Discovery.status != "ignored")
        ),
        "validated_greek_shipping": validated_shipping_count(session),
        "intelligence_signals": session.scalar(
            select(func.count()).select_from(Intelligence).where(Intelligence.created_at >= start)
        ),
        "ai_calls": session.scalar(
            select(func.count()).select_from(APIUsage).where(APIUsage.at >= start)
        ),
        "ai_cost_recorded_eur": session.scalar(
            select(func.sum(APIUsage.cost_eur)).where(APIUsage.at >= start)
        ),
    }


def sanitise_cell(value: Any) -> Any:
    if isinstance(value, (dict, list, tuple)):
        value = str(value)
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_table(rows: list[dict], kind: str) -> bytes:
    safe = [{key: sanitise_cell(value) for key, value in row.items()} for row in rows]
    if kind == "xlsx":
        from openpyxl import Workbook

        book = Workbook(write_only=True)
        page = book.create_sheet("ECIA")
        if safe:
            page.append(list(safe[0]))
            for row in safe:
                page.append(list(row.values()))
        payload = io.BytesIO()
        book.save(payload)
        return payload.getvalue()
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=list(safe[0]) if safe else [])
    writer.writeheader()
    writer.writerows(safe)
    return output.getvalue().encode("utf-8-sig")


def generate(session: Session, timezone: str) -> ExecutiveReport:
    start, end, day = local_day(timezone)
    metrics = summary(session, timezone)
    candidates = session.execute(
        select(Vacancy, Match)
        .join(Match)
        .where(
            Vacancy.status == "active",
            Vacancy.eligibility == GREECE_BASED,
            profile_match_filter(),
            Match.gate.not_in(("excluded_title", "geography_ineligible")),
            Match.upper >= 55,
        )
        .order_by(Vacancy.match_score.desc(), Vacancy.first_seen.desc())
        .limit(500)
    ).all()
    sections = [
        (
            "Top new verified vacancies",
            lambda job, match: (
                job.verification_status == "verified_active"
                and job.first_seen >= start
                and match.gate == "eligible"
            ),
        ),
        (
            "High-priority unverified leads",
            lambda job, match: (
                job.verification_status != "verified_active"
                and match.upper >= 70
                and match.gate != "relocation_review"
            ),
        ),
        (
            "Salary-confirmed opportunities",
            lambda job, match: (
                job.salary.get("type") == "published_base"
                and job.salary.get("annual_min_eur") is not None
            ),
        ),
        ("Maritime opportunities", lambda job, match: job.industry == "maritime"),
        ("Aerospace, defence and space opportunities", lambda job, match: job.industry == "aerospace"),
        ("Energy and environmental opportunities", lambda job, match: job.industry == "energy"),
        ("AI and technology opportunities", lambda job, match: job.industry == "technology"),
        ("Greece-based remote opportunities", lambda job, match: job.working_arrangement == "remote"),
    ]
    blocks: list[tuple[str, list[str]]] = [
        (
            "Executive summary",
            [
                f"{metrics['new_vacancies']} new Greece-based vacancies and "
                f"{metrics['verified_active']} verified active Greece-based vacancies.",
                f"{metrics['priority']} geographically eligible priority opportunities.",
                f"{metrics['operational']} operational sources across {metrics['discovered']} registered sources.",
            ],
        )
    ]
    for title, condition in sections:
        selected = [(job, match) for job, match in candidates if condition(job, match)][:10]
        rows = []
        for job, match in selected:
            salary = job.salary.get("evidence") or "Unknown"
            experience = (
                ", ".join(match.criteria.get("experience") or []) or "No direct evidence matched"
            )
            gaps = (
                ", ".join(job.qualification_gaps)
                or "No mandatory gap confirmed by the deterministic rules"
            )
            rows.append(
                f"{job.company_name} — {job.title}. {job.location or 'Location unknown'}. "
                f"Eligibility {job.eligibility}. Verification {job.verification_status}. "
                f"Publication {job.published_at or 'unknown'}. First seen {job.first_seen.date()} UTC. "
                f"Match {job.match_score}, interval {match.lower}–{match.upper}. "
                f"Compensation {salary}. Experience {experience}. Gaps {gaps}. "
                f"Application {job.application_url or 'direct application link unavailable'}. "
                f"Job description {job.source_url}."
            )
            job.previously_reported = True
        blocks.append((title, rows))
    blocks.extend(
        [
            (
                "Recruitment intelligence",
                [
                    f"{row.facts['headline']}. {row.event_type}. {row.inference['confidence']}. {row.source_url}"
                    for row in session.scalars(
                        select(Intelligence).where(Intelligence.created_at >= start).limit(30)
                    )
                ],
            ),
            (
                "Newly discovered employers",
                [
                    f"{employer.name}. {row.status}. {row.source_url}"
                    for row, employer in session.execute(
                        select(Discovery, Employer)
                        .join(Employer)
                        .where(Discovery.created_at >= start, Discovery.status != "ignored")
                        .limit(30)
                    )
                ],
            ),
            (
                "AI recruitment platform updates",
                [
                    f"{source.name}. {platform.registration}."
                    for platform, source in session.execute(
                        select(RecruiterPlatform, Source)
                        .join(Source)
                        .where(RecruiterPlatform.last_interaction >= start)
                    )
                ],
            ),
            (
                "Vacancies withdrawn or expired",
                [
                    f"{job.company_name} — {job.title}. {job.status}. {job.source_url}"
                    for job in session.scalars(
                        select(Vacancy)
                        .where(
                            Vacancy.status.in_(("expired", "withdrawn")),
                            Vacancy.updated_at >= start,
                            Vacancy.eligibility == GREECE_BASED,
                        )
                        .limit(30)
                    )
                ],
            ),
            (
                "Detailed source coverage audit",
                [
                    f"{metrics['attempted']} attempted, {metrics['successful']} successful, {metrics['partial']} partial, "
                    f"{metrics['inaccessible']} inaccessible and {metrics['not_attempted_enabled']} enabled never attempted "
                    "during this window.",
                    f"Due-source coverage {metrics['coverage_due_pct']}%. {metrics['denominator_due']}.",
                    f"Enabled-register coverage {metrics['coverage_enabled_pct']}%. {metrics['denominator_enabled']}.",
                    f"Sources due now {metrics['due_now']}.",
                ],
            ),
            (
                "Technical limitations and failed sources",
                [
                    f"{source.name}. {execution.outcome}. {execution.error or 'See source execution detail'}."
                    for execution, source in session.execute(
                        select(Execution, Source)
                        .join(Source)
                        .where(
                            Execution.started_at >= start,
                            Execution.started_at < end,
                            Execution.outcome.not_in(SUCCESS),
                        )
                        .limit(100)
                    )
                ],
            ),
        ]
    )
    markdown = [f"# ECIA executive report · {day}", ""]
    markup = [
        "<!doctype html><meta charset=utf-8><title>ECIA executive report</title>",
        "<style>body{max-width:65rem;margin:3rem auto;padding:0 1rem;font:16px/1.6 system-ui;color:#17233a}"
        "h1,h2{color:#143659}</style>",
        f"<h1>ECIA executive report · {day}</h1>",
    ]
    for title, rows in blocks:
        rows = rows or ["No qualifying records in this view."]
        markdown.extend([f"## {title}", "", *[f"- {row.replace(chr(10), ' ')}" for row in rows], ""])
        markup.extend(
            [f"<h2>{escape(title)}</h2><ul>", *[f"<li>{escape(row)}</li>" for row in rows], "</ul>"]
        )
    report = ExecutiveReport(
        day=day, markdown="\n".join(markdown), html="\n".join(markup), generated_at=utcnow()
    )
    return session.merge(report)
