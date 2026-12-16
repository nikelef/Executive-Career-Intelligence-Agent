import csv
import io
from datetime import UTC, datetime, time, timedelta
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from agents.local_evidence import evidence_rows
from agents.local_fit import review_rows
from app.config import RECENT_VACANCY_DAYS
from app.db import utcnow
from app.models import (
    APIUsage,
    Discovery,
    Employer,
    Execution,
    ExecutiveReport,
    Intelligence,
    Match,
    Observation,
    RecruiterPlatform,
    SearchRun,
    Source,
    SourceOnboarding,
    Vacancy,
)
from app.orchestration import SUCCESS, validated_shipping_count, whole_registry_filter
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, is_vacancy_publisher, slug
from app.vacancies import profile_match_filter


def recent_active_vacancies(
    now: datetime | None = None, days: int = RECENT_VACANCY_DAYS, *, indexed_source_id: str | None = None
):
    now = now or utcnow()
    cutoff = now - timedelta(days=days)
    newer_listing = (
        exists()
        .where(
            Execution.source_id == Observation.source_id,
            Execution.outcome.not_in(("not_attempted", "running", "interrupted")),
            Execution.started_at > Observation.last_seen,
        )
        .correlate(Observation)
    )
    current_listing = (
        exists()
        .where(
            Observation.vacancy_id == Vacancy.id,
            Observation.source_id == (indexed_source_id or Vacancy.source_id),
            Observation.last_seen >= cutoff,
            ~newer_listing,
        )
        .correlate(Vacancy)
    )
    listing_statuses: tuple[str, ...] = ("employer_listed", "recruiter_listed")
    if indexed_source_id:
        listing_statuses += ("indexed_only",)
    return (
        (Vacancy.status == "active")
        & Vacancy.source_id.not_in(excluded_source_ids())
        & Vacancy.published_at.between(cutoff, now)
        & or_(Vacancy.closing_at.is_(None), Vacancy.closing_at >= now)
        & or_(
            (Vacancy.verification_status == "verified_active") & (Vacancy.last_verified >= cutoff),
            Vacancy.verification_status.in_(listing_statuses) & current_listing,
        )
    )


def visible_employer():
    ignored = exists().where(Discovery.employer_id == Employer.id, Discovery.status == "ignored")
    greek_vacancy = exists().where(
        Vacancy.employer_id == Employer.id, Vacancy.eligibility == GREECE_BASED
    )
    return or_(~ignored, Employer.validated_at.is_not(None), greek_vacancy)


def local_day(timezone: str, now: datetime | None = None) -> tuple[datetime, datetime, str]:
    zone = ZoneInfo(timezone)
    day = (now or utcnow()).replace(tzinfo=UTC).astimezone(zone).date()
    start = datetime.combine(day, time.min, zone)
    end = datetime.combine(day + timedelta(days=1), time.min, zone)
    return (
        start.astimezone(UTC).replace(tzinfo=None),
        end.astimezone(UTC).replace(tzinfo=None),
        day.isoformat(),
    )


def coverage(session: Session, start: datetime, end: datetime) -> dict[str, Any]:
    sources = session.scalars(select(Source).where(Source.id.not_in(excluded_source_ids()))).all()
    in_scope = {source.id for source in sources}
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
            due_selections.update(in_scope.intersection(run.selected))
    attempts = session.scalars(
        select(Execution)
        .where(
            or_(
                and_(Execution.started_at >= start, Execution.started_at < end),
                and_(Execution.finished_at >= start, Execution.finished_at < end),
            ),
            Execution.outcome != "not_attempted",
            Execution.source_id.not_in(excluded_source_ids()),
        )
        .order_by(Execution.started_at, Execution.id)
    ).all()
    attempted = {item.source_id for item in attempts}
    successful = {
        item.source_id
        for item in attempts
        if item.outcome in SUCCESS and item.finished_at and start <= item.finished_at < end
    }
    latest = {item.source_id: item.outcome for item in attempts}
    last_finished = {
        item.source_id: item.outcome
        for item in attempts
        if item.finished_at and start <= item.finished_at < end and item.outcome != "interrupted"
    }
    failed_after_success = {sid for sid in successful if last_finished.get(sid) not in SUCCESS}
    partial = {key for key, value in latest.items() if value == "partial_success"} - successful
    inaccessible = {
        key
        for key, value in latest.items()
        if value not in SUCCESS | {"partial_success", "running", "interrupted"}
    } - successful
    denominator = due_selections or current_due

    def percent(numerator: int, total: int) -> float | None:
        return round(numerator * 100 / total, 2) if total else None

    shared = {
        source_id
        for source_id, target_id in session.execute(
            select(SourceOnboarding.source_id, SourceOnboarding.shared_source_id).where(
                SourceOnboarding.status == "shared_feed"
            )
        )
        if target_id in enabled and source_id in in_scope
    }
    vacancy_publishers = {source.id for source in sources if is_vacancy_publisher(source)} - shared
    greek_publishers = {
        source.id
        for source in sources
        if source.id in vacancy_publishers and source.settings.get("country") == "GR"
    }

    def publisher_coverage(publishers: set[str]) -> dict[str, int | float | None]:
        completed = len(successful & publishers & enabled)
        return {
            "registered": len(publishers),
            "enabled": len(publishers & enabled),
            "completed": completed,
            "failed_after_success": len(failed_after_success & publishers & enabled),
            "outside_daily_search": len(publishers - enabled),
            "coverage_pct": percent(completed, len(publishers)),
        }

    return {
        "discovered": len(sources),
        "validated": sum(source.verification_status == "validated" for source in sources),
        "enabled": len(enabled),
        "operational": sum(bool(source.operational_at and source.enabled) for source in sources),
        "due_now": len(current_due),
        "due": len(denominator),
        "attempted": len(attempted),
        "successful": len(successful),
        "successful_enabled": len(successful & enabled),
        "partial": len(partial),
        "inaccessible": len(inaccessible),
        "not_attempted_enabled": len(enabled - attempted),
        "not_attempted_total": len(sources) - len(attempted),
        "not_attempted_due": len(denominator - attempted),
        "coverage_due_pct": percent(len(successful & denominator), len(denominator)),
        "coverage_enabled_pct": percent(len(successful & enabled), len(enabled)),
        "coverage_registry_pct": percent(len(successful), len(sources)),
        "vacancy_publisher_coverage": {
            "all": publisher_coverage(vacancy_publishers),
            "greece": publisher_coverage(greek_publishers),
            "directories": sum(
                source.category == "directory" or source.category.endswith("_directory")
                for source in sources
            ),
            "ats_vendors": sum(source.category == "ats_provider" for source in sources),
            "shared_entries": len(shared),
        },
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
    ranked = select(
        Execution.id,
        func.row_number()
        .over(
            partition_by=Execution.source_id, order_by=(Execution.started_at.desc(), Execution.id.desc())
        )
        .label("position"),
    ).subquery()
    latest = {
        record.source_id: record
        for record in session.scalars(
            select(Execution).join(ranked, ranked.c.id == Execution.id).where(ranked.c.position == 1)
        )
    }
    sources = session.scalars(
        select(Source)
        .where(Source.id.not_in(excluded_source_ids()))
        .order_by(Source.priority.desc(), Source.name)
    ).all()
    mapped_seeds: dict[str, list[str]] = {}
    enabled = {source.id for source in sources if source.enabled}
    for source in sources:
        company = source.settings.get("options", {}).get("employer")
        if company and source.settings.get("career_url"):
            seed_id = f"seed-{slug(company)}"
            if seed_id != source.id:
                mapped_seeds.setdefault(seed_id, []).append(source.id)
    for source_id, target_id in session.execute(
        select(SourceOnboarding.source_id, SourceOnboarding.shared_source_id).where(
            SourceOnboarding.status == "shared_feed"
        )
    ):
        if target_id and target_id in enabled and source_id not in enabled:
            mapped_seeds[source_id] = [target_id]
    relevant = dict(
        session.execute(
            select(Vacancy.source_id, func.count())
            .join(Match)
            .where(
                Vacancy.eligibility == GREECE_BASED, recent_active_vacancies(), profile_match_filter()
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
        job_stats = execution.stats if execution and is_vacancy_publisher(source) else {}
        links = mapped_seeds.get(source.id, [])
        options = source.settings.get("options", {})
        research = options.get("website_research") or {}
        discovery = options.get("career_discovery") or {}
        leads = discovery.get("leads") or []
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
                "candidate_careers_url": leads[0]["url"] if leads else None,
                "career_discovery_outcome": discovery.get("outcome"),
                "career_discovery_checked_utc": discovery.get("checked_utc"),
                "career_discovery_error": discovery.get("reason"),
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
                "postings_fetched": job_stats.get("postings_fetched"),
                "postings_outside_scope": job_stats.get("postings_outside_scope"),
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
    weekly_total, weekly_verified = session.execute(
        select(func.count(), func.count().filter(Vacancy.verification_status == "verified_active"))
        .select_from(Vacancy)
        .join(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            recent_active_vacancies(days=7),
            profile_match_filter(),
        )
    ).one()
    active = (
        select(Vacancy)
        .outerjoin(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            recent_active_vacancies(),
            profile_match_filter(),
        )
    )
    salary = [
        row
        for row in session.scalars(active)
        if row.salary.get("type") == "published_base" and (row.salary.get("annual_min_eur") is not None)
    ]
    return {
        **coverage(session, start, end),
        "new_vacancies": session.scalar(select(func.count()).select_from(active.subquery())),
        "weekly_matches": weekly_total,
        "weekly_verified": weekly_verified,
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
                recent_active_vacancies(),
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
            select(func.count())
            .select_from(Intelligence)
            .join(Source)
            .where(
                Intelligence.created_at >= start,
                Source.category == "sector_recruitment_signals",
                Source.id.not_in(excluded_source_ids()),
            )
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


def generate(
    session: Session, timezone: str, *, save: bool = True, local_model: str = "", profile_model: str = ""
) -> ExecutiveReport:
    _, _, day = local_day(timezone)
    end = utcnow()
    start = end - timedelta(days=RECENT_VACANCY_DAYS)
    metrics = summary(session, timezone)
    audit = coverage(session, start, end)
    publishers = audit["vacancy_publisher_coverage"]
    latest_search = session.scalar(
        select(SearchRun)
        .where(whole_registry_filter(), SearchRun.status == "completed", SearchRun.finished_at >= start)
        .order_by(SearchRun.finished_at.desc(), SearchRun.id.desc())
        .limit(1)
    )
    onboarding = latest_search.scope.get("onboarding") if latest_search else None
    candidates = session.execute(
        select(Vacancy, Match)
        .join(Match)
        .where(
            recent_active_vacancies(end),
            Vacancy.eligibility == GREECE_BASED,
            profile_match_filter(),
            Match.gate.not_in(("excluded_title", "geography_ineligible")),
        )
        .order_by(Vacancy.match_score.desc(), Vacancy.first_seen.desc())
    ).all()
    role_evidence = evidence_rows(session, [job for job, _ in candidates], local_model)
    reviews = review_rows(session, [job for job, _ in candidates], profile_model)
    sections = [
        (
            "Verified active vacancies",
            lambda job, match: job.verification_status == "verified_active" and match.gate == "eligible",
        ),
        (
            "High-priority vacancies on active listings",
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
                f"{metrics['new_vacancies']} active Greece-based profile matches posted in the past 72 hours, "
                f"including {metrics['verified_active']} with direct vacancy verification.",
                f"The seven-day view in Vacancy Explorer contains {metrics['weekly_matches']} active matches, "
                f"including {metrics['weekly_verified']} directly verified.",
                f"{metrics['priority']} geographically eligible priority opportunities.",
                f"{metrics['operational']} operational sources across {metrics['discovered']} registered sources.",
                *(
                    [
                        f"Local CV reviews ({profile_model}) cover {len(reviews)} of {len(candidates)} matches. These assessments are advisory."
                    ]
                    if profile_model
                    else []
                ),
                *(
                    [
                        f"Local AI highlighted a source excerpt for "
                        f"{sum(bool(row['model']) for row in role_evidence.values())} current matches."
                    ]
                    if local_model
                    else []
                ),
            ],
        )
    ]
    groups = [
        (title, [(job, match) for job, match in candidates if condition(job, match)][:10])
        for title, condition in sections
    ]
    included = {job.id for _, jobs in groups for job, _ in jobs}
    groups.append(
        (
            "Other active profile matches",
            [(job, match) for job, match in candidates if job.id not in included],
        )
    )
    for title, selected in groups:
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
            signal = role_evidence.get(job.id)
            advisory = ""
            if review := reviews.get(job.id):
                advisory = f" CV fit {review['fit']} · {review['scope']} scope."
                for key, label in (
                    ("work", "Employment"),
                    ("project", "Independent project"),
                    ("cv", "CV term"),
                ):
                    if review[key]:
                        advisory += f" {label} — {review[key]}."
                if review["check"]:
                    advisory += f" Check the posting wording “{review['check']}”"
                for line in review["other_requirements"]:
                    advisory += f" “{line}”"
                advisory += " " + " ".join(review["actions"])
            excerpt = (
                f" Posting excerpt ({signal['model'] or 'keyword match'}) [{signal['topic']}] "
                f"“{signal['excerpt']}”"
                if signal
                else ""
            )
            rows.append(
                f"{job.company_name} — {job.title}. {job.location or 'Location unknown'}. "
                f"Eligibility {job.eligibility}. Verification {job.verification_status}. "
                f"Publication {job.published_at or 'unknown'}. First seen {job.first_seen.date()} UTC. "
                f"Match {job.match_score}, interval {match.lower}–{match.upper}. "
                f"Compensation {salary}. Experience {experience}. Gaps {gaps}. "
                f"Application {job.application_url or 'direct application link unavailable'}. "
                f"Job description {job.source_url}.{excerpt}{advisory}"
            )
            if save:
                job.previously_reported = True
        blocks.append((title, rows))
    blocks.extend(
        [
            (
                "Sector recruitment signals",
                [
                    f"{row.facts['headline']}. {row.event_type}. {row.inference['confidence']}. {row.source_url}"
                    for row in session.scalars(
                        select(Intelligence)
                        .join(Source)
                        .where(
                            Intelligence.created_at >= start,
                            Source.category == "sector_recruitment_signals",
                            Source.id.not_in(excluded_source_ids()),
                        )
                        .limit(30)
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
                "Detailed source coverage audit",
                [
                    f"{audit['attempted']} sources attempted, {audit['successful']} completed, "
                    f"{audit['partial']} partial and {audit['inaccessible']} inaccessible in the past 72 hours.",
                    f"{audit['not_attempted_total']} registered sources went without a collection attempt in the window.",
                    f"Successful collections covered {audit['coverage_registry_pct']}% of the full registry.",
                    f"Successful vacancy publishers numbered {publishers['all']['completed']} "
                    f"of {publishers['all']['registered']} registered publishers, including "
                    f"{publishers['greece']['completed']} of {publishers['greece']['registered']} "
                    "publishers tagged Greece.",
                    f"The registry also tracks {publishers['directories']} directories, "
                    f"{publishers['ats_vendors']} ATS vendors and {publishers['shared_entries']} "
                    "entries whose vacancy collection is shared with another source.",
                    *(
                        [
                            f"The latest full search reviewed {onboarding['registry_reviewed']} registry entries, "
                            f"attempted {onboarding['homepages_checked']} approved websites and validated "
                            f"{onboarding['feeds_validated']} of {onboarding['feeds_checked']} reviewed feeds."
                        ]
                        if onboarding
                        else []
                    ),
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
                            Execution.outcome.not_in(
                                SUCCESS | {"not_attempted", "running", "interrupted"}
                            ),
                        )
                        .order_by(Execution.started_at.desc(), Execution.id.desc())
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
    return session.merge(report) if save else report
