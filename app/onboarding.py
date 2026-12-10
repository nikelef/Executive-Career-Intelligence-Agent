import asyncio
import re
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.career_discovery import DISCOVERY_ACTION, Target, check_homepage
from app.config import CONFIG, SourceSpec, load_yaml
from app.db import utcnow
from app.models import OnboardingAttempt, ScheduledAction, SearchRun, Source, SourceOnboarding
from app.registry import save_source, slug
from app.source_websites import WebsiteLead, apply_website, website_host
from collectors.http import CollectionError, PublicHTTP, canonical_host_pair
from collectors.registry import ADAPTERS

RESTRICTED = {"access_prohibited", "authentication_required", "subscription_required"}
RETRYABLE = {"rate_limited", "temporarily_unavailable"}
NON_JOB_CATEGORIES = {
    "ai_recruiter",
    "ats_provider",
    "source_discovery_service",
    "corporate_intelligence",
    "venture_directory",
    "maritime_directory",
    "aerospace_directory",
    "energy_directory",
    "directory",
}


def public_url(value: str) -> str:
    if not website_host(value) or urlsplit(value).fragment:
        raise ValueError("Use a public HTTPS or HTTP URL without a fragment or credentials")
    return value


def board_spec(source: Source, board_url: str, evidence_url: str) -> SourceSpec:
    board = urlsplit(public_url(board_url))
    public_url(evidence_url)
    if board.scheme != "https":
        raise ValueError("Reviewed applicant tracking boards must use HTTPS")
    host = board.hostname or ""
    tenant = board.path.strip("/")
    is_tenant = bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", tenant))
    if host == "apply.workable.com" and is_tenant:
        adapter, endpoint = "workable_widget", f"https://{host}/api/v1/widget/accounts/{tenant}"
    elif host in {"jobs.lever.co", "jobs.eu.lever.co"} and is_tenant:
        api_host = host.replace("jobs.", "api.", 1)
        adapter, endpoint = "lever", f"https://{api_host}/v0/postings/{tenant}"
    elif (
        host in {"boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io"}
        and is_tenant
    ):
        adapter, endpoint = (
            "greenhouse",
            f"https://boards-api.greenhouse.io/v1/boards/{tenant}/jobs?content=true",
        )
    elif host == "jobs.ashbyhq.com" and is_tenant:
        adapter, endpoint = "ashby", f"https://api.ashbyhq.com/posting-api/job-board/{tenant}"
    elif host.endswith(".recruitee.com") and host.count(".") == 2 and not tenant:
        adapter, endpoint = "recruitee", f"https://{host}/api/offers/"
    else:
        raise ValueError(
            "Use the employer's public Workable, Lever, Greenhouse, Ashby or Recruitee board URL"
        )
    hosts = {host, urlsplit(endpoint).hostname or ""}
    if adapter == "greenhouse":
        hosts.update({"boards.greenhouse.io", "job-boards.greenhouse.io"})
    category = (
        "employer"
        if source.category.endswith("_employer") or source.category in NON_JOB_CATEGORIES
        else source.category
    )
    return SourceSpec.model_validate(
        {
            **source.settings,
            "category": category,
            "name": source.name,
            "base_url": source.settings.get("base_url") or f"https://{host}{board.path}",
            "career_url": endpoint,
            "collection_method": "Reviewed public applicant tracking feed",
            "adapter": adapter,
            "enabled": True,
            "requires_authentication": False,
            "requires_subscription": False,
            "access_policy": "approved_public",
            "allowed_hosts": sorted(hosts),
            "schedule": "priority_sources",
            "notes": f"Public board approval evidence: {evidence_url}",
            "options": {
                **source.settings.get("options", {}),
                "employer": source.name,
                "official_career_url": board_url,
            },
        }
    )


def get_entry(session: Session, source: Source) -> SourceOnboarding:
    entry = session.get(SourceOnboarding, source.id)
    if entry is None:
        entry = SourceOnboarding(
            source_id=source.id, status="unreviewed", reason="Registry review pending"
        )
        session.add(entry)
    return entry


def approve_homepage(session: Session, source: Source, url: str, evidence: str) -> SourceOnboarding:
    if source.enabled:
        raise ValueError("This source already has a daily collection configuration")
    public_url(url)
    public_url(evidence)
    entry = get_entry(session, source)
    apply_website(source, WebsiteLead(source.name, url, evidence, source.name, "first_party"))
    entry.homepage_approval = {"url": url, "evidence_url": evidence, "at_utc": utcnow().isoformat()}
    entry.disposition = None
    entry.website_url = url
    entry.next_check_at = None
    entry.status = "discovery_ready"
    entry.reason = "Reviewed homepage will be inspected on the next full search"
    return entry


def approve_feed(session: Session, source: Source, url: str, evidence: str) -> SourceOnboarding:
    if source.enabled:
        raise ValueError("This source already has a daily collection configuration")
    board_spec(source, url, evidence)
    entry = get_entry(session, source)
    entry.feed_approval = {"board_url": url, "evidence_url": evidence, "at_utc": utcnow().isoformat()}
    entry.disposition = None
    entry.candidate_url = url
    entry.next_check_at = None
    entry.activated_at = None
    entry.status = "validation_ready"
    entry.reason = "Reviewed public feed will be tested on the next full search"
    return entry


def classify(
    source: Source, entry: SourceOnboarding, discovery: dict, shared: str | None
) -> tuple[str, str]:
    options = source.settings.get("options", {})
    if options.get("ignore_discoveries"):
        return "excluded", "This directory is intentionally excluded from vacancy searches"
    if source.enabled:
        if source.verification_status in RESTRICTED:
            return (
                "access_restricted",
                f"Daily collection reports {source.verification_status.replace('_', ' ')}",
            )
        if source.verification_status == "partial":
            return "daily_partial", "Review the partial collection outcome in Source Coverage"
        if source.operational_at:
            return "daily_operational", "A live vacancy or source collection has succeeded"
        return "daily_configured", "Daily source is enabled and awaiting a completed collection"
    if shared:
        return "shared_feed", "A separately configured source covers this organisation or board"
    if entry.disposition:
        if entry.disposition["status"] == "shared_feed":
            return "feed_review", "The previously linked source is currently unavailable"
        return entry.disposition["status"], entry.disposition["reason"]
    if source.id == "local-job-alerts" or source.settings.get("access_policy") == "manual":
        return "manual_alert", "Use the configured alert import or manual review workflow"
    if entry.activated_at or source.settings.get("career_url"):
        return "disabled", "Review the existing disabled collection configuration"
    if entry.feed_approval:
        if entry.status in {"validation_blocked", "validation_retry"}:
            return entry.status, entry.reason
        return "validation_ready", "Reviewed public feed will be tested on the next full search"
    approved_at = (entry.homepage_approval or {}).get("at_utc")
    if approved_at and approved_at != discovery.get("approval_at_utc"):
        return "discovery_ready", "Reviewed homepage will be inspected on the next full search"
    if entry.candidate_url:
        return "feed_review", "Review the careers link, collection method and access policy"
    if source.category in NON_JOB_CATEGORIES and not entry.homepage_approval:
        return "review_source_type", "Identify a vacancy feed or classify this as an intelligence source"
    if (
        entry.status == "discovery_blocked"
        and entry.homepage_approval
        and "canonical_redirects" not in discovery
    ):
        host = urlsplit(entry.homepage_approval["url"]).hostname or ""
        redirect = re.fullmatch(r"Destination host (\S+) is outside source policy", entry.reason)
        if (
            redirect and canonical_host_pair(host, redirect[1])
        ) or entry.reason == "robots.txt redirects off origin":
            return "discovery_ready", "Retry the reviewed homepage with canonical redirect support"
    if discovery and entry.status in {"discovery_checked", "discovery_blocked"}:
        return entry.status, entry.reason
    if entry.homepage_approval:
        return "discovery_ready", "Reviewed homepage is available for careers-link discovery"
    if entry.website_url:
        return "review_website", "Confirm the official website and its access terms before discovery"
    return "find_website", "Identify an official website and record supporting evidence"


def sync_registry(session: Session, selected: set[str] | None = None) -> list[SourceOnboarding]:
    """Reconcile the queue against the live register and load individually approved inputs."""
    discovery_config = load_yaml(CONFIG / "career_discovery.yaml")
    onboarding_config = load_yaml(CONFIG / "onboarding.yaml")
    approvals = onboarding_config["approved_boards"]
    shared_routes = onboarding_config.get("shared_routes", {})
    sources = session.scalars(select(Source).order_by(Source.priority.desc(), Source.id)).all()
    enabled_ids = {source.id for source in sources if source.enabled}
    existing = {row.source_id: row for row in session.scalars(select(SourceOnboarding))}
    mapped: dict[str, str] = {}
    configured_urls: dict[str, str] = {}
    for source in sources:
        if source.enabled and (url := source.settings.get("career_url")):
            options = source.settings.get("options", {})
            if employer := options.get("employer"):
                mapped.setdefault(f"seed-{slug(employer)}", source.id)
            if not options.get("department_prefixes"):
                configured_urls[url.rstrip("/")] = source.id
    now = utcnow()
    entries = []
    for source in sources:
        if selected is not None and source.id not in selected:
            continue
        entry = existing.get(source.id)
        if entry is None:
            entry = SourceOnboarding(
                source_id=source.id, status="unreviewed", reason="Registry review pending"
            )
            session.add(entry)
        options = source.settings.get("options", {})
        research = options.get("website_research") or {}
        discovery = options.get("career_discovery") or {}
        leads = discovery.get("leads") or []
        entry.website_url = research.get("website_url") or source.settings.get("base_url")
        entry.candidate_url = (
            (entry.feed_approval or {}).get("board_url")
            or options.get("official_career_url")
            or research.get("careers_page")
            or (leads[0]["url"] if leads else None)
        )
        shared = mapped.get(source.id) if not entry.disposition else None
        route = entry.disposition or shared_routes.get(source.id, {})
        declared = route.get("shared_source_id")
        if declared in enabled_ids:
            shared = declared
            entry.candidate_url = route.get("evidence_url") or entry.candidate_url
        if shared == source.id:
            shared = None
        if (approval := entry.feed_approval) and not entry.disposition:
            spec = board_spec(source, approval["board_url"], approval["evidence_url"])
            shared = shared or configured_urls.get((spec.career_url or "").rstrip("/"))
        if shared == source.id:
            shared = None
        if not source.enabled and not shared and not source.settings.get("career_url"):
            confirmed_home = discovery_config.get("sites", {}).get(source.id)
            if (
                not entry.homepage_approval
                and confirmed_home
                and (entry.website_url or "").rstrip("/") == confirmed_home.rstrip("/")
            ):
                entry.homepage_approval = {"url": confirmed_home, "evidence_url": confirmed_home}
            if (
                source.id in approvals
                and not entry.disposition
                and not entry.feed_approval
                and not entry.activated_at
            ):
                configured = approvals[source.id]
                board_spec(source, configured["board_url"], configured["evidence_url"])
                entry.feed_approval = dict(configured)
                entry.candidate_url = configured["board_url"]
                entry.next_check_at = None
        entry.shared_source_id = shared if not source.enabled else None
        entry.status, entry.reason = classify(source, entry, discovery, entry.shared_source_id)
        entry.reviewed_at = now
        entries.append(entry)
    session.flush()
    return entries


@dataclass(frozen=True)
class Check:
    phase: str
    spec: SourceSpec
    url: str
    approval: dict


async def inspect(client: PublicHTTP, check: Check) -> tuple[str, str | None, dict]:
    if check.phase == "homepage":
        evidence = await check_homepage(client, Target(check.spec.source_id, check.url, check.spec))
        return evidence["outcome"], evidence.get("reason"), evidence
    try:
        result = await ADAPTERS[check.spec.adapter].validate(client, check.spec)
    except CollectionError as exc:
        return (
            exc.outcome,
            str(exc),
            {
                "http_status": exc.status,
                "canonical_redirects": client.redirect_evidence(check.spec.source_id),
            },
        )
    complete_metadata = sum(
        bool(job.published_at and (job.location or job.country) and job.url) for job in result.postings
    )
    evidence = {
        "http_status": result.response_status,
        "postings": len(result.postings),
        "postings_with_date_location_url": complete_metadata,
        "pages": result.pages,
        "canonical_redirects": client.redirect_evidence(check.spec.source_id),
    }
    if result.rejected or result.partial_reason:
        return "parser_failure", result.partial_reason or f"{result.rejected} invalid records", evidence
    if result.postings and not complete_metadata:
        return "missing_metadata", "No posting supplied a date, work location and a job URL", evidence
    return "validated", None, evidence


def pending_checks(session: Session, run: SearchRun) -> tuple[int, list[Check]]:
    entries = sync_registry(session, set(run.selected))
    attempted = {
        (source_id, phase)
        for source_id, phase in session.execute(
            select(OnboardingAttempt.source_id, OnboardingAttempt.phase).where(
                OnboardingAttempt.run_id == run.id
            )
        )
    }
    checks = []
    now = utcnow()
    for entry in entries:
        if entry.next_check_at and entry.next_check_at > now:
            continue
        source = session.get(Source, entry.source_id)
        if not source:
            continue
        if entry.feed_approval and entry.status in {"validation_ready", "validation_retry"}:
            approval = entry.feed_approval
            spec = board_spec(source, approval["board_url"], approval["evidence_url"])
            if (source.id, "feed") not in attempted and spec.career_url:
                checks.append(Check("feed", spec, spec.career_url, approval))
        elif entry.homepage_approval and entry.status in {"discovery_ready", "discovery_checked"}:
            url = entry.homepage_approval["url"]
            if (
                (source.id, "homepage") not in attempted
                and (entry.website_url or "").rstrip("/") == url.rstrip("/")
                and website_host(url)
            ):
                spec = SourceSpec(
                    source_id=source.id,
                    name=source.name,
                    country=source.settings.get("country"),
                    access_policy="approved_public",
                    allowed_hosts=[urlsplit(url).hostname or ""],
                    rate_limit=0.5,
                    max_concurrency=1,
                )
                checks.append(Check("homepage", spec, url, entry.homepage_approval))
    checks.sort(key=lambda check: check.spec.country != "GR")
    return len(entries), checks


def store_check(
    session: Session, run_id: int, check: Check, outcome: str, reason: str | None, details: dict
) -> None:
    entry = session.get(SourceOnboarding, check.spec.source_id)
    source = session.get(Source, check.spec.source_id)
    now = utcnow()
    session.add(
        OnboardingAttempt(
            run_id=run_id,
            source_id=check.spec.source_id,
            phase=check.phase,
            outcome=outcome,
            url=check.url,
            reason=reason,
            details=details,
            checked_at=now,
        )
    )
    run = session.get(SearchRun, run_id)
    if not source or not entry or source.enabled or entry.disposition or not run or run.cancel_requested:
        return
    if check.phase == "homepage":
        approval = entry.homepage_approval or {}
        if approval != check.approval or (entry.website_url or "").rstrip("/") != check.url.rstrip("/"):
            return
        options = source.settings.get("options", {})
        source.settings = {
            **source.settings,
            "options": {
                **options,
                "career_discovery": {**details, "approval_at_utc": approval.get("at_utc")},
            },
        }
        leads = details.get("leads") or []
        entry.candidate_url = leads[0]["url"] if leads else None
        entry.status = (
            "feed_review"
            if leads
            else ("discovery_blocked" if outcome in RESTRICTED else "discovery_checked")
        )
        entry.reason = reason or (
            "Review the discovered careers link" if leads else "No careers link found"
        )
        entry.next_check_at = now + timedelta(days=1) if outcome in RETRYABLE else None
    else:
        approval = entry.feed_approval or {}
        if approval != check.approval or source.settings.get("career_url"):
            return
        if outcome == "validated":
            existing_feed = next(
                (
                    other
                    for other in session.scalars(
                        select(Source).where(Source.enabled.is_(True), Source.id != source.id)
                    )
                    if (other.settings.get("career_url") or "").rstrip("/") == check.url.rstrip("/")
                    and not other.settings.get("options", {}).get("department_prefixes")
                ),
                None,
            )
            if existing_feed:
                entry.shared_source_id = existing_feed.id
                entry.status = "shared_feed"
                entry.reason = "This feed is already collected by another source"
                return
            current_options = source.settings.get("options", {})
            spec = check.spec.model_copy(update={"options": {**current_options, **check.spec.options}})
            save_source(session, spec)
            entry.activated_at = now
            entry.status = "daily_configured"
            entry.reason = "Public feed validated and enabled for this search"
            entry.next_check_at = None
        else:
            entry.status = "validation_retry" if outcome in RETRYABLE else "validation_blocked"
            entry.reason = f"{outcome.replace('_', ' ')}. {reason or 'Review the feed configuration'}"
            entry.next_check_at = now + timedelta(days=1) if outcome in RETRYABLE else None


async def advance_registry(engine: Engine, client: PublicHTTP, run_id: int) -> None:
    """Review all selected rows and perform individually authorised onboarding checks."""
    with Session(engine) as session, session.begin():
        run = session.get(SearchRun, run_id)
        if not run or run.cancel_requested:
            return
        reviewed, checks = pending_checks(session, run)
    limit = asyncio.Semaphore(client.settings.http_concurrency)

    async def perform(check: Check) -> None:
        async with limit:
            with Session(engine) as session:
                run = session.get(SearchRun, run_id)
                if not run or run.cancel_requested:
                    return
            try:
                outcome, reason, details = await inspect(client, check)
            except (ValueError, TypeError, KeyError) as exc:
                outcome, reason, details = "parser_failure", type(exc).__name__, {}
            with Session(engine) as session, session.begin():
                store_check(session, run_id, check, outcome, reason, details)

    await asyncio.gather(*(perform(check) for check in checks))
    with Session(engine) as session, session.begin():
        run = session.get(SearchRun, run_id)
        if run:
            attempts = session.scalars(
                select(OnboardingAttempt).where(OnboardingAttempt.run_id == run_id)
            ).all()
            run.scope = {
                **run.scope,
                "onboarding": {
                    "registry_reviewed": reviewed,
                    "homepages_checked": sum(row.phase == "homepage" for row in attempts),
                    "homepages_reached": sum(
                        row.outcome in {"leads_found", "no_link_found"} for row in attempts
                    ),
                    "homepages_with_leads": sum(row.outcome == "leads_found" for row in attempts),
                    "feeds_checked": sum(row.phase == "feed" for row in attempts),
                    "feeds_validated": sum(row.outcome == "validated" for row in attempts),
                },
            }
            if not run.cancel_requested and not (run.scope.get("source_id") or run.scope.get("sector")):
                session.merge(ScheduledAction(name=DISCOVERY_ACTION, last_completed=utcnow()))
