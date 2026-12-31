"""Build a read-only shortlist from local public evidence. No network or AI calls."""

import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.advertisers import DIRECTORIES, Advertiser, observed_account, pending_advertiser
from app.career_discovery import ATS_HOSTS, ATS_SUFFIXES
from app.config import SourceSpec
from app.db import utcnow
from app.models import (
    Discovery,
    Employer,
    EmployerAlias,
    Match,
    OnboardingAttempt,
    Source,
    SourceOnboarding,
    Vacancy,
)
from app.onboarding import sync_registry
from app.ranking import GREECE_BASED
from app.registry import excluded_source_ids, is_recruiter, is_vacancy_publisher, normalize, save_source
from app.source_websites import identity_key, website_host
from app.vacancies import ARCHIVED_VACANCY_STATUSES, profile_match_filter

SECTORS = {
    "maritime": r"\b(ship\w*|marine|maritime|naval|yacht\w*|offshore|tanker\w*|ναυτιλ\w*|ναυπηγ\w*)\b",
    "aerospace": r"\b(aerospace|aeronaut\w*|aviation|aircraft|defen[cs]e|avionics|uav|satellite|αεροπορ\w*)\b",
    "energy": r"\b(energy|renewables?|solar|power|wind farm|oil and gas|photovoltaic\w*|ενεργει\w*|φωτοβολται\w*)\b",
    "recruitment": r"\b(recruit\w*|human resources|staffing|executive search|headhunt\w*|talent acquisition|hr solutions)\b",
    "industrial": r"\b(engineering|infrastructure|construction|automation|industrial|manufacturing|μηχανικ\w*|βιομηχαν\w*)\b",
}
ANONYMOUS = re.compile(
    r"\b(confidential|anonymous|undisclosed|employers from greece|our client|on behalf of|"
    r"not disclosed|private employer|unknown|ανωνυμη αγγελια|πελατη μασ)\b|"
    r"^(?:a |an |the |εταιρεια |ναυτιλιακοσ οργανισμοσ |ανωνυμη .*εταιρεια\b)|"
    r"^(?:τεχνικη |κατασκευαστικη |εμπορικη |διεθνησ |εισαγωγικη |βιομηχανικη )+εταιρεια\b"
)
GENERIC_WORDS = set(
    """
    greek international reputable leading well established based major large management technical
    ship shipping shipmanagement maritime marine construction company group firm employer client
    modern dry oil tanker tankers operating owning bulk carriers cargo big trading north suburbs
    consultants automation crew manning and services operators piraeus athens companies of
    ναυτιλιακη εταιρεια τεχνικη ομιλοσ μεγαλη
""".split()
)
HOSTS = {
    **ATS_HOSTS,
    "job-boards.eu.greenhouse.io": "Greenhouse",
    "boards.eu.greenhouse.io": "Greenhouse",
    "jobfind.gr": "Jobfind",
    "careernet.gr": "CareerNet",
    "marine.careernet.gr": "Marine CareerNet",
    "jobs.gem.com": "Gem",
    "careers.epsilontalent.com": "Epsilon Talent",
}
SUFFIXES = {
    **ATS_SUFFIXES,
    ".myworkdayjobs.com": "Workday",
    ".successfactors.eu": "SAP SuccessFactors",
}


def platform(url: str | None) -> str:
    host = website_host(url or "")
    if not host:
        return ""
    return HOSTS.get(host) or next((v for suffix, v in SUFFIXES.items() if host.endswith(suffix)), "")


def specialty(text: str, sector: str | None = None) -> str:
    if sector and sector != "general":
        return sector
    label = normalize(text)
    return next((s for s, pattern in SECTORS.items() if re.search(pattern, label)), "general")


@dataclass
class History:
    vacancies: int = 0
    matches: int = 0
    platforms: set[str] = field(default_factory=set)
    sectors: Counter[str] = field(default_factory=Counter)
    example: int | None = None
    direct: bool = False


def public_history(session: Session, *, counts_only: bool = False) -> dict[str, History]:
    """Group by recorded employer identity, counting a deduplicated vacancy once."""
    history: dict[str, History] = defaultdict(History)
    query = (
        select(
            Employer.name,
            Vacancy.id,
            Vacancy.title,
            Vacancy.application_url,
            Vacancy.source_url,
            Source.category,
            profile_match_filter(),
        )
        .join(Employer, Employer.id == Vacancy.employer_id)
        .join(Source, Source.id == Vacancy.source_id)
        .outerjoin(Match, Match.vacancy_id == Vacancy.id)
        .where(
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
            Source.settings["access_policy"].as_string() == "approved_public",
            Source.id.not_in(excluded_source_ids()),
            Source.id != "local-job-alerts",
            Source.adapter.not_in(("directory", "news_rss", "manual")),
        )
        .order_by(Vacancy.last_seen.desc(), Vacancy.id.desc())
    )
    keys: dict[str, str] = {}
    for name, vid, title, application, url, category, relevant in session.execute(query):
        if name not in keys:
            keys[name] = identity_key(name)
        h = history[keys[name]]
        h.vacancies += 1
        h.matches += int(bool(relevant))
        h.example = h.example or vid
        if counts_only:
            continue
        if category == "employer" or category.endswith("_employer"):
            h.direct = True
        if hint := platform(application) or platform(url):
            h.platforms.add(hint)
        sector = specialty(title)
        if sector not in {"general", "recruitment"}:
            h.sectors[sector] += 1
    for alias, name in session.execute(select(EmployerAlias.alias, Employer.name).join(Employer)):
        if identity_key(name) in history:
            history.setdefault(identity_key(alias), history[identity_key(name)])
    return dict(history)


@dataclass(frozen=True)
class DirectoryEvidence:
    account: Advertiser
    seen_run: int
    seen_at: datetime
    latest_run: int
    latest_at: datetime

    @property
    def current(self) -> bool:
        return self.seen_run == self.latest_run

    def observation(self) -> dict:
        return {
            "state": "observed" if self.current else "not_seen",
            "run_id": self.latest_run,
            "checked_utc": self.latest_at.isoformat(),
            "last_seen_utc": self.seen_at.isoformat(),
            "last_seen_run": self.seen_run,
        }


def directory_accounts(session: Session) -> dict[str, DirectoryEvidence]:
    """Keep recent directory leads when an advertiser rotates off the latest page."""
    latest: dict[str, OnboardingAttempt] = {}
    found: dict[str, DirectoryEvidence] = {}
    labels: dict[str, set[str]] = defaultdict(set)
    identities: dict[str, set[str]] = defaultdict(set)
    ambiguous = set()
    now = utcnow()
    snapshots = session.scalars(
        select(OnboardingAttempt)
        .filter_by(phase="directory_accounts", outcome="directory_checked")
        .where(
            OnboardingAttempt.source_id.in_(DIRECTORIES),
            OnboardingAttempt.checked_at.between(now - timedelta(days=14), now),
        )
        .order_by(OnboardingAttempt.checked_at.desc(), OnboardingAttempt.id.desc())
    )
    for snapshot in snapshots:
        board = snapshot.source_id
        if snapshot.url != DIRECTORIES[board]:
            continue
        newest = latest.setdefault(board, snapshot)
        links = snapshot.details.get("accounts", [])
        names = Counter(label for label, _ in links)
        urls = Counter(url for _, url in links)
        for label, url in links:
            row = observed_account(board, label, url, snapshot.checked_at.date().isoformat())
            if not row:
                continue
            sid = row.source_id
            labels[sid].add(normalize(label))
            identities[identity_key(label)].add(sid)
            if names[label] != 1 or urls[url] != 1:
                ambiguous.add(sid)
            evidence = DirectoryEvidence(
                row, snapshot.run_id, snapshot.checked_at, newest.run_id, newest.checked_at
            )
            # Both CareerNet directories can show the same account number.
            if sid not in found or (evidence.current and not found[sid].current):
                found[sid] = evidence
    return {
        sid: item
        for sid, item in found.items()
        if sid not in ambiguous
        and len(labels[sid]) == 1
        and len(identities[identity_key(item.account.advertiser)]) == 1
    }


def named_company(name: str) -> bool:
    key = identity_key(name)
    return bool(
        2 < len(key)
        and len(name) <= 150
        and set(key.split()) - GENERIC_WORDS
        and any(c.isalpha() for c in key)
        and not ANONYMOUS.search(key)
        and not re.search(r"[@<>\r\n]|https?://", name)
    )


def discovery_rows(session: Session) -> list[dict[str, Any]]:
    history = public_history(session)
    rows: list[dict[str, Any]] = []
    known: dict[str, str] = {}
    urls: dict[str, str] = {}
    ids = set()
    domains: dict[str, set[str]] = defaultdict(set)
    accounts = set()
    brands: dict[str, str] = {}
    registered = session.execute(
        select(Source, SourceOnboarding)
        .outerjoin(SourceOnboarding, SourceOnboarding.source_id == Source.id)
        .order_by(Source.enabled.desc(), Source.id)
    ).all()
    for source, entry in registered:
        options = source.settings.get("options", {})
        ids.add(source.id)
        candidate = options.get("careernet_candidate") or options.get("jobfind_candidate") or {}
        for name in (source.name, options.get("employer"), candidate.get("employer")):
            if name:
                normalized = identity_key(name)
                known.setdefault(normalized, source.id)
                brand = normalized.partition(" ")[0]
                if len(brand) >= 4 and brand not in {
                    "marine",
                    "shipping",
                    "group",
                    "greek",
                    "hellenic",
                    "global",
                    "international",
                    "energy",
                    "national",
                    "technical",
                }:
                    brands.setdefault(brand, source.id)
                brands.setdefault(normalized.replace(" ", ""), source.id)
        for url in (
            source.settings.get("career_url"),
            candidate.get("url"),
            entry.candidate_url if entry else None,
        ):
            if url:
                urls.setdefault(url.rstrip("/"), source.id)
                if match := re.search(r"[?&](?:customer|bg)=([\da-f-]+)/?$", url):
                    if platform(url) in {"CareerNet", "Marine CareerNet", "Jobfind"}:
                        accounts.add(match[1])
        if host := website_host(source.settings.get("base_url") or ""):
            if not platform(source.settings.get("base_url")):
                domains[host].add(source.id)

    for alias, name in session.execute(select(EmployerAlias.alias, Employer.name).join(Employer)):
        if sid := known.get(identity_key(name)):
            known.setdefault(identity_key(alias), sid)

    def add(
        key,
        name,
        origin,
        sector,
        status,
        evidence,
        *,
        url=None,
        overlap=None,
        recruiter=False,
        market=None,
    ):
        h = history.get(identity_key(name), History())
        sector = specialty(name, sector)
        if sector == "general" and h.sectors:
            sector = h.sectors.most_common(1)[0][0]
        if not overlap and url:
            shared = domains.get(website_host(url) or "", set()) - {key}
            if shared:
                overlap = sorted(shared)[0]
        if not overlap and origin in {"Board", "Directory", "Vacancy", "Advertiser"}:
            stem = identity_key(name)
            other = brands.get(stem.replace(" ", "")) or brands.get(stem.partition(" ")[0])
            if other and other != key:
                overlap = other
        rows.append(
            {
                "key": key,
                "name": name,
                "origin": origin,
                "market": market,
                "has_review_link": bool(website_host(url or "") and status != "check_identity"),
                "sector": sector,
                "recruiter": recruiter or sector == "recruitment",
                "platform": platform(url) or ", ".join(sorted(h.platforms)),
                "vacancies": h.vacancies,
                "matches": h.matches,
                "status": status,
                "possible_overlap": overlap,
                "evidence": evidence,
            }
        )

    for source, entry in registered:
        if (
            not entry
            or source.enabled
            or not is_vacancy_publisher(source)
            or source.id in excluded_source_ids()
            or entry.shared_source_id
            or entry.disposition
            or entry.feed_approval
            or source.settings.get("access_policy") != "pending"
            or entry.status not in {"review_website", "discovery_checked", "feed_review", "find_website"}
        ):
            continue
        lead = pending_advertiser(source, entry)
        url = entry.candidate_url or entry.website_url
        name = lead["employer"] if lead else source.name
        same = known.get(identity_key(name))
        route = urls.get((url or "").rstrip("/"))
        overlap = next(
            (v for v in (lead and lead["possible_overlap"], same, route) if v and v != source.id), None
        )
        add(
            source.id,
            name,
            "Advertiser" if lead else "Registry",
            lead["sector"] if lead else source.sector,
            "check_identity"
            if lead and lead["observation"].get("state") == "conflict"
            else entry.status,
            lead["listing"] if lead else website_host(url or "") or "Name only",
            url=url,
            overlap=overlap,
            recruiter=is_recruiter(source),
            market=source.settings.get("country"),
        )

    # Keys shared by CareerNet's two front ends must not create parallel accounts.
    for evidence in directory_accounts(session).values():
        account = evidence.account
        key = identity_key(account.advertiser)
        if (
            account.source_id in ids
            or account.account in accounts
            or key in known
            or account.url.rstrip("/") in urls
            or account.source_id in excluded_source_ids()
            or not named_company(account.advertiser)
        ):
            continue
        add(
            account.source_id,
            account.advertiser,
            "Board",
            "general",
            "unregistered",
            account.url,
            url=account.url,
            market="GR",
        )
        rows[-1].update(
            directory_current=evidence.current,
            directory_seen_utc=evidence.seen_at.isoformat(),
            directory_run=evidence.seen_run,
        )
        known[key] = account.source_id
        accounts.add(account.account)

    reviewed = dict(
        session.execute(
            select(Discovery.employer_id, Discovery.source_id)
            .where(Discovery.status == "reviewed", Discovery.source_id.not_in(excluded_source_ids()))
            .order_by(Discovery.id)
        )
        .tuples()
        .all()
    )
    employers = session.scalars(
        select(Employer).order_by(Employer.validated_at.desc().nulls_last(), Employer.id)
    ).all()
    for employer in employers:
        if employer.id in reviewed and employer.validated_at and employer.country == "GR":
            host = website_host(employer.website or "")
            if host and not platform(employer.website) and identity_key(employer.name) not in known:
                domains[host].add(f"employer-lead-{employer.id}")
    for employer in employers:
        key = identity_key(employer.name)
        if key in known or not named_company(employer.name):
            continue
        directory = (
            employer.id in reviewed
            and employer.validated_at
            and employer.country == "GR"
            and website_host(employer.website or "")
        )
        h = history.get(key)
        if (h and h.direct) or (not directory and (not h or not h.example)):
            continue
        # A recorded job can suggest a sector or platform but cannot supply an approved home page.
        add(
            f"employer-lead-{employer.id}",
            employer.name,
            "Directory" if directory else "Vacancy",
            employer.sector,
            "unregistered",
            f"{reviewed[employer.id]} · {directory}"
            if directory
            else f"Vacancy #{h.example if h else ''}",
            url=employer.website if directory else None,
            market="GR" if directory else None,
        )
        known[key] = f"employer-lead-{employer.id}"
    rows.sort(
        key=lambda r: (
            bool(r["possible_overlap"]),
            -r["matches"],
            not r["has_review_link"],
            r["market"] != "GR",
            -r["vacancies"],
            r["sector"] == "general",
            r["name"].casefold(),
            r["key"],
        )
    )
    return rows


def stage_lead(session: Session, key: str, name: str) -> str:
    """Resolve the identity again at click time. The client cannot supply a URL or policy."""
    return stage_leads(session, {key: name})[key]


def stage_leads(session: Session, selected: dict[str, str]) -> dict[str, str]:
    """Reconcile a finite selection against a single snapshot. Staging never grants access."""
    rows = {
        r["key"]: r
        for r in discovery_rows(session)
        if r["status"] == "unregistered" and selected.get(r["key"]) == r["name"]
    }
    if set(rows) != set(selected) or session.scalar(
        select(Source.id).where(Source.id.in_(selected.keys())).limit(1)
    ):
        raise ValueError("This lead changed or already has a source. Refresh discovery.")
    accounts = directory_accounts(session)
    for key, row in rows.items():
        save_source(session, _lead_spec(session, row, accounts), replace=False)
    return {entry.source_id: entry.status for entry in sync_registry(session, set(selected))}


def _lead_spec(session: Session, row: dict, accounts: dict) -> SourceSpec:
    key, name = row["key"], row["name"]
    options: dict[str, Any] = {"discovery_evidence": row["evidence"]}
    homepage = None
    if row["origin"] == "Board":
        evidence = accounts.get(key)
        if (
            not evidence
            or evidence.account.url != row["evidence"]
            or evidence.account.advertiser != name
        ):
            raise ValueError("Refresh the board evidence before review")
        account = evidence.account
        options.update(
            {
                "directory_account": {**asdict(account), "sector": row["sector"]},
                account.key: {
                    **account.lead(),
                    "sector": row["sector"],
                    "observation": evidence.observation(),
                },
            }
        )
    elif row["origin"] == "Directory":
        employer = session.get(Employer, int(key.removeprefix("employer-lead-")))
        if employer and employer.website and website_host(employer.website):
            homepage = employer.website
    return SourceSpec(
        source_id=key,
        name=name,
        sector=row["sector"],
        category="indexed" if row["origin"] == "Board" else "employer",
        country="GR" if row["origin"] != "Vacancy" else None,
        base_url=homepage,
        options=options,
        notes="Discovery evidence only. Individual access review required.",
    )
