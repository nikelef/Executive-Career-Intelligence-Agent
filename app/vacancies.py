import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from rapidfuzz import fuzz
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.config import CONFIG, SourceSpec, load_yaml
from app.db import utcnow
from app.models import Application, Match, Observation, Source, Vacancy, VacancyHistory
from app.ranking import GREECE_BASED, geography, normalize_salary, rank, title_key
from app.registry import employer_for, normalize
from collectors.base_collector import Posting
from collectors.parsing import panel_position_code

ARCHIVED_VACANCY_STATUSES = ("superseded", "general_application")
CAREERNET_PATHS = {"www.careernet.gr": "aggelia", "marine.careernet.gr": "job"}


def profile_match_filter():
    return Match.criteria["profile_relevant"].as_boolean().is_(True)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def json_digest(value) -> str:
    return digest(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def canonical(url: str) -> str:
    parts = urlsplit(url)
    if parts.hostname == "ergazomenos.gr":
        if advert := re.fullmatch(r"/(?:el/)?job/(\d+)(?:/[^/]*)?/?", parts.path):
            return f"https://ergazomenos.gr/job/{advert[1]}"
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_")
        and key.lower() not in {"gh_src", "fbclid", "gclid", "lever-source", "source", "ref"}
    ]
    return urlunsplit(
        (
            parts.scheme.lower(),
            parts.netloc.lower(),
            parts.path.rstrip("/") or "/",
            urlencode(sorted(query)),
            parts.fragment if ":~:text=" in parts.fragment else "",
        )
    )


def authority(category: str) -> int:
    if category == "employer" or category.endswith("_employer"):
        return 3
    if category in {"recruiter", "executive_search"} or "recruitment" in category:
        return 2
    return 1


def careernet_ad_id(url: str) -> str | None:
    parts = urlsplit(url)
    if prefix := CAREERNET_PATHS.get(parts.hostname or ""):
        if match := re.match(rf"^/{prefix}/([0-9]+)(?:/|$)", parts.path):
            return match[1]
    return None


def find_duplicate(
    session: Session, employer_id: int, posting: Posting, source: SourceSpec, description_hash: str
) -> Vacancy | None:
    title = title_key(posting.title)
    aliases = {canonical(posting.url), canonical(posting.application_url or posting.url)}
    publisher_ad = careernet_ad_id(posting.url)
    candidates = session.scalars(
        select(Vacancy).where(
            Vacancy.employer_id == employer_id, Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES)
        )
    ).all()
    fuzzy = []
    for existing in candidates:
        if publisher_ad and (existing_ad := careernet_ad_id(existing.source_url)):
            if publisher_ad == existing_ad:
                return existing
            continue
        same_source = existing.source_id == source.source_id
        existing_source = session.get(Source, existing.source_id)
        shared_ats = bool(
            existing_source
            and existing_source.adapter == source.adapter
            and source.adapter not in {"manual", "rss", "html"}
        )
        both_ids = bool(existing.requisition_id and posting.requisition)
        same_id = both_ids and existing.requisition_id == posting.requisition
        if both_ids and not same_id and (same_source or shared_ats):
            continue
        if (same_source or shared_ats) and same_id:
            return existing
        # A company can route many different positions to the same application form.
        # Require a listing URL on at least one side of an exact URL match.
        if canonical(existing.source_url) in aliases or (
            existing.application_url and canonical(existing.application_url) == canonical(posting.url)
        ):
            return existing
        existing_location = normalize(existing.location or "")
        location = normalize(posting.location or "")
        existing_type = normalize(existing.employment_type or "")
        employment = normalize(posting.employment_type or "")
        if (
            existing_location != location
            or not location
            or (existing_type and employment and existing_type != employment)
        ):
            continue
        if not existing.description or not posting.description or len(posting.description) < 160:
            continue
        similar_title = fuzz.ratio(existing.normalized_title, title)
        if similar_title < 94:
            continue
        similarity = (
            100
            if existing.description_hash == description_hash
            else fuzz.ratio(
                normalize(existing.description), normalize(posting.description), score_cutoff=97
            )
        )
        if similarity >= 97 and not (
            both_ids
            and (
                same_source
                or shared_ats
                or (
                    existing_source
                    and authority(existing_source.category) == authority(source.category) == 3
                )
            )
        ):
            fuzzy.append(existing)
    if authority(source.category) == 3:
        # A first-party vacancy URL can stay fixed when the board corrects the advertised employer.
        same_listing = select(Vacancy).where(
            Vacancy.source_id == source.source_id,
            Vacancy.canonical_url == canonical(posting.url),
            Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
        )
        if posting.requisition:
            same_listing = same_listing.where(
                or_(Vacancy.requisition_id == posting.requisition, Vacancy.requisition_id.is_(None))
            )
        exact = session.scalars(same_listing.limit(2)).all()
        if len(exact) == 1:
            return exact[0]
    return fuzzy[0] if len(fuzzy) == 1 else None


def marine_preview_matches(vacancy: Vacancy, card: Posting, body: str) -> bool:
    """Keep details only while the same dated, abbreviated Marine CareerNet ad agrees."""
    prefix = card.description.rstrip()
    if (
        vacancy.source_id != "marine-careernet-jobs"
        or card.evidence.get("listing_only") is False
        or not prefix.endswith(("...", "…"))
        or body.rstrip().endswith(("...", "…"))
        or not card.published_at
        or card.published_at != vacancy.published_at
        or card.url != vacancy.source_url
        or urlsplit(card.url).hostname != "marine.careernet.gr"
        or not careernet_ad_id(card.url)
        or card.company != vacancy.company_name
        or card.title != vacancy.title
        or card.location != vacancy.location
        or card.country != vacancy.country
        or card.closing_at != vacancy.closing_at
        or card.employment_type != vacancy.employment_type
        or card.mandatory != vacancy.mandatory_qualifications
        or card.preferred != vacancy.preferred_qualifications
    ):
        return False
    prefix = normalize(prefix.rstrip(".…"))
    full = normalize(body)
    return len(prefix) >= 40 and len(full) > len(prefix) and full.startswith(prefix)


def ingest(
    session: Session, posting: Posting, spec: SourceSpec, profile: dict
) -> tuple[Vacancy | None, str]:
    now = utcnow()
    eligibility, arrangement = geography(posting)
    employer = None
    description = normalize(posting.description)
    description_hash = digest(description)
    if eligibility == GREECE_BASED:
        employer = employer_for(session, posting.company, spec.sector)
        vacancy = find_duplicate(session, employer.id, posting, spec, description_hash)
    else:
        same_posting = Vacancy.canonical_url == canonical(posting.url)
        if posting.requisition:
            same_posting = or_(
                Vacancy.requisition_id == posting.requisition,
                same_posting & Vacancy.requisition_id.is_(None),
            )
        vacancy = session.scalars(
            select(Vacancy).where(
                Vacancy.source_id == spec.source_id,
                Vacancy.company_name == posting.company,
                Vacancy.eligibility == GREECE_BASED,
                Vacancy.status.not_in(ARCHIVED_VACANCY_STATUSES),
                same_posting,
            )
        ).first()
        if vacancy is None:
            return None, "outside_greece"
    is_new = vacancy is None
    if vacancy is None:
        assert employer is not None
        vacancy = Vacancy(
            employer_id=employer.id,
            source_id=spec.source_id,
            first_seen=now,
            title=posting.title,
            company_name=posting.company,
            description_hash=description_hash,
            normalized_title=title_key(posting.title),
        )
    publisher_ad = careernet_ad_id(posting.url)
    same_careernet_ad = (
        not is_new and publisher_ad is not None and publisher_ad == careernet_ad_id(vacancy.source_url)
    )
    fills_publication_date = (
        same_careernet_ad and vacancy.published_at is None and posting.published_at is not None
    )
    identity = digest(posting.requisition or canonical(posting.url))
    payload = posting.model_dump(mode="json")
    payload_hash = json_digest(payload)
    # Store the card exactly as observed, even when retaining a fuller description.
    # Re-evaluate the worksite against the retained text before updating the vacancy.
    if (
        same_careernet_ad
        and vacancy.source_id == spec.source_id
        and posting.evidence.get("listing_only") is True
        and marine_preview_matches(vacancy, posting, vacancy.description)
    ):
        posting = posting.model_copy(update={"description": vacancy.description})
        description_hash = vacancy.description_hash
        eligibility, arrangement = geography(posting)
    deadline_passed = posting.closing_at is not None and posting.closing_at < now
    deadline_transition = (
        deadline_passed and not is_new and vacancy.status not in {"expired", "withdrawn"}
    )
    previous = session.scalar(
        select(Observation).filter_by(
            source_id=spec.source_id, identity=identity, payload_hash=payload_hash
        )
    )
    if previous:
        previous.last_seen = now
        vacancy.last_seen = now
        already_current = (
            vacancy.status in {"expired", "withdrawn"} if deadline_passed else vacancy.status == "active"
        )
        needs_deadline_update = deadline_transition and vacancy.source_id == spec.source_id
        can_keep_status = vacancy.status == "active" or authority(spec.category) < 3
        if (
            not fills_publication_date
            and vacancy.eligibility == eligibility
            and (already_current or (can_keep_status and not needs_deadline_update))
        ):
            return vacancy, "unchanged"
    existing_source = session.get(Source, vacancy.source_id) if not is_new else None
    replace = (
        is_new
        or existing_source is None
        or vacancy.source_id == spec.source_id
        or (authority(spec.category) > authority(existing_source.category))
        or (spec.sector == "maritime" and existing_source.sector == "general" and same_careernet_ad)
    )
    changes: dict = {}
    if replace:
        salary = normalize_salary(posting, profile.get("fx_rates"))
        result = rank(posting, eligibility, salary, profile)
        attributes = {
            "source_id": spec.source_id,
            "company_name": posting.company,
            "title": posting.title,
            "normalized_title": title_key(posting.title),
            "description": posting.description,
            "description_hash": description_hash,
            "location": posting.location,
            "country": posting.country,
            "working_arrangement": arrangement,
            "industry": spec.sector,
            "eligibility": eligibility,
            "employment_type": posting.employment_type,
            "seniority": result.seniority,
            "source_url": posting.url,
            "canonical_url": canonical(posting.url),
            "application_url": posting.application_url,
            "requisition_id": posting.requisition,
            "published_at": (
                vacancy.published_at
                if same_careernet_ad and posting.published_at is None
                else posting.published_at
            ),
            "closing_at": posting.closing_at,
            "salary": salary,
            "mandatory_qualifications": posting.mandatory,
            "preferred_qualifications": posting.preferred,
            "qualification_gaps": result.gaps,
            "match_score": result.score,
        }
        if employer is not None:
            attributes["employer_id"] = employer.id
        for field, value in attributes.items():
            previous_value = getattr(vacancy, field)
            if previous_value != value:
                changes[field] = {
                    "before": previous_value.isoformat()
                    if isinstance(previous_value, datetime)
                    else previous_value,
                    "after": value.isoformat() if isinstance(value, datetime) else value,
                }
            setattr(vacancy, field, value)
        if (
            is_new
            or changes
            or deadline_transition
            or (not deadline_passed and authority(spec.category) == 3 and vacancy.status != "active")
        ):
            was_closed = vacancy.status in {"expired", "withdrawn"}
            previous_status = vacancy.status
            if deadline_passed:
                status = "withdrawn" if previous_status == "withdrawn" else "expired"
                vacancy.verification_status = status
                event = "expired" if deadline_transition else "updated"
            else:
                status = "active"
                vacancy.verification_status = {
                    3: "employer_listed",
                    2: "recruiter_listed",
                    1: "indexed_only",
                }[authority(spec.category)]
                event = "reopened" if was_closed else "updated"
            vacancy.status = status
            if is_new:
                event = "new"
            elif status != previous_status:
                changes["status"] = {"before": previous_status, "after": status}
            published = changes.get("published_at", {})
            if (
                event == "updated"
                and published.get("before")
                and published.get("after")
                and (published["after"] > published["before"])
            ):
                event = "reposted"
            vacancy.updated_at = now
        else:
            event = "unchanged"
        if is_new:
            session.add(vacancy)
        session.flush()
        session.merge(
            Match(
                vacancy_id=vacancy.id,
                profile_version=json_digest(profile),
                criteria=result.criteria,
                lower=result.lower,
                upper=result.upper,
                tier=result.tier,
                gate=result.gate,
                evaluated_at=now,
            )
        )
    elif fills_publication_date and posting.published_at is not None:
        # A dated copy can supply evidence without replacing the preferred maritime listing.
        vacancy.published_at = posting.published_at
        vacancy.updated_at = now
        changes["published_at"] = {"before": None, "after": posting.published_at.isoformat()}
        event = "updated"
    else:
        event = "duplicate_advertisement"
    vacancy.last_seen = now
    if not previous:
        session.add(
            Observation(
                vacancy_id=vacancy.id,
                source_id=spec.source_id,
                identity=identity,
                payload_hash=payload_hash,
                evidence=payload,
                retrieved_at=now,
                last_seen=now,
            )
        )
    if event != "unchanged":
        session.add(VacancyHistory(vacancy_id=vacancy.id, event=event, changes=changes, at=now))
    return vacancy, event


def restore_marine_details(session: Session, profile: dict) -> set[int]:
    """Recover a matching prior body without treating it as a new observation or verification."""
    restored: set[int] = set()
    query = select(Vacancy).where(
        Vacancy.source_id == "marine-careernet-jobs",
        Vacancy.status == "active",
        Vacancy.eligibility == GREECE_BASED,
        or_(Vacancy.description.endswith("..."), Vacancy.description.endswith("…")),
    )
    for vacancy in session.scalars(query):
        history = session.scalars(
            select(Observation)
            .filter_by(vacancy_id=vacancy.id, source_id=vacancy.source_id)
            .order_by(Observation.last_seen.desc(), Observation.id.desc())
        )
        # Stop at the first differing observation. Never skip a newer edit in
        # order to recover a longer, but superseded, historical description.
        latest = next(history, None)
        if not latest or latest.evidence.get("description") != vacancy.description:
            continue
        card = Posting.model_validate(latest.evidence)
        fields = card.model_dump(exclude={"description", "evidence"})
        for observation in history:
            detail = Posting.model_validate(observation.evidence)
            if detail.model_dump(exclude={"description", "evidence"}) != fields:
                break
            if detail.description == card.description:
                continue
            if (
                detail.evidence.get("listing_only")
                or not marine_preview_matches(vacancy, card, detail.description)
                or geography(detail) != (vacancy.eligibility, vacancy.working_arrangement)
            ):
                break
            before = vacancy.description_hash
            vacancy.description = detail.description
            vacancy.description_hash = digest(normalize(detail.description))
            session.add(
                VacancyHistory(
                    vacancy_id=vacancy.id,
                    event="description_restored",
                    changes={
                        "observation_id": observation.id,
                        "description_hash": {"before": before, "after": vacancy.description_hash},
                    },
                )
            )
            restored.add(vacancy.id)
            break
    if restored:
        rescore(session, profile, vacancy_ids=restored)
    return restored


def reconcile_careernet_vacancies(session: Session) -> int:
    groups: dict[tuple[int, str], list[Vacancy]] = defaultdict(list)
    for vacancy in session.scalars(
        select(Vacancy).where(
            Vacancy.source_id.in_(("seed-careernet-gr", "marine-careernet-jobs")),
            Vacancy.eligibility == GREECE_BASED,
            Vacancy.status == "active",
        )
    ):
        if publisher_ad := careernet_ad_id(vacancy.source_url):
            groups[(vacancy.employer_id, publisher_ad)].append(vacancy)
    return merge_advertisements(session, groups.values())


def reconcile_position_panels(session: Session) -> int:
    """Retain every observation, matching only panels with identical ad content."""
    groups: dict[tuple, list[Vacancy]] = defaultdict(list)
    for row in session.scalars(
        select(Vacancy).where(
            Vacancy.source_id == "messaritis-renewables-careers",
            Vacancy.status == "active",
            Vacancy.requisition_id.like("#acceluid%"),
        )
    ):
        code = panel_position_code(row.title, row.requisition_id or "")
        if not code or not row.description or ":~:text=" not in row.source_url:
            continue
        url = re.sub(r"#acceluid[a-f0-9]+:~:text=", "#:~:text=", row.source_url, flags=re.I)
        if row.source_url == url:
            continue
        groups[(row.employer_id, code, row.location, row.title, row.description_hash, url)].append(row)
    for (_, code, _, _, _, url), rows in groups.items():
        for row in rows:
            row.requisition_id = code
            row.source_url = url
            row.canonical_url = canonical(url)
    return merge_advertisements(session, groups.values())


def merge_advertisements(session: Session, groups: Iterable[list[Vacancy]]) -> int:
    tracked = set(session.scalars(select(Application.vacancy_id)))
    merged = 0
    for vacancies in groups:
        if len(vacancies) < 2 or sum(row.id in tracked for row in vacancies) > 1:
            continue
        primary = min(
            vacancies, key=lambda row: (row.id not in tracked, row.industry != "maritime", row.id)
        )
        for duplicate in vacancies:
            if duplicate.id == primary.id:
                continue
            now = utcnow()
            session.execute(
                update(Observation)
                .where(Observation.vacancy_id == duplicate.id)
                .values(vacancy_id=primary.id)
            )
            duplicate.status = "superseded"
            duplicate.updated_at = now
            primary.previously_reported |= duplicate.previously_reported
            primary.first_seen = min(primary.first_seen, duplicate.first_seen)
            primary.last_seen = max(primary.last_seen, duplicate.last_seen)
            session.add_all(
                [
                    VacancyHistory(
                        vacancy_id=duplicate.id,
                        event="superseded",
                        changes={"primary_vacancy_id": primary.id},
                        at=now,
                    ),
                    VacancyHistory(
                        vacancy_id=primary.id,
                        event="duplicate_advertisement",
                        changes={"duplicate_vacancy_id": duplicate.id},
                        at=now,
                    ),
                ]
            )
            merged += 1
    return merged


def rescore(session: Session, profile: dict, *, vacancy_ids: set[int] | None = None) -> int:
    count = 0
    version = json_digest(profile)
    scoring = load_yaml(CONFIG / "scoring.yaml")
    query = select(Vacancy).order_by(Vacancy.id)
    if vacancy_ids is not None:
        query = query.where(Vacancy.id.in_(vacancy_ids))
    for vacancy in session.scalars(query):
        posting = Posting(
            company=vacancy.company_name,
            title=vacancy.title,
            url=vacancy.source_url,
            description=vacancy.description,
            location=vacancy.location,
            country=vacancy.country,
            arrangement=vacancy.working_arrangement,
            employment_type=vacancy.employment_type,
            mandatory=vacancy.mandatory_qualifications,
            salary=vacancy.salary,
        )
        eligibility, arrangement = geography(posting)
        vacancy.normalized_title = title_key(vacancy.title)
        vacancy.eligibility = eligibility
        vacancy.working_arrangement = arrangement
        if eligibility != GREECE_BASED:
            continue
        result = rank(posting, eligibility, vacancy.salary, profile, scoring)
        vacancy.match_score = result.score
        vacancy.seniority = result.seniority
        vacancy.qualification_gaps = result.gaps
        session.merge(
            Match(
                vacancy_id=vacancy.id,
                profile_version=version,
                criteria=result.criteria,
                lower=result.lower,
                upper=result.upper,
                tier=result.tier,
                gate=result.gate,
                evaluated_at=utcnow(),
            )
        )
        count += 1
    return count
