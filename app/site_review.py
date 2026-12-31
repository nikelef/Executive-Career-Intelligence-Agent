"""One-time website evidence checks. Neither a feed approval nor a vacancy execution."""

import asyncio
import re
from datetime import timedelta
from functools import cache
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.career_discovery import careers_links
from app.config import CONFIG, SourceSpec, load_yaml
from app.db import utcnow
from app.models import OnboardingAttempt, SearchRun, Source, SourceOnboarding, SourcePolicy
from app.orchestration import enqueue
from app.registry import excluded_source_ids, is_vacancy_publisher, normalize
from app.source_websites import website_host
from collectors.http import TRANSIENT, CollectionError, PublicHTTP

METHOD = "GET homepage and one linked same-origin terms page after robots checks. No vacancy links."
TERMS = re.compile(
    r"(?:terms(?:[- ](?:of[- ])?(?:use|service|conditions))?|legal[- ]notice|"
    r"οροι(?: (?:και )?προυποθεσεισ)? χρησησ)"
)
AUTOMATION = re.compile(r"\b(?:robots?|bots?|scrap\w*|crawl\w*|automated|data mining|αυτοματοποι\w*)\b")


@cache
def review_notes() -> dict:
    return load_yaml(CONFIG / "publisher_reviews.yaml")


def review_note(sid: str, registered: str | None) -> dict:
    note = review_notes().get(sid, {})
    return note if note.get("registered") == registered else {}


def review_hosts(sid: str, url: str) -> list[str]:
    return [urlsplit(url).hostname or "", *review_note(sid, url).get("redirects", [])]


def reviewable(session: Session, sid: str, url: str) -> Source | None:
    source = session.get(Source, sid)
    entry = session.get(SourceOnboarding, sid)
    policy = session.get(SourcePolicy, sid)
    if (
        sid in excluded_source_ids()
        or not source
        or source.enabled
        or not is_vacancy_publisher(source)
        or not entry
        or entry.status != "review_website"
        or entry.disposition
        or entry.shared_source_id
        or entry.feed_approval
        or entry.homepage_approval
        or not policy
        or policy.access != "pending"
        or source.settings.get("access_policy") != "pending"
        or source.settings.get("requires_authentication")
        or source.settings.get("requires_subscription")
        or not website_host(url)
        or urlsplit(url).fragment
        or url not in (entry.website_url, review_note(sid, entry.website_url).get("candidate"))
        or entry.website_url
        != (
            (source.settings.get("options", {}).get("website_research") or {}).get("website_url")
            or source.settings.get("base_url")
        )
        or (entry.next_check_at and entry.next_check_at > utcnow())
        or (source.circuit_until and source.circuit_until > utcnow())
    ):
        return None
    return source


def queue_reviews(session: Session, sites: dict[str, str]) -> SearchRun:
    """Bind each one-time permission to the exact registered URL, before queuing any work."""
    if not sites or any(not reviewable(session, sid, url) for sid, url in sites.items()):
        raise ValueError("Website or permission changed. Refresh the review list.")
    for run in session.scalars(select(SearchRun).where(SearchRun.status.in_(("running", "queued")))):
        if run.scope.get("mode") == "site_review" and sites.keys() & set(run.selected):
            raise ValueError("A website check is already pending for this selection.")
    run = enqueue(session, mode="site_review", onboarding_ids=set(sites))
    run.scope = {
        **run.scope,
        "_sites": sites,
        "_hosts": {sid: review_hosts(sid, url) for sid, url in sites.items()},
        "method": METHOD,
        "approved_utc": utcnow().isoformat(),
    }
    return run


def terms_link(page: BeautifulSoup, url: str) -> str | None:
    origin = urlsplit(url)
    for tag in page.select("a[href]"):
        if not TERMS.fullmatch(normalize(tag.get_text(" ", strip=True))):
            continue
        try:
            target = urldefrag(urljoin(url, str(tag["href"])))[0]
            parts = urlsplit(target)
        except ValueError:
            continue
        if (
            website_host(target)
            and (parts.scheme, parts.netloc) == (origin.scheme, origin.netloc)
            and not parts.query
            and re.fullmatch(r"/(?:[a-z]{2}/)?(?:terms|legal|oroi)[a-zA-Z0-9._/-]*", parts.path, re.I)
            and ".." not in parts.path
            and target != url
        ):
            return target
    return None


async def inspect_site(client: PublicHTTP, spec: SourceSpec, url: str) -> tuple[str, str, dict]:
    info: dict = {
        "method": METHOD,
        "allowed_hosts": spec.allowed_hosts,
        "terms": "No recognised terms link",
    }
    try:
        page = await client.get(url, spec)
        final = str(page.url)
        html = page.text
        soup = BeautifulSoup(html, "lxml")
        if not soup.find(["title", "h1", "a"]) or page.status_code != 200:
            raise CollectionError("parser_failure", "No readable homepage", page.status_code)
        title = soup.title.get_text(" ", strip=True)[:160] if soup.title else ""
        name = normalize(spec.name)
        info.update(
            http_status=page.status_code,
            homepage=final,
            title=title,
            name_in_text=bool(name and f" {name} " in f" {normalize(soup.get_text(' ', strip=True))} "),
            leads=careers_links(html, final),
            robots="Homepage request passed robots checks",
            redirects=client.redirect_evidence(spec.source_id),
        )
        if terms := terms_link(soup, final):
            info["terms_url"] = terms
            try:
                response = await client.get(terms, spec)
                content = normalize(BeautifulSoup(response.text, "lxml").get_text(" ", strip=True))
                info["terms"] = (
                    "Terms page inconclusive"
                    if response.status_code != 200 or len(content) < 100
                    else "Check automation language"
                    if AUTOMATION.search(content)
                    else "No automation keyword detected"
                )
            except CollectionError as exc:
                info["terms"] = f"Cannot check terms ({exc.outcome})"
        return "page_checked", "Check identity and terms before approval. No permission inferred.", info
    except CollectionError as exc:
        info.update(http_status=exc.status, terms="Not checked")
        return exc.outcome, str(exc), info
    except (ValueError, TypeError, RecursionError):
        return "parser_failure", "Could not read website evidence", info


async def run_reviews(engine: Engine, client: PublicHTTP, run_id: int) -> None:
    with Session(engine) as session:
        run = session.get(SearchRun, run_id)
        if not run:
            return
        selected = set(run.selected)
        checked = set(session.scalars(select(OnboardingAttempt.source_id).filter_by(run_id=run_id)))
    limit = asyncio.Semaphore(client.settings.http_concurrency)

    async def review(sid: str) -> None:
        async with limit:
            with Session(engine) as session:
                current = session.get(SearchRun, run_id)
                if not current or current.cancel_requested:
                    return
                url = current.scope["_sites"][sid]
                source = reviewable(session, sid, url)
                if current.scope["_hosts"][sid] != review_hosts(sid, url):
                    source = None
                if source:
                    spec = SourceSpec(
                        source_id=sid,
                        name=source.name,
                        access_policy="approved_public",
                        collection_method=METHOD,
                        allowed_hosts=current.scope["_hosts"][sid],
                        rate_limit=0.5,
                        max_concurrency=1,
                        options={"registered_redirects_only": True},
                    )
            if source:
                outcome, reason, details = await inspect_site(client, spec, url)
            else:
                outcome, reason, details = "skipped", "Website or policy changed", {}
            with Session(engine) as session, session.begin():
                if source and outcome in TRANSIENT and reviewable(session, sid, url):
                    entry = session.get(SourceOnboarding, sid)
                    if entry:
                        entry.next_check_at = client.retry_not_before(spec) or utcnow() + timedelta(
                            days=1
                        )
                session.add(
                    OnboardingAttempt(
                        run_id=run_id,
                        source_id=sid,
                        phase="site_review",
                        url=url,
                        outcome=outcome,
                        reason=reason,
                        details=details,
                    )
                )

    await asyncio.gather(*(review(sid) for sid in sorted(selected - checked)))
    with Session(engine) as session, session.begin():
        current = session.get(SearchRun, run_id)
        if current:
            results = session.scalars(select(OnboardingAttempt).filter_by(run_id=run_id)).all()
            current.scope = {
                **current.scope,
                "sites_checked": sum(r.outcome == "page_checked" for r in results),
            }
            current.status = "cancelled" if current.cancel_requested else "completed"
            current.finished_at = utcnow()
