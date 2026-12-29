"""Observed advertiser identities. No row in the catalogue grants collection permission."""

import csv
import re
from dataclasses import dataclass
from datetime import date
from functools import cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import CONFIG, SourceSpec
from app.db import utcnow
from app.models import OnboardingAttempt, Source, SourceOnboarding, SourcePolicy
from app.registry import normalize
from collectors.jobfind import DIRECTORY, GUID, PROFILE, employer_search

DIRECTORIES = {
    "seed-jobfind": DIRECTORY,
    "seed-careernet-gr": "https://www.careernet.gr/aggelies/all",
    "marine-careernet-jobs": "https://marine.careernet.gr/jobs",
}


@dataclass(frozen=True)
class Advertiser:
    board: str
    account: str
    advertiser: str
    sector: str
    seed: str
    possible_overlap: str
    observed_on_utc: str

    def __post_init__(self):
        pattern = GUID if self.board == "seed-jobfind" else r"[1-9][0-9]{0,9}"
        if self.board not in DIRECTORIES or not re.fullmatch(pattern, self.account):
            raise ValueError("Invalid advertiser account or directory")
        if not normalize(self.advertiser) or len(self.advertiser) > 150:
            raise ValueError("Invalid advertiser name")
        date.fromisoformat(self.observed_on_utc)

    @property
    def source_id(self) -> str:
        prefix = "jobfind-gr-" if self.board == "seed-jobfind" else "careernet-gr-"
        return self.seed or prefix + self.account

    @property
    def key(self) -> str:
        return "jobfind_candidate" if self.board == "seed-jobfind" else "careernet_candidate"

    @property
    def url(self) -> str:
        if self.board == "seed-jobfind":
            return PROFILE + self.account
        return DIRECTORIES[self.board].removesuffix("/all") + "?customer=" + self.account

    def lead(self) -> dict:
        return {
            "employer": self.advertiser,
            "url": self.url,
            "listing": DIRECTORIES[self.board],
            "board": self.board,
            "sector": self.sector,
            "possible_overlap": self.possible_overlap or None,
            "observed_on_utc": self.observed_on_utc,
            "search_url": employer_search(self.url) if self.board == "seed-jobfind" else self.url,
        }

    def matches(self, lead: dict) -> bool:
        return (
            lead.get("employer") == self.advertiser
            and lead.get("url") == self.url
            and lead.get("listing") == DIRECTORIES[self.board]
        )


@cache
def catalogue() -> dict[str, Advertiser]:
    with (CONFIG / "advertisers.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = [Advertiser(**row) for row in csv.DictReader(file)]
    result = {row.source_id: row for row in rows}
    if len(result) != len(rows) or len({row.url for row in rows}) != len(rows):
        raise ValueError("Duplicate advertiser source or account")
    return result


def add_advertisers(specs: dict[str, SourceSpec]) -> None:
    for sid, row in catalogue().items():
        if row.seed:
            if not sid.startswith("seed-") or sid not in specs:
                raise ValueError(f"Unknown advertiser seed: {sid}")
            spec = specs[sid]
        else:
            if sid in specs:
                raise ValueError(f"Advertiser would replace another source: {sid}")
            spec = SourceSpec(
                source_id=sid,
                name=row.advertiser,
                sector=row.sector,
                category="indexed",
                notes="Advertiser directory evidence only. Review this account before collection.",
            )
        if not spec.enabled and not spec.career_url and spec.access_policy == "pending":
            specs[sid] = spec.model_copy(
                update={"country": "GR", "options": {**spec.options, row.key: row.lead()}}
            )


def account_for(source: Source) -> Advertiser | None:
    if row := catalogue().get(source.id):
        return row
    data = source.settings.get("options", {}).get("directory_account")
    if not isinstance(data, dict):
        return None
    try:
        row = Advertiser(**data)
    except (TypeError, ValueError):
        return None
    return row if not row.seed and row.source_id == source.id else None


def pending_advertiser(source: Source, entry: SourceOnboarding) -> dict | None:
    row = account_for(source)
    if (
        not row
        or source.enabled
        or entry.status != "feed_review"
        or entry.shared_source_id
        or entry.disposition
        or entry.feed_approval
        or source.settings.get("access_policy") != "pending"
        or entry.candidate_url != row.url
    ):
        return None
    lead = source.settings.get("options", {}).get(row.key, {})
    if not row.matches(lead):
        return None
    return {**row.lead(), "observation": lead.get("observation", {})}


def ready_advertiser(source: Source, entry: SourceOnboarding, policy: SourcePolicy | None) -> bool:
    row = account_for(source)
    approval = entry.feed_approval or {}
    if not row or not policy or policy.access != "pending":
        return False
    lead = source.settings.get("options", {}).get(row.key, {})
    return bool(
        not source.enabled
        and not entry.disposition
        and not entry.shared_source_id
        and source.settings.get("access_policy") == "pending"
        and entry.status in {"validation_ready", "validation_retry"}
        and (not entry.next_check_at or entry.next_check_at <= utcnow())
        and row.matches(lead)
        and lead.get("observation", {}).get("state") != "conflict"
        and entry.candidate_url == approval.get("board_url") == row.url
        and approval.get("evidence_url") == DIRECTORIES[row.board]
        and approval.get("at_utc")
    )


def observed_account(board: str, name: str, url: str, day: str) -> Advertiser | None:
    """Reconstruct only canonical links from the three known parent boards."""
    account = url.removeprefix(PROFILE) if board == "seed-jobfind" else url.partition("?customer=")[2]
    try:
        row = Advertiser(board, account, name, "general", "", "", day)
    except ValueError:
        return None
    return row if row.url == url else None


def refresh_advertisers(
    session: Session, run_id: int, listing: SourceSpec, links: set[tuple[str, str]]
) -> None:
    """Refresh pending leads only from their own parent directory, without visiting accounts."""
    if not links or not listing.career_url or DIRECTORIES.get(listing.source_id) != listing.career_url:
        return
    now = utcnow()
    parent = session.get(Source, listing.source_id)
    if parent and parent.enabled and listing.access_policy == "approved_public":
        # Save normalized directory identities, never arbitrary outbound links or page text.
        pairs = sorted(
            [name, url]
            for name, url in links
            if observed_account(parent.id, name, url, now.date().isoformat())
        )
        if pairs and not session.scalar(
            select(OnboardingAttempt.id).filter_by(
                source_id=parent.id, run_id=run_id, phase="directory_accounts"
            )
        ):
            session.add(
                OnboardingAttempt(
                    source_id=parent.id,
                    run_id=run_id,
                    phase="directory_accounts",
                    outcome="directory_checked",
                    url=listing.career_url,
                    checked_at=now,
                    details={"accounts": pairs},
                )
            )
    for source, entry in session.execute(
        select(Source, SourceOnboarding)
        .join(SourceOnboarding, Source.id == SourceOnboarding.source_id)
        .where(SourceOnboarding.status == "feed_review", Source.enabled.is_(False))
    ):
        row = account_for(source)
        if not row or row.board != listing.source_id:
            continue
        lead = pending_advertiser(source, entry)
        if not lead:
            continue
        name = normalize(row.advertiser)
        related = {(label, url) for label, url in links if label == name or url == row.url}
        previous = lead["observation"]
        if previous.get("run_id") == run_id:
            continue
        if related == {(name, row.url)}:
            state = "observed"
        elif related or previous.get("state") == "conflict":
            # Absence on a subsequent page cannot resolve an identity conflict.
            state = "conflict"
        else:
            state = "not_seen"
        observation = {
            "state": state,
            "run_id": run_id,
            "checked_utc": now.isoformat(),
            "last_seen_utc": now.isoformat() if state == "observed" else previous.get("last_seen_utc"),
        }
        source.settings = {
            **source.settings,
            "options": {**source.settings["options"], row.key: {**lead, "observation": observation}},
        }
        if state != previous.get("state"):
            session.add(
                OnboardingAttempt(
                    source_id=source.id,
                    run_id=run_id,
                    phase="advertiser_discovery",
                    outcome=state,
                    url=listing.career_url,
                    checked_at=now,
                    details={"account_url": row.url, "advertiser": row.advertiser},
                )
            )
