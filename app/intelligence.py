import re
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import SourceSpec
from app.db import utcnow
from app.models import Discovery, Employer, Intelligence
from app.registry import employer_for, normalize
from app.vacancies import digest, json_digest
from collectors.base_collector import date_value

EVENTS = {
    "fleet_expansion": r"fleet expansion|newbuild(?:ing)? order|ordered .*vessels",
    "industrial_facility": r"new (?:factory|facility|manufacturing plant)|opens? .*facility",
    "engineering_contract": r"contract award|awarded .*contract|contract to build",
    "funding": r"raised .*funding|funding round|series [abc] funding",
    "acquisition": r"acquisition of|agreement to acquire",
    "new_operations": r"new subsidiary|expanding .*operations|opens? .*office|establishes? .*division",
    "investment": r"investment of|invests? .*million|infrastructure project",
}


def ingest_item(session: Session, source: SourceSpec, item: dict) -> int:
    if source.adapter == "directory":
        if source.options.get("ignore_discoveries"):
            return 0
        name = " ".join(str(item["name"]).split())
        if len(normalize(name)) < 2:
            return 0
        company = employer_for(session, name, item.get("sector"))
        url_hash = digest(item["url"])
        if not session.scalar(
            select(Discovery).filter_by(
                employer_id=company.id, source_id=source.source_id, source_url_hash=url_hash
            )
        ):
            session.add(
                Discovery(
                    employer_id=company.id,
                    source_id=source.source_id,
                    source_url_hash=url_hash,
                    source_url=item["url"],
                    evidence=item,
                    status="pending",
                )
            )
            return 1
        return 0
    evidence = f"{item['title']} {item.get('description', '')}"
    event = next(
        (name for name, expression in EVENTS.items() if re.search(expression, evidence, re.I)), None
    )
    if not event:
        return 0
    identity = json_digest([item["url"], item["title"]])
    if session.scalar(select(Intelligence).filter_by(key=identity)):
        return 0
    announced_company = (
        employer_for(session, item["company"], source.sector) if item.get("company") else None
    )
    published = date_value(item.get("published_at"))
    if not published and item.get("published_at"):
        try:
            published = date_value(parsedate_to_datetime(item["published_at"]).isoformat())
        except (ValueError, TypeError):
            pass
    session.add(
        Intelligence(
            key=identity,
            source_id=source.source_id,
            employer_id=announced_company.id if announced_company else None,
            event_type=event,
            source_url=item["url"],
            published_at=published,
            facts={
                "headline": item["title"],
                "source_evidence": evidence[:4000],
                "company": item.get("company"),
                "event_date": None,
                "publication_date": published.isoformat() if published else None,
                "location": None,
                "investment_amount": None,
                "announced_job_count": None,
                "industry": source.sector,
            },
            inference={
                "confidence": "keyword signal; requires review",
                "potential_future_roles": [],
                "candidate_relevance": None,
                "recommended_follow_up": "Review the original announcement.",
            },
        )
    )
    return 1


def validate_employer(
    session: Session,
    employer_id: int,
    website: str,
    career_url: str | None,
    country: str | None,
    sector: str | None,
) -> Employer:
    employer = session.get(Employer, employer_id)
    if not employer:
        raise ValueError("Employer does not exist")
    for url in filter(None, (website, career_url)):
        parsed = urlsplit(url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username is not None:
            raise ValueError("An official HTTP(S) URL is required")
    employer.website = website
    employer.career_url = career_url
    employer.country = country or employer.country
    employer.sector = sector or employer.sector
    employer.validated_at = utcnow()
    for entry in session.scalars(
        select(Discovery).where(Discovery.employer_id == employer_id, Discovery.status != "ignored")
    ):
        entry.status = "reviewed"
    return employer


def career_candidates(html: str, base: str) -> list[str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    links = set()
    for link in soup.select("a[href]"):
        target = urljoin(base, str(link["href"]))
        parsed = urlsplit(target)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and re.search(
                r"\b(?:careers?|jobs?|vacancies|εργασια|καριερα)\b",
                normalize(f"{link.get_text(' ', strip=True)} {parsed.path}"),
            )
        ):
            links.add(target)
    return sorted(links)
