import csv
import io
from collections import Counter
from datetime import UTC, datetime, time, timedelta
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import Session

from agents.local_evidence import evidence_rows
from agents.local_fit import cv_evidence, review_rows
from app.assessments import assess
from app.config import CONFIG, RECENT_VACANCY_DAYS, UNDATED_WINDOW_DAYS, load_yaml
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
from app.publisher_metrics import GLOBAL_GOAL, GREECE_GOAL, goal, registrations_needed, weekly_publishers
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, is_operational, is_vacancy_publisher, slug
from app.vacancies import profile_match_filter


def recent_active_vacancies(
    now: datetime | None = None,
    days: int = RECENT_VACANCY_DAYS,
    *,
    indexed_source_id: str | None = None,
    undated: bool = False,
):
    now = now or utcnow()
    # A new observation can confirm an opening but cannot restart its discovery window.
    cutoff = now - timedelta(days=UNDATED_WINDOW_DAYS if undated else days)
    date_filter = (
        and_(Vacancy.published_at.is_(None), Vacancy.first_seen > cutoff, Vacancy.first_seen <= now)
        if undated
        else Vacancy.published_at.between(cutoff, now)
    )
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
        & date_filter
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


def coverage(
    session: Session, start: datetime, end: datetime, *, sources: list[Source] | None = None
) -> dict[str, Any]:
    if sources is None:
        sources = list(session.scalars(select(Source).where(Source.id.not_in(excluded_source_ids()))))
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
    attempts = session.execute(
        select(Execution.source_id, Execution.outcome, Execution.finished_at)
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

    routes = session.execute(
        select(SourceOnboarding.source_id, SourceOnboarding.status, SourceOnboarding.shared_source_id)
    ).all()
    shared = {
        source_id
        for source_id, status, target_id in routes
        if status == "shared_feed" and target_id in enabled and source_id in in_scope
    }
    operational = {source.id for source in sources if is_operational(source)}
    indexed = {source.id for source in sources if source.category == "indexed"}
    vacancy_publishers = {source.id for source in sources if is_vacancy_publisher(source)} - shared
    greek_publishers = {
        source.id
        for source in sources
        if source.id in vacancy_publishers and source.settings.get("country") == "GR"
    }

    def publisher_coverage(publishers: set[str]) -> dict[str, int | float | None]:
        completed = len(successful & publishers & enabled)
        live = publishers & operational
        return {
            "registered": len(publishers),
            "enabled": len(publishers & enabled),
            "completed": completed,
            "reliability_pct": percent(completed, len(publishers & enabled)),
            "operational": len(live),
            "operational_pct": percent(len(live), len(publishers)),
            "indexed_operational": len(live & indexed),
            "failed_after_success": len(failed_after_success & publishers & enabled),
            "outside_daily_search": len(publishers - enabled),
            "coverage_pct": percent(completed, len(publishers)),
        }

    pending = vacancy_publishers - enabled
    statuses = {sid: status for sid, status, _ in routes}

    def progress(group: set[str], target_pct: int) -> dict:
        live = len(group & operational)
        return {
            **goal(len(group), live, len(group & enabled), target_pct),
            "registrations_needed": registrations_needed(len(group), live, target_pct),
        }

    global_goal = progress(vacancy_publishers, GLOBAL_GOAL)
    greek_goal = progress(greek_publishers, GREECE_GOAL)
    outside = Counter(statuses.get(sid, "unreviewed") for sid in pending)
    return {
        "discovered": len(sources),
        "validated": sum(source.verification_status == "validated" for source in sources),
        "enabled": len(enabled),
        "operational": len(operational),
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
            "target": global_goal["target"],
            "remaining": global_goal["remaining"],
            "goals": {"all": global_goal, "greece": greek_goal},
            "milestones": [progress(vacancy_publishers, p) for p in (55, 60, 65, 70)],
            "outside_by_status": dict(outside),
            "outside_greece_by_status": dict(
                Counter(statuses.get(sid, "unreviewed") for sid in pending & greek_publishers)
            ),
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


def serialized_vacancy(vacancy: Vacancy, match: Match | None, cv: dict | None = None) -> dict[str, Any]:
    scope = None
    if match and match.criteria.get("profile_relevant"):
        scope = "related" if match.criteria.get("related_role") else "core"
        if match.criteria.get("scientific_role"):
            scope = "scientific"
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
        "employment_type": vacancy.employment_type,
        "seniority": vacancy.seniority,
        "cv_evidence": cv["label"] if cv else None,
        "cv_work_skills": cv["work"] if cv else [],
        "cv_related_work": cv["related"] if cv else [],
        "cv_project_skills": cv["projects"] if cv else [],
        "publication_date": vacancy.published_at,
        "first_seen_utc": vacancy.first_seen,
        "verification": vacancy.verification_status,
        "status": vacancy.status,
        "score": vacancy.match_score,
        "tier": match.tier if match else None,
        "role_scope": scope,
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
    onboarding = {row.source_id: row for row in session.scalars(select(SourceOnboarding))}
    for source_id, entry in onboarding.items():
        target_id = entry.shared_source_id if entry.status == "shared_feed" else None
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
        advertiser = options.get("careernet_candidate") or options.get("jobfind_candidate")
        route = onboarding.get(source.id)
        leads = discovery.get("leads") or []
        website = research.get("website_url") or source.settings.get("base_url")
        careers = research.get("careers_page") or options.get("official_career_url")
        if source.enabled:
            audit_status = "operational" if is_operational(source) else "awaiting_successful_collection"
            if (
                not is_operational(source)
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
        elif source.settings.get("access_policy") == "restricted":
            audit_status = "access_restricted"
        elif advertiser and route:
            audit_status = route.status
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
                "candidate_careers_url": (
                    route.candidate_url if advertiser and route else leads[0]["url"] if leads else None
                ),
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
                "operational": is_operational(source),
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
    sources = list(session.scalars(select(Source).where(Source.id.not_in(excluded_source_ids()))))
    weekly_total, weekly_verified, weekly_related, weekly_scientific = session.execute(
        select(
            func.count(),
            func.count().filter(Vacancy.verification_status == "verified_active"),
            func.count().filter(Match.criteria["related_role"].as_boolean().is_(True)),
            func.count().filter(Match.criteria["scientific_role"].as_boolean().is_(True)),
        )
        .select_from(Vacancy)
        .join(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            recent_active_vacancies(days=7),
            profile_match_filter(),
        )
    ).one()
    recent = session.execute(
        select(
            Match.tier,
            func.count().label("total"),
            func.count().filter(Vacancy.verification_status == "verified_active").label("verified"),
            func.count().filter(Match.gate == "eligible").label("eligible"),
        )
        .select_from(Vacancy)
        .join(Match)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            recent_active_vacancies(),
            profile_match_filter(),
        )
        .group_by(Match.tier)
    ).all()
    tiers = {row.tier: row.total for row in recent}
    return {
        **coverage(session, start, end, sources=sources),
        "weekly_publishers": weekly_publishers(session, timezone, utcnow(), registry=sources),
        "thresholds": load_yaml(CONFIG / "scoring.yaml")["thresholds"],
        "opportunity_levels": {
            level: tiers.get(level, 0) for level in ("priority", "strong", "exploratory")
        },
        "new_vacancies": sum(tiers.values()),
        "weekly_matches": weekly_total,
        "weekly_related": weekly_related,
        "weekly_scientific": weekly_scientific,
        "weekly_verified": weekly_verified,
        "undated_matches": session.scalar(
            select(func.count())
            .select_from(Vacancy)
            .join(Match)
            .where(
                Vacancy.eligibility == GREECE_BASED,
                recent_active_vacancies(undated=True),
                profile_match_filter(),
            )
        ),
        "verified_active": sum(row.verified for row in recent),
        "priority": sum(row.eligible for row in recent if row.tier == "priority"),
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
    # Optional columns can appear on any row, and dict order can differ between sources.
    fields = list(dict.fromkeys(key for row in rows for key in row))
    values = ([sanitise_cell(row.get(key, "")) for key in fields] for row in rows)
    if kind == "xlsx":
        from openpyxl import Workbook

        book = Workbook(write_only=True)
        page = book.create_sheet("ECIA")
        if fields:
            page.append(fields)
            for record in values:
                page.append(record)
        payload = io.BytesIO()
        book.save(payload)
        return payload.getvalue()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(fields)
    writer.writerows(values)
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
    progress = " ".join(
        f"{label} goal {g['percent']}% · {g['remaining']} more operational publishers needed, "
        f"including at least {g['minimum_new']} outside the enabled group."
        for label, g in (
            ("Global", publishers["goals"]["all"]),
            ("Greece", publishers["goals"]["greece"]),
        )
    )
    weekly = metrics["weekly_publishers"]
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
    comparisons = cv_evidence(session, [job for job, _ in candidates])
    reviews = review_rows(session, [job for job, _ in candidates], profile_model)
    sections = [
        (
            "Verified active vacancies",
            lambda job, match: job.verification_status == "verified_active" and match.gate == "eligible",
        ),
        (
            "Strong and priority matches on current listings",
            lambda job, match: (
                job.verification_status != "verified_active"
                and match.tier in {"priority", "strong"}
                and match.gate != "relocation_review"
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
                f"{sum(bool(row['work']) for row in comparisons.values())} have work skills also found in the selected CV.",
                f"The seven-day view in Opportunities contains {metrics['weekly_matches']} active matches, "
                f"including {metrics['weekly_verified']} directly verified. "
                f"That total includes {metrics['weekly_related']} related roles and "
                f"{metrics['weekly_scientific']} scientific and research roles.",
                f"Past 72 hours · {metrics['priority']} priority, "
                f"{metrics['opportunity_levels']['strong']} strong and "
                f"{metrics['opportunity_levels']['exploratory']} exploratory matches. "
                "Roles below the bands or awaiting review remain visible.",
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
            cv = comparisons[job.id]
            assessment = assess(job, match, end, cv=cv)
            gaps = job.qualification_gaps or []
            checks = " ".join(f"Check “{line}”" for line in assessment.checks)
            gap_note = " ".join(f"Qualification evidence needed for “{line}”" for line in gaps)
            cv_note = f"CV evidence · {cv['label']}. "
            if cv["projects"]:
                cv_note += "Independent projects · " + ", ".join(cv["projects"]) + ". "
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
            scope_note = ""
            if match.criteria.get("scientific_role"):
                scope_note = f"Scientific & research · {match.criteria.get('profile_relevance')}. "
            elif match.criteria.get("related_role"):
                scope_note = f"Related role · {match.criteria.get('profile_relevance')}. "
            rows.append(
                f"{job.company_name} — {job.title}. {job.location or 'Location unknown'}. "
                f"{scope_note}{assessment.action} · {assessment.reason} {assessment.progression} "
                f"{cv_note}{assessment.experience} {gap_note} {checks} "
                f"Eligibility {job.eligibility}. Verification {job.verification_status}. "
                f"Publication {job.published_at or 'unknown'}. First seen {job.first_seen.date()} UTC. "
                f"Match {job.match_score} ({match.tier}). "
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
                    f"Publisher reliability over 72 hours · {publishers['all']['completed']} "
                    f"of {publishers['all']['enabled']} enabled publishers completed a search.",
                    f"Current coverage · {publishers['all']['operational']} operational publishers "
                    f"of {publishers['all']['registered']} registered, including "
                    f"{publishers['greece']['operational']} of {publishers['greece']['registered']} "
                    f"publishers tagged Greece. {publishers['all']['indexed_operational']} use indexed listings. "
                    f"{progress}",
                    f"First discoveries over seven calendar days · {weekly['publishers']} publishers "
                    f"supplied {weekly['matches']} profile matches, including {weekly['strong']} Strong and "
                    f"{weekly['priority']} Priority. Historical discoveries can include closed roles.",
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
