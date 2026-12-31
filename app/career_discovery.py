import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import unquote, urldefrag, urljoin, urlsplit
from uuid import uuid4

from bs4 import BeautifulSoup
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import CONFIG, Settings, SourceSpec, load_yaml
from app.db import utcnow
from app.models import ScheduledAction, Source
from app.orchestration import acquire, heartbeat, release
from app.registry import excluded_source_ids, normalize
from app.source_websites import website_host
from collectors.http import CollectionError, PublicHTTP

CAREER_LABEL = re.compile(
    r"\b(?:careers?|job opportunities|job openings|job positions|shore[- ]based jobs|open positions|vacanc(?:ies|y)|"
    r"work (?:with|for) us|join (?:us|our (?:team|people))|employment opportunities|"
    r"καριερασ?|σταδιοδρομιασ?|(?:θεσεισ|ευκαιριεσ) (?:εργασιασ|απασχολησησ)|προσληψεισ|"
    r"προσληψη προσωπικου|προκηρυξεισ θεσεων|εργαστειτε μαζι μασ|"
    r"γιν(?:ε|ετε) (?:μελοσ|μεροσ) τησ ομαδασ μασ)\b"
)
CAREER_PATH = re.compile(
    r"(?:^|/)(?:careers?|jobs?|vacancies|open-positions|kariera|theseis-ergasias|proslipseis)(?:/|$)",
    re.I,
)
ATS_HOSTS = {
    "apply.workable.com": "Workable",
    "jobs.lever.co": "Lever",
    "jobs.eu.lever.co": "Lever",
    "jobs.ashbyhq.com": "Ashby",
    "job-boards.greenhouse.io": "Greenhouse",
    "boards.greenhouse.io": "Greenhouse",
    "careers.smartrecruiters.com": "SmartRecruiters",
    "jobs.smartrecruiters.com": "SmartRecruiters",
    "apply.smartcv.co": "SmartCV",
}
ATS_SUFFIXES = {
    ".icims.com": "iCIMS",
    ".recruitee.com": "Recruitee",
    ".teamtailor.com": "Teamtailor",
    ".jobs.personio.com": "Personio",
    ".jobs.personio.de": "Personio",
    ".jobs.hr.cloud.sap": "SAP SuccessFactors",
    ".bamboohr.com": "BambooHR",
}
DISCOVERY_ACTION = "career_page_discovery"


@dataclass(frozen=True)
class Target:
    source_id: str
    homepage: str
    spec: SourceSpec


def careers_links(html: str, homepage: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    domain = website_host(homepage)
    candidates: dict[str, dict[str, str]] = {}
    for node in soup.select("a[href], iframe[src]"):
        label = node.get_text(" ", strip=True) or str(node.get("aria-label") or node.get("title") or "")
        try:
            url, _ = urldefrag(urljoin(homepage, str(node.get("href") or node.get("src"))))
        except ValueError:
            continue
        host = website_host(url)
        if not host or url.rstrip("/") == homepage.rstrip("/") or url in candidates:
            continue
        path = unquote(urlsplit(url).path).lower()
        if path.endswith((".pdf", ".doc", ".docx", ".zip")):
            continue
        provider = ATS_HOSTS.get(host) or next(
            (name for suffix, name in ATS_SUFFIXES.items() if host.endswith(suffix)), None
        )
        if provider and host in ATS_HOSTS and path in {"", "/"}:
            continue
        if not provider and not (
            (host == domain or (domain and host.endswith("." + domain)))
            and (
                CAREER_LABEL.search(normalize(label))
                or CAREER_LABEL.search(normalize(path))
                or CAREER_PATH.search(path)
                or host.startswith(("careers.", "career.", "jobs."))
            )
        ):
            continue
        candidates[url] = {"url": url, "label": label[:150], "platform": provider or "Employer website"}
    return sorted(candidates.values(), key=lambda row: row["platform"] == "Employer website")[:5]


def targets(session: Session, config: dict, now: datetime) -> list[Target]:
    # File order is the review priority for sources without a previous check.
    approved = config["sites"]
    sources = {
        row.id: row
        for row in session.scalars(
            select(Source).where(
                Source.id.in_(approved.keys() - excluded_source_ids()), Source.enabled.is_(False)
            )
        )
    }
    known_feeds = {
        normalize(name)
        for row in session.scalars(select(Source).where(Source.enabled.is_(True)))
        if (name := row.settings.get("options", {}).get("employer"))
    }
    oldest = (now - timedelta(days=config["recheck_after_days"])).isoformat()
    queued: list[tuple[str, Target]] = []
    for source_id, approved_homepage in approved.items():
        if not (source := sources.get(source_id)) or normalize(source.name) in known_feeds:
            continue
        options = source.settings.get("options", {})
        website = options.get("website_research") or {}
        checked = (options.get("career_discovery") or {}).get("checked_utc") or ""
        if source.settings.get("career_url") or website.get("careers_page") or checked > oldest:
            continue
        # A registry edit cannot silently approve a new host or change the approved homepage.
        if not (
            (website.get("website_url") or "").rstrip("/") == approved_homepage.rstrip("/")
            and website_host(approved_homepage)
            and (hostname := urlsplit(approved_homepage).hostname)
        ):
            continue
        spec = SourceSpec(
            source_id=source_id,
            name=source.name,
            access_policy="approved_public",
            allowed_hosts=[hostname],
            rate_limit=0.5,
            max_concurrency=1,
        )
        queued.append((checked, Target(source_id, approved_homepage, spec)))
    queued.sort(key=lambda row: row[0])
    return [target for _, target in queued[: config["batch_size"]]]


async def check_homepage(client: PublicHTTP, target: Target) -> dict:
    try:
        response = await client.get(target.homepage, target.spec)
        page = str(response.url)
        leads = careers_links(response.text, page)
        return {
            "checked_utc": utcnow().isoformat(),
            "homepage": page,
            "outcome": "leads_found" if leads else "no_link_found",
            "leads": leads,
            "http_status": response.status_code,
            "canonical_redirects": client.redirect_evidence(target.source_id),
        }
    except CollectionError as exc:
        return {
            "checked_utc": utcnow().isoformat(),
            "homepage": target.homepage,
            "outcome": exc.outcome,
            "reason": str(exc),
            "leads": [],
            "http_status": exc.status,
            "canonical_redirects": client.redirect_evidence(target.source_id),
        }


async def discover_career_pages(engine: Engine, settings: Settings) -> dict[str, int] | None:
    config = load_yaml(CONFIG / "career_discovery.yaml")
    key = DISCOVERY_ACTION
    owner = uuid4().hex
    if not acquire(engine, key, owner):
        return None
    pulse = asyncio.create_task(heartbeat(engine, key, owner, asyncio.current_task()))
    try:
        with Session(engine) as session:
            batch = targets(session, config, utcnow())
        async with PublicHTTP(settings, engine) as client:
            evidence = await asyncio.gather(*(check_homepage(client, target) for target in batch))
        with Session(engine) as session, session.begin():
            saved = 0
            for target, result in zip(batch, evidence, strict=True):
                source = session.get(Source, target.source_id)
                if not source or source.enabled:
                    continue
                options = source.settings.get("options", {})
                research = options.get("website_research") or {}
                if (research.get("website_url") or "").rstrip("/") != target.homepage.rstrip("/"):
                    continue
                source.settings = {
                    **source.settings,
                    "options": {**options, "career_discovery": result},
                }
                saved += 1
            session.merge(ScheduledAction(name=DISCOVERY_ACTION, last_completed=utcnow()))
        return {
            "websites_checked": len(batch),
            "websites_with_leads": sum(result["outcome"] == "leads_found" for result in evidence),
            "websites_inaccessible": sum(
                result["outcome"] not in {"leads_found", "no_link_found"} for result in evidence
            ),
            "records_updated": saved,
        }
    finally:
        pulse.cancel()
        await asyncio.gather(pulse, return_exceptions=True)
        release(engine, key, owner)
