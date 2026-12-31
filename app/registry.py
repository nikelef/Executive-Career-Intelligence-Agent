import re
import unicodedata
from datetime import timedelta
from functools import cache

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import CONFIG, SourceSpec, load_yaml
from app.db import utcnow
from app.models import Discovery, Employer, EmployerAlias, RecruiterPlatform, Source, SourcePolicy


def normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[^\W_]+", plain))


def slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", normalize(value)).strip("-")


def is_operational(source: Source) -> bool:
    """Only a successful live collection can establish or restore operational status."""
    return bool(
        source.enabled
        and source.verification_status == "validated"
        and source.operational_at
        and (not source.last_failure or source.last_failure < source.operational_at)
    )


def is_vacancy_publisher(source: Source) -> bool:
    return (
        source.adapter not in {"directory", "news_rss"}
        and source.settings.get("access_policy") != "manual"
        and (
            source.category.endswith(("_employer", "_recruitment"))
            or source.category in {"employer", "recruiter", "job_board", "executive_search", "indexed"}
            or (source.category == "ai_recruiter" and source.enabled)
        )
    )


def is_recruiter(source: Source) -> bool:
    memberships = (source.settings.get("sub_category") or "").split(", ")
    return (
        source.category in {"recruiter", "executive_search"}
        or "executive_search" in memberships
        or source.id in recruiter_firm_ids()
    )


def is_direct_employer(source: Source) -> bool:
    """Include employer-operated ATS boards, excluding recruiter and indexed accounts."""
    return (source.category == "employer" or source.category.endswith("_employer")) and not is_recruiter(
        source
    )


@cache
def recruiter_firm_ids() -> frozenset[str]:
    return frozenset(load_yaml(CONFIG / "onboarding.yaml").get("recruiter_firms", []))


@cache
def excluded_source_ids() -> frozenset[str]:
    config = load_yaml(CONFIG / "sources.yaml")
    return frozenset(config.get("excluded_middle_east_sources", [])) | frozenset(
        config.get("retired_corporate_sources", [])
    )


def registry_specs() -> tuple[list[SourceSpec], dict[str, set[str]]]:
    from app.advertisers import add_advertisers

    groups = load_yaml(CONFIG / "seeds.yaml")
    aliases = load_yaml(CONFIG / "employers.yaml")["aliases"]
    categories: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    for category, seeds in groups.items():
        for name in (entry.strip() for entry in seeds.split(",")):
            name = aliases.get(name, name)
            key = slug(name)
            if not key:
                raise ValueError(f"Unusable source identifier for {name}")
            categories.setdefault(key, set()).add(category)
            names.setdefault(key, name)
    specs: dict[str, SourceSpec] = {}
    for key, name in names.items():
        memberships = sorted(categories[key])
        category = next((item for item in memberships if item.endswith("_employer")), memberships[0])
        sector = category.partition("_")[0]
        source_id = f"seed-{key}"
        specs[source_id] = SourceSpec(
            source_id=source_id,
            name=name,
            category=category,
            sector=sector,
            sub_category=", ".join(memberships),
            notes="Discovery seed. Verify the organisation, URL and access terms before enabling.",
        )
    source_config = load_yaml(CONFIG / "sources.yaml")
    configured = [SourceSpec.model_validate(row) for row in source_config["sources"]]
    for source_id, board in source_config.get("reviewed_workable_boards", {}).items():
        if source_id not in specs:
            raise ValueError(f"Unknown reviewed Workable source: {source_id}")
        tenant = board["tenant"]
        if not isinstance(tenant, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", tenant):
            raise ValueError(f"Invalid reviewed Workable tenant: {source_id}")
        seed = specs[source_id]
        public_board = f"https://apply.workable.com/{tenant}/"
        configured.append(
            SourceSpec(
                source_id=source_id,
                name=seed.name,
                category=seed.category,
                sector=board.get("sector", seed.sector),
                base_url=public_board,
                career_url=f"https://apply.workable.com/api/v1/widget/accounts/{tenant}",
                collection_method="Published Workable job board",
                adapter="workable_widget",
                priority=board.get("priority", 85),
                enabled=True,
                schedule="priority_sources",
                access_policy="approved_public",
                allowed_hosts=["apply.workable.com"],
                notes="Employer or recruiter public jobs board. Workable publishes open postings and descriptions.",
                options={
                    "employer": board.get("employer", seed.name),
                    "official_career_url": public_board,
                },
            )
        )
    if len({spec.source_id for spec in configured}) != len(configured):
        raise ValueError("Duplicate source IDs")
    for spec in configured:
        previous = specs.get(spec.source_id)
        if previous and not spec.sub_category:
            spec = spec.model_copy(update={"sub_category": previous.sub_category})
        specs[spec.source_id] = spec
    for source_id in source_config.get("greece_market_sources", []):
        if source_id not in specs:
            raise ValueError(f"Unknown Greece market source: {source_id}")
        specs[source_id] = specs[source_id].model_copy(update={"country": "GR"})
    if unknown := set(source_config.get("excluded_middle_east_sources", [])) - specs.keys():
        raise ValueError(f"Unknown excluded source IDs: {', '.join(sorted(unknown))}")
    if retired := set(source_config.get("retired_corporate_sources", [])) & specs.keys():
        raise ValueError(f"Retired source IDs cannot be registered: {', '.join(sorted(retired))}")
    add_advertisers(specs)
    return list(specs.values()), categories


def save_source(session: Session, spec: SourceSpec, *, replace: bool = True) -> Source:
    source = session.get(Source, spec.source_id)
    if source and not replace:
        return source
    if (
        spec.enabled
        and spec.access_policy == "approved_public"
        and (not spec.career_url or not spec.allowed_hosts)
    ):
        raise ValueError("An authorised destination and explicit host list are required")
    if source is None:
        source = Source(id=spec.source_id)
        session.add(source)
    for attribute in ("name", "category", "sector", "adapter", "priority", "enabled"):
        setattr(source, attribute, getattr(spec, attribute))
    settings = spec.model_dump(mode="json")
    if source.settings != settings:
        source.operational_at = None
        source.verification_status = spec.verification_status
        source.next_due = None
        source.consecutive_failures = 0
        source.circuit_until = None
    source.settings = settings
    policy = session.get(SourcePolicy, spec.source_id)
    if policy is None:
        policy = SourcePolicy(source_id=spec.source_id)
        session.add(policy)
    policy.allowed_hosts = spec.allowed_hosts
    policy.access = spec.access_policy
    policy.notes = spec.notes
    reviewed = spec.access_policy.startswith("approved_") or spec.access_policy == "restricted"
    policy.reviewed_at = utcnow() if reviewed else None
    return source


def employer_for(session: Session, name: str, sector: str | None = None) -> Employer:
    name = name[:300]
    key = normalize(name)
    alias = session.get(EmployerAlias, key)
    if alias:
        employer = session.get(Employer, alias.employer_id)
        if employer:
            return employer
    employer = session.query(Employer).filter_by(normalized_name=key).one_or_none()
    if employer is None:
        employer = Employer(name=name, normalized_name=key, sector=sector)
        session.add(employer)
        session.flush()
    return employer


def retire_unrelated_website(source: Source, spec: SourceSpec) -> None:
    if source.id == "seed-avin-international" and not source.enabled:
        # The site disclaims affiliation with the employer in its own terms.
        options = dict(source.settings.get("options", {}))
        old = "https://avinfleet.com/"
        if (
            source.settings.get("base_url") == old
            and source.settings.get("access_policy") == "pending"
            and not source.settings.get("career_url")
            and (options.get("website_research") or {}).get("website_url") == old
        ):
            options["superseded_website_research"] = options.pop("website_research")
            source.settings = {**source.settings, "options": options, "base_url": None}
    if source.id == "seed-titan" and source.settings.get("career_url") == spec.career_url:
        options = dict(source.settings.get("options", {}))
        if (options.get("website_research") or {}).get("website_url") == "https://one-titan.com/":
            # The offshore-energy directory entry is unrelated to the Greek building materials board.
            options["superseded_website_research"] = options.pop("website_research")
            source.settings = {**source.settings, "options": options}


def refresh_listing_selectors(source: Source, spec: SourceSpec) -> None:
    """Upgrade only known old selectors on the original route, preserving local policy."""
    previous = {
        "seed-infinite-orbits": {"title_selector": "h3"},
        "ergazomenos-gr": {
            "entry_selector": '.aggelia-row-card:has(a[href*="/el/job/"])',
            "link_selector": 'a[href*="/el/job/"]',
        },
    }.get(source.id)
    if not previous or source.adapter != "html" or source.settings.get("career_url") != spec.career_url:
        return
    options = source.settings.get("options", {})
    updated = dict(options)
    if all(options.get(key) == value for key, value in previous.items()):
        updated.update({key: spec.options[key] for key in previous})
    if (
        source.id == "seed-infinite-orbits"
        and updated.get("title_selector") == updated.get("link_selector") == "h3 a[href]"
        and updated.get("entry_selector") == spec.options["entry_selector"]
        and not any(key.startswith("detail_") for key in updated)
    ):
        updated.update(detail_greek_location_only=True, detail_structured=True)
    if updated != options:
        source.settings = {**source.settings, "options": updated}
        source.operational_at = None
        source.verification_status = "unverified"
        source.next_due = None


def import_registry(session: Session) -> int:
    specs, categories = registry_specs()
    session.execute(update(Source).where(Source.id.in_(excluded_source_ids())).values(enabled=False))
    for spec in specs:
        existing = session.get(Source, spec.source_id)
        if existing:
            retire_unrelated_website(existing, spec)
            refresh_listing_selectors(existing, spec)
        ignore_discoveries = spec.options.get("ignore_discoveries") is True
        promote_seed = False
        if spec.source_id.startswith("seed-") and spec.enabled:
            promote_seed = bool(
                existing
                and not existing.enabled
                and existing.adapter == "manual"
                and existing.settings.get("access_policy") == "pending"
                and not existing.settings.get("career_url")
            )
            if promote_seed and existing:
                options = existing.settings.get("options", {})
                spec = spec.model_copy(
                    update={
                        "base_url": existing.settings.get("base_url") or spec.base_url,
                        "options": {**options, **spec.options},
                    }
                )
        if spec.source_id in excluded_source_ids():
            spec = spec.model_copy(update={"enabled": False})
        # A basic registry refresh normally preserves local configuration. Withdraw an
        # obsolete permission for this exact public route, preserving independent feeds.
        withdraw_access = bool(
            existing
            and spec.access_policy == "restricted"
            and not spec.enabled
            and existing.settings.get("access_policy") == "approved_public"
            and existing.settings.get("career_url") == spec.career_url
        )
        if withdraw_access and existing:
            spec = spec.model_copy(
                update={"options": {**existing.settings.get("options", {}), **spec.options}}
            )
        replace_corporate_category = False
        if existing and existing.category == "corporate_intelligence":
            replace_corporate_category = spec.category == "sector_recruitment_signals"
            if not replace_corporate_category:
                existing.category = spec.category
                existing.sector = spec.sector
                existing.settings = {
                    **existing.settings,
                    "category": spec.category,
                    "sector": spec.sector,
                    "sub_category": spec.sub_category,
                }
        source = save_source(
            session,
            spec,
            replace=ignore_discoveries or promote_seed or replace_corporate_category or withdraw_access,
        )
        if spec.country and not source.settings.get("country"):
            source.settings = {**source.settings, "country": spec.country}
        # A previous installation may already have the employer as a discovery seed.
        # Preserve its research, operator decisions and any independently observed route.
        if existing and not source.enabled and source.settings.get("access_policy") == "pending":
            options = source.settings.get("options", {})
            if not any(options.get(k) for k in ("jobfind_candidate", "careernet_candidate")):
                for key in ("jobfind_candidate", "careernet_candidate"):
                    if key in spec.options and not source.settings.get("career_url"):
                        source.settings = {
                            **source.settings,
                            "options": {**options, key: spec.options[key]},
                        }
        if ignore_discoveries:
            session.execute(
                update(Discovery)
                .where(Discovery.source_id == spec.source_id, Discovery.status == "pending")
                .values(status="ignored")
            )
        if any(group.endswith("_employer") for group in categories.get(slug(spec.name), set())):
            employer_for(session, spec.name, spec.sector)
    employer_config = load_yaml(CONFIG / "employers.yaml")
    for alias, canonical in employer_config["aliases"].items():
        employer = employer_for(session, canonical)
        if session.get(EmployerAlias, normalize(alias)) is None:
            session.add(EmployerAlias(alias=normalize(alias), employer_id=employer.id))
    for child, parent in employer_config["relationships"].items():
        employer_for(session, child).parent_id = employer_for(session, parent).id
    session.flush()
    for key, memberships in categories.items():
        if "ai_recruiter" in memberships and session.get(RecruiterPlatform, f"seed-{key}") is None:
            session.add(RecruiterPlatform(source_id=f"seed-{key}"))
    return len(specs)


def interval(group: str) -> timedelta:
    schedules = load_yaml(CONFIG / "schedules.yaml")["schedules"]
    settings = schedules.get(group, schedules["international_remote"])
    return timedelta(hours=settings.get("interval_hours", 0), days=settings.get("interval_days", 0))
