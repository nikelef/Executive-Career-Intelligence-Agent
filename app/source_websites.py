import asyncio
import ipaddress
import re
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import yaml
from bs4 import BeautifulSoup
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.config import CONFIG, Settings, SourceSpec, load_yaml
from app.db import utcnow
from app.models import Source
from app.registry import excluded_source_ids, normalize, slug
from collectors.http import CollectionError, PublicHTTP

LEGAL_SUFFIX = re.compile(
    r"(?:\s+(?:single member|co|company|corporation|corp|inc|ltd|limited|plc|llc|gmbh|"
    r"bv|s a|a e|sa|ae|a s|as|oy|ag))+$"
)
SOCIAL_DOMAINS = {"facebook.com", "instagram.com", "linkedin.com", "youtube.com", "x.com", "twitter.com"}
WEBSITE_SNAPSHOT = CONFIG / "resolved_websites.yaml"


@dataclass(frozen=True)
class WebsiteLead:
    name: str
    website: str
    evidence_url: str
    publisher: str
    kind: str
    careers_page: str | None = None
    recorded_utc: str | None = None


def identity_key(name: str) -> str:
    return LEGAL_SUFFIX.sub("", normalize(name))


def website_host(url: str) -> str | None:
    try:
        if any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
            return None
        parsed = urlsplit(url)
        port = parsed.port
        hostname = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii")
    except (ValueError, UnicodeError):
        return None
    if (
        parsed.scheme not in {"https", "http"}
        or parsed.username is not None
        or port not in {None, 443 if parsed.scheme == "https" else 80}
    ):
        return None
    host = hostname.lower().removeprefix("www.")
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) or host.endswith(
        (".localhost", ".local", ".internal")
    ):
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return None


def directory_leads(html: str, url: str, record: dict) -> list[WebsiteLead]:
    soup = BeautifulSoup(html, "lxml")
    leads = []
    own_host = website_host(url)
    for entry in soup.select(record["entries"]):
        label = entry.select_one(record["name"]) if record.get("name") else entry
        if label is None:
            continue
        name = label.get_text(" ", strip=True)
        if not name:
            continue
        links = entry.select(record["link"]) if record.get("link") else [entry]
        candidates: dict[str, str] = {}
        for link in links:
            target = urljoin(url, str(link.get("href") or ""))
            host = website_host(target)
            if (
                not host
                or host == own_host
                or any(host == platform or host.endswith("." + platform) for platform in SOCIAL_DOMAINS)
            ):
                continue
            if host not in candidates or target.startswith("https://"):
                candidates[host] = target
        if len(candidates) == 1:
            leads.append(
                WebsiteLead(name, next(iter(candidates.values())), url, record["publisher"], "directory")
            )
    return leads


async def review_directory(client: PublicHTTP, record: dict) -> tuple[list[WebsiteLead], str]:
    url = record["url"]
    spec = SourceSpec(
        source_id=record["id"],
        name=record["publisher"],
        access_policy="approved_public",
        allowed_hosts=record["allowed_hosts"],
    )
    try:
        response = await client.get(url, spec)
    except CollectionError as exc:
        return [], f"{exc.outcome}: {exc}"
    leads = directory_leads(response.text, str(response.url), record)
    return leads, f"{len(leads)} named website links"


def apply_website(source: Source, lead: WebsiteLead) -> bool:
    observed_urls = [
        lead.website,
        lead.evidence_url,
        *([lead.careers_page] if lead.careers_page else []),
    ]
    if not all(website_host(url) for url in observed_urls):
        raise ValueError(f"Invalid website evidence for {source.id}")
    options = dict(source.settings.get("options", {}))
    previous = options.get("website_research") or {}
    if previous.get("kind") == "first_party" and lead.kind != "first_party":
        return False
    previous_website = previous.get("website_url")
    same_website = previous_website and website_host(previous_website) == website_host(lead.website)
    evidence = {
        "kind": lead.kind,
        "publisher": lead.publisher,
        "published_name": lead.name,
        "evidence_url": lead.evidence_url,
        "website_url": lead.website,
        "careers_page": lead.careers_page or (previous.get("careers_page") if same_website else None),
    }
    if all(previous.get(field) == value for field, value in evidence.items()) and source.settings.get(
        "base_url"
    ):
        return False
    evidence["recorded_utc"] = lead.recorded_utc or utcnow().isoformat()
    options["website_research"] = evidence
    configured_website = source.settings.get("base_url")
    source.settings = {
        **source.settings,
        "base_url": (
            configured_website
            if configured_website and configured_website != previous_website
            else lead.website
        ),
        "options": options,
    }
    return True


def import_website_snapshot(session: Session) -> None:
    if not WEBSITE_SNAPSHOT.is_file():
        return
    for source_id, record in load_yaml(WEBSITE_SNAPSHOT).items():
        if source := session.get(Source, source_id):
            apply_website(source, WebsiteLead(**record))


def save_website_snapshot(session: Session) -> None:
    snapshot = {}
    for source in session.scalars(
        select(Source).where(Source.id.startswith("seed-")).order_by(Source.id)
    ):
        evidence = source.settings.get("options", {}).get("website_research")
        if evidence:
            snapshot[source.id] = dict(
                name=evidence["published_name"],
                website=evidence["website_url"],
                evidence_url=evidence["evidence_url"],
                publisher=evidence["publisher"],
                kind=evidence["kind"],
                careers_page=evidence["careers_page"],
                recorded_utc=evidence["recorded_utc"],
            )
    WEBSITE_SNAPSHOT.write_text(yaml.safe_dump(snapshot, allow_unicode=True), encoding="utf-8")


async def resolve_websites(engine: Engine, settings: Settings) -> dict:
    rules = load_yaml(CONFIG / "website_research.yaml")
    directories = rules["directories"]
    async with PublicHTTP(settings, engine) as client:
        results = await asyncio.gather(*(review_directory(client, record) for record in directories))

    directory_groups: dict[str, list[WebsiteLead]] = defaultdict(list)
    names = {
        identity_key(alias): identity_key(canonical) for alias, canonical in rules["aliases"].items()
    }
    for leads, _ in results:
        for lead in leads:
            key = identity_key(lead.name)
            directory_groups[names.get(key, key)].append(lead)

    updates: dict[str, int] = defaultdict(int)
    with Session(engine) as session, session.begin():
        sources = session.scalars(select(Source).order_by(Source.id)).all()
        seeds = {row.id: row for row in sources if row.id.startswith("seed-")}
        if unknown := rules["direct"].keys() - seeds.keys():
            raise ValueError(f"Website research uses unknown seeds: {', '.join(sorted(unknown))}")
        key_counts: dict[str, int] = defaultdict(int)
        for source in seeds.values():
            key_counts[identity_key(source.name)] += 1
        configured: dict[str, WebsiteLead] = {}
        for source in sources:
            options = source.settings.get("options", {})
            employer = options.get("employer")
            homepage = source.settings.get("base_url")
            careers = options.get("official_career_url")
            if employer and homepage and website_host(homepage):
                configured[f"seed-{slug(employer)}"] = WebsiteLead(
                    employer, homepage, careers or homepage, source.name, "configured_employer", careers
                )
        for source_id, source in seeds.items():
            if source_id in excluded_source_ids():
                continue
            direct = rules["direct"].get(source_id)
            if direct:
                lead = WebsiteLead(
                    source.name,
                    direct["website"],
                    direct["evidence"],
                    source.name,
                    "first_party",
                    direct.get("careers"),
                )
            elif source_id in configured:
                lead = configured[source_id]
            else:
                key = identity_key(source.name)
                candidates = directory_groups.get(key, [])
                hosts = {website_host(lead.website) for lead in candidates}
                if key_counts[key] != 1 or len(hosts) != 1:
                    continue
                lead = next(
                    (lead for lead in candidates if lead.website.startswith("https://")), candidates[0]
                )
            if apply_website(source, lead):
                updates[lead.kind] += 1
        with_websites = sum(bool(source.settings.get("base_url")) for source in seeds.values())
        with_careers = sum(
            bool(
                source.settings.get("career_url")
                or source.settings.get("options", {}).get("website_research", {}).get("careers_page")
            )
            for source in seeds.values()
        )
    return {
        "seed_records_considered": len(seeds),
        "seed_records_with_websites": with_websites,
        "seed_records_with_careers_pages": with_careers,
        "updates": dict(updates),
        "directories": {
            record["publisher"]: result[1] for record, result in zip(directories, results, strict=True)
        },
    }
