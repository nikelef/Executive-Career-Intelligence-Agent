"""Explain each coverage gap and select only currently permitted checks."""

from collections import defaultdict
from datetime import datetime
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.advertisers import DIRECTORIES, account_for, ready_advertiser
from app.db import utcnow
from app.models import Execution, OnboardingAttempt, SearchRun, Source, SourceOnboarding, SourcePolicy
from app.onboarding import board_spec, review_details
from app.orchestration import enqueue
from app.publisher_metrics import focus_sectors, publisher_sources
from app.registry import excluded_source_ids, is_operational, normalize
from app.site_review import review_hosts, review_note
from app.source_websites import website_host
from collectors.http import TRANSIENT

ACTIONS = {
    "parser_failure": "Inspect the listing format and completeness before retrying.",
    "access_prohibited": "Respect the access restriction. Look for an authorised alternative.",
    "awaiting_advertisements": "Wait for a specific advertisement or explicit zero result.",
    "temporarily_unavailable": "Retry the approved route after its cooldown.",
    "rate_limited": "Wait for the recorded retry time.",
    "partial_success": "Inspect the incomplete pages before retrying.",
    "feed_review": "Resolve the recorded issue and review the exact feed and collection method.",
    "review_website": "Compare the website with the identity evidence and check public access terms.",
    "find_website": "Identify the official website and record a supporting source.",
    "discovery_checked": "Inspect other evidence for a careers link. The last check was inconclusive.",
    "manual_alert": "Use an authorised alert or review manually.",
    "validation_retry": "Recheck the approved route when due.",
    "discovery_ready": "Check the individually approved homepage.",
    "validation_ready": "Validate the individually approved feed.",
}
ORDER = (
    "Retry available",
    "Approved check",
    "Collection issue",
    "Feed review",
    "Website review",
    "Research",
    "Waiting",
    "Manual or restricted",
)


def due_action(
    source: Source,
    entry: SourceOnboarding | None,
    policy: SourcePolicy | None,
    outcome: str,
    due: datetime | None,
    now: datetime,
    environment: str,
) -> str | None:
    config = source.settings
    if (
        not policy
        or (due and due > now)
        or config.get("requires_authentication")
        or config.get("requires_subscription")
        or (environment != "local" and config.get("options", {}).get("local_only"))
    ):
        return None
    if source.enabled:
        url = config.get("career_url")
        if (
            outcome in TRANSIENT
            and not is_operational(source)
            and policy.reviewed_at
            and policy.access == config.get("access_policy") == "approved_public"
            and config.get("source_id") == source.id
            and config.get("collection_method") not in {None, "", "manual"}
            and url
            and website_host(url)
            and urlsplit(url).hostname in policy.allowed_hosts
        ):
            return "retry"
        return None
    if (
        not entry
        or entry.disposition
        or entry.shared_source_id
        or policy.access != "pending"
        or config.get("access_policy") != "pending"
    ):
        return None
    if (
        entry.status == "review_website"
        and entry.website_url
        and website_host(entry.website_url)
        and not (entry.feed_approval or entry.homepage_approval)
    ):
        return "site_review"
    if (
        entry.status == "discovery_ready"
        and entry.homepage_approval
        and entry.website_url == entry.homepage_approval.get("url")
    ):
        return "onboarding"
    if (
        entry.status in {"validation_ready", "validation_retry"}
        and entry.feed_approval
        and entry.candidate_url == entry.feed_approval.get("board_url")
        and (not account_for(source) or ready_advertiser(source, entry, policy))
    ):
        return "onboarding"
    return None


def group_for(status: str, action: str | None, enabled: bool) -> str:
    if action == "retry":
        return "Retry available"
    if action == "onboarding":
        return "Approved check"
    if status in {
        "access_prohibited",
        "access_restricted",
        "manual_alert",
        "excluded",
        "authentication_required",
        "subscription_required",
    }:
        return "Manual or restricted"
    if status in {"awaiting_advertisements", "no_public_listings", "validation_retry", "rate_limited"}:
        return "Waiting"
    if enabled:
        return "Collection issue"
    if status == "feed_review":
        return "Feed review"
    if status == "review_website":
        return "Website review"
    return "Research"


def changed_advertisers(session: Session, gaps: dict[str, Source]) -> dict[str, str]:
    """Compare exact account URLs against the last parent directory. Never infer a rename."""
    listings: dict[str, dict[str, set[str]]] = {}
    changes = {}
    for sid, source in gaps.items():
        if not (account := account_for(source)):
            continue
        board = account.board
        if board not in listings:
            listings[board] = defaultdict(set)
            latest = session.scalar(
                select(OnboardingAttempt)
                .filter_by(
                    source_id=board,
                    phase="directory_accounts",
                    outcome="directory_checked",
                    url=DIRECTORIES[board],
                )
                .order_by(OnboardingAttempt.checked_at.desc(), OnboardingAttempt.id.desc())
                .limit(1)
            )
            if latest:
                for label, url in latest.details.get("accounts", []):
                    listings[board][url].add(normalize(label))
        observed = listings[board].get(account.url)
        if observed and observed != {normalize(account.advertiser)}:
            changes[sid] = ", ".join(sorted(observed))
    return changes


def expansion_rows(session: Session, environment: str) -> list[dict]:
    sources = publisher_sources(session)
    routes = {r.source_id: r for r in session.scalars(select(SourceOnboarding))}
    policies = {p.source_id: p for p in session.scalars(select(SourcePolicy))}
    active = set(
        session.scalars(
            select(Source.id).where(Source.enabled.is_(True), Source.id.not_in(excluded_source_ids()))
        )
    )
    gaps = {
        sid: src
        for sid, src in sources.items()
        if not is_operational(src)
        and not (
            sid in routes
            and routes[sid].status == "shared_feed"
            and routes[sid].shared_source_id in active
        )
    }
    last = (
        select(func.max(Execution.id))
        .where(
            Execution.source_id.in_([sid for sid, src in gaps.items() if src.enabled]),
            Execution.outcome.not_in(("not_attempted", "running", "interrupted")),
            Execution.finished_at.is_not(None),
        )
        .group_by(Execution.source_id)
    )
    issues = {e.source_id: e for e in session.scalars(select(Execution).where(Execution.id.in_(last)))}
    reviews = (
        select(func.max(OnboardingAttempt.id))
        .where(OnboardingAttempt.phase.in_(("site_review", "route_review")))
        .group_by(OnboardingAttempt.source_id, OnboardingAttempt.phase)
    )
    reviewed = {
        (r.source_id, r.phase): r
        for r in session.scalars(select(OnboardingAttempt).where(OnboardingAttempt.id.in_(reviews)))
    }
    busy = {
        sid
        for run in session.scalars(select(SearchRun).where(SearchRun.status.in_(("running", "queued"))))
        for sid in run.selected
    }
    hosts: dict[str, set[str]] = defaultdict(set)
    for sid, src in sources.items():
        if host := website_host(src.settings.get("base_url") or ""):
            hosts[host].add(sid)
    sectors = focus_sectors()
    changed = changed_advertisers(session, gaps)
    now = utcnow()
    rows = []
    for sid, src in gaps.items():
        entry = routes.get(sid)
        issue = issues.get(sid)
        status = issue.outcome if issue else entry.status if entry else "unreviewed"
        reason = issue.error if issue else entry.reason if entry else None
        due = max(
            (
                t
                for t in (
                    src.circuit_until,
                    src.next_due if src.enabled else entry.next_check_at if entry else None,
                )
                if t
            ),
            default=None,
        )
        action = (
            None
            if sid in busy or sid in changed
            else due_action(src, entry, policies.get(sid), status, due, now, environment)
        )
        group = group_for(status, action, src.enabled)
        home = entry.website_url if entry else None
        note = review_note(sid, home)
        url = note.get("candidate") or home
        research = src.settings.get("options", {}).get("website_research") or {}
        policy_note = review_details(entry) if entry else {}
        evidence = note.get("evidence") or policy_note.get("evidence") or research.get("evidence_url")
        method = None
        if entry and status == "feed_review" and entry.candidate_url:
            try:
                # A dry run of the existing parser selection. No destination is approved or contacted.
                method = board_spec(src, entry.candidate_url, evidence or entry.candidate_url).adapter
            except ValueError:
                method = "Needs a supported route"
        review = reviewed.get((sid, "site_review"))
        if review and (status != "review_website" or review.url != url):
            review = None
        info = review.details if review else {}
        leads = info.get("leads") or []
        route = reviewed.get((sid, "route_review"))
        route_check = None
        if route:
            route_check = dict(
                url=route.url,
                outcome=route.outcome,
                reason=route.reason,
                title=route.details.get("title"),
                terms=route.details.get("terms"),
                checked_utc=route.checked_at,
                run_id=route.run_id,
            )
        compare = note.get("compare") or next(
            iter(sorted(hosts.get(website_host(url or "") or "", set()) - {sid})), None
        )
        step = ACTIONS.get(status, reason or "Review source configuration.")
        if status == "feed_review" and reason:
            step = reason
        if status == "parser_failure" and sid == "seed-archirodon":
            step = "The approved index covers only the first page. Review access before collecting further pages."
        if status == "parser_failure" and sid == "seed-boston-dynamics":
            step = "Inspect repeated or unexpected links across careers pages. Do not follow off-site links."
        if review:
            if review.outcome != "page_checked":
                step = review.reason or "Review the website check."
            elif not info.get("name_in_text"):
                step = "Confirm the company identity before using this page."
            elif leads:
                step = "Inspect the careers link, access terms and supported collection method."
            else:
                step = "Confirm terms and look for another careers link."
        if route_check and any(link.get("url") == route_check["url"] for link in leads):
            step = "Review the careers page evidence for specific vacancies and a permitted collection method."
        if compare and not src.enabled:
            step = f"Compare with {compare} before adding another route."
        if sid in changed:
            step = (
                f"The directory now lists {changed[sid]} for this account. "
                "Verify the advertiser before a new approval. Keep the existing identity separate."
            )
        rows.append(
            dict(
                id=sid,
                name=src.name,
                sector=src.sector,
                market=src.settings.get("country"),
                group=group,
                status=status,
                enabled=src.enabled,
                action=action,
                busy=sid in busy,
                reason=reason,
                next_step=step,
                due_utc=due,
                run_id=issue.run_id if issue else None,
                website=url,
                registered_url=home,
                source_evidence=evidence,
                evidence_type="Company review" if note else research.get("kind"),
                identity_note=note.get("note"),
                feed_method=method,
                permission_required=bool(policy_note.get("permission_required")),
                review_date=policy_note.get("reviewed_on"),
                compare=compare,
                directory_conflict=changed.get(sid),
                allowed_hosts=review_hosts(sid, url) if action == "site_review" and url else [],
                feed=src.settings.get("career_url") or (entry.candidate_url if entry else None),
                review_outcome=review.outcome if review else None,
                reviewed_utc=review.checked_at if review else None,
                review_reason=review.reason if review else None,
                review_details=info,
                route_check=route_check,
                careers_hint=leads[0]["url"] if leads else None,
                focus=src.sector in sectors,
            )
        )
    return sorted(
        rows,
        key=lambda r: (
            ORDER.index(r["group"]),
            r["market"] != "GR",
            bool(r["compare"]),
            not r["careers_hint"],
            r["evidence_type"] != "first_party",
            not r["focus"],
            r["name"].casefold(),
            r["id"],
        ),
    )


def queue_due(session: Session, environment: str, action: str, ids: set[str]) -> SearchRun:
    allowed = {r["id"] for r in expansion_rows(session, environment) if r["action"] == action}
    if not ids or not ids <= allowed or action not in {"onboarding", "retry"}:
        raise ValueError("A route is no longer due or authorised. Refresh the selection.")
    if action == "retry":
        return enqueue(session, mode="publisher_repair", source_ids=ids)
    return enqueue(session, mode="publisher_onboarding", onboarding_ids=ids)
