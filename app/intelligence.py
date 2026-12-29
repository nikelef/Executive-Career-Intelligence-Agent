import re
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import SourceSpec
from app.db import utcnow
from app.models import Discovery, Employer, Intelligence
from app.registry import employer_for, normalize
from app.source_websites import identity_key, website_host
from app.vacancies import digest, json_digest
from collectors.base_collector import date_value
from collectors.hsa import HSA_DIRECTORY, HSA_SOURCE, greek_business_address
from collectors.http import INTERTANKO_SEARCH
from collectors.wima import PROFILES, WIMA_DIRECTORY, greek_office

EVENTS = {
    "executive_change": (
        r"\b(?:appoints?|names?|appointment of|resignation of|departure of|steps? down as|new)\b"
        r".{0,70}\b(?:ceo|coo|cfo|cto|chief (?:executive|operating|financial|technology) officer|"
        r"managing director|general manager|chairman|chairwoman)\b|"
        r"\b(?:ceo|coo|cfo|cto|chief executive|managing director)\b.{0,50}"
        r"\b(?:resigns?|steps? down|retires?|leaves|depart(?:s|ure))\b|"
        r"\b(?:διορισμοσ|παραιτηση|αποχωρηση|νεοσ|νεα|αναλαμβανει)\b.{0,60}"
        r"\b(?:διευθυνων συμβουλοσ|διευθυνοντοσ συμβουλου|διευθυνουσα συμβουλοσ|"
        r"γενικοσ διευθυντησ|γενικου διευθυντη|ceo|coo|cfo|cto)\b"
    ),
    "reorganisation": (
        r"\b(?:management restructur(?:ing|e)|organisational restructuring|organizational restructuring|"
        r"reorganizes? (?:its )?(?:leadership|management|business units)|"
        r"αλλαγ(?:η|εσ) στη διοικηση|αναδιοργανωση (?:τησ )?(?:διοικησησ|του ομιλου|ομιλου))\b"
    ),
    "contract_update": r"\b(?:contract (?:amendment|addendum|extension)|τροποποιηση συμβασησ)\b",
    "partnership_intent": r"\b(?:signs?|signed) (?:a |an )?(?:mou|memorandum of understanding)\b",
    "project_award": (
        r"\b(?:wins?|secures?|awarded)\b.{0,70}\b(?:contract|tender|grant|concession)\b|"
        r"\bsigns? (?:a |an |the )?(?:new )?(?:contract|grant agreement|concession)\b|"
        r"\b(?:eu funding awarded|awarded eu funding|grant agreement signed|"
        r"κατακυρωσησ? (?:του )?(?:διαγωνισμου|εργου|συμβασησ)|ανελαβε (?:το )?εργο|"
        r"ενταξη (?:του )?εργου στο εσπα|χρηματοδοτηση απο το ταμειο ανακαμψησ)\b"
    ),
    "expansion": (
        r"\b(?:launches?|opens?|establishes?|inaugurates?) (?:a |its )?(?:first |new )?"
        r"(?:branch|office|hub|division|business unit|distribution cent(?:re|er)|production line)\b|"
        r"\b(?:capacity expansion|expands? (?:its )?(?:production|capacity|fleet)|"
        r"νε[αο] (?:γραφειο|υποκαταστημα|γραμμη παραγωγησ|κεντρο διανομησ)|"
        r"επεκταση (?:τησ |των |του )?(?:παραγωγησ|εγκαταστασεων|στολου))\b"
    ),
    "fleet_expansion": r"fleet expansion|newbuild(?:ing)? order|ordered .*vessels|παραγγελια .*πλοι",
    "industrial_facility": r"new (?:factory|facility|manufacturing plant)|opens? .*facility|νε[αο] (?:εργοστασιο|μοναδα|εγκατασταση)",
    "engineering_contract": r"contract award|awarded .*contract|contract to build|signs? (?:stage \d+ )?contracts? with|αναθεση (?:του )?εργου|υπογραφη (?:τησ )?συμβασησ",
    "funding": r"raised .*funding|funding round|series [abc] funding|γυροσ χρηματοδοτησησ|εξασφαλισε χρηματοδοτηση",
    "acquisition": r"acquisition of|agreement to acquire|εξαγορα (?!ιδιων μετοχ)|εγκρινει την αποκτηση|αποκτηση αποκλειστικου ελεγχου",
    "workforce_programme": r"graduate employment programme|προγραμμα απασχολησησ",
    "industrial_partnership": r"signed a (?:trilateral|teaming) agreement|συναπτουν στρατηγικη συνεργασια",
    "programme_announcement": r"announcement of .*new national space progr[ae]m|info day .*phase [ivx]+ of the national space programme",
    "project_commissioning": r"εναρξη λειτουργιασ (?:τησ|του) πρωτ[ηο]",
    "new_operations": r"new subsidiary|expanding .*operations|opens? .*office|establishes? .*division|νεα θυγατρικη|επεκταση δραστηριοτητων",
    "investment": r"investment of|invests? .*million|infrastructure project|επενδυση (?:υψουσ|[0-9])|επενδυει [0-9]",
}


def shipping_evidence(source: SourceSpec, item: dict) -> str | None:
    if source.options.get("verify_greek_shipping_members") is not True or item.get("country") != "GR":
        return None
    address = item.get("evidence", "")
    if source.source_id == HSA_SOURCE:
        if (
            source.career_url == HSA_DIRECTORY == item.get("url")
            and item.get("directory") == "HSA"
            and item.get("name") in source.options.get("reviewed_companies", [])
            and greek_business_address(address)
        ):
            return "Reviewed HSA Companies entry with a published Greek business address"
        return None
    if source.source_id == "wima-members":
        slug = item["url"].removeprefix(PROFILES).removesuffix("/")
        if (
            source.career_url == WIMA_DIRECTORY
            and item.get("directory") == "WIMA"
            and re.fullmatch(r"[a-z0-9-]+", slug)
            and item["url"] == f"{PROFILES}{slug}/"
            and source.options.get("marine_businesses", {}).get(slug) == item["name"]
            and greek_office(address)
        ):
            return "Reviewed WIMA marine service or equipment business with a Greek office"
        return None
    if not normalize(address).endswith(" greece"):
        return None
    if source.source_id == "seed-intercargo":
        return "Full INTERCARGO member with a published Greek address"
    if (
        source.source_id == "seed-intertanko"
        and item.get("directory") == "INTERTANKO"
        and item.get("membership") == "full"
        and item["url"] == source.career_url == INTERTANKO_SEARCH
        and re.search(r"\d", address)
    ):
        return "Full INTERTANKO member with a published Greek address"
    return None


def ingest_item(session: Session, source: SourceSpec, item: dict, *, complete: bool = False) -> int:
    if source.adapter == "directory":
        if source.options.get("ignore_discoveries"):
            return 0
        name = " ".join(str(item["name"]).split())
        if len(normalize(name)) < 2:
            return 0
        basis = shipping_evidence(source, item)
        company = None
        ambiguous = False
        if source.source_id == "seed-intertanko" and name in source.options.get("member_names", {}):
            company = employer_for(session, source.options["member_names"][name], item.get("sector"))
        elif source.source_id in {"seed-intercargo", "seed-intertanko", "wima-members", HSA_SOURCE}:
            key = identity_key(name)
            matches = [
                employer
                for employer in session.scalars(
                    select(Employer).where(Employer.normalized_name.startswith(key))
                )
                if identity_key(employer.name) == key
            ]
            if len(matches) == 1:
                company = matches[0]
            ambiguous = len(matches) > 1
        company = company or employer_for(session, name, item.get("sector"))
        url_hash = digest(item["url"])
        existing = session.scalar(
            select(Discovery).filter_by(
                employer_id=company.id, source_id=source.source_id, source_url_hash=url_hash
            )
        )
        verified = bool(
            complete
            and basis
            and not ambiguous
            and company.country in {None, "GR", "Greece"}
            and (
                company.sector in {None, "maritime"}
                or (company.sector == "general" and not company.validated_at)
            )
            and (existing is None or existing.status != "ignored")
            and "/" not in name
        )
        if verified:
            website = item.get("listed_url")
            if not company.website and website and website_host(website):
                company.website = website
            company.country = "GR"
            company.sector = "maritime"
            company.validated_at = company.validated_at or utcnow()
            item = {**item, "validation_basis": basis}
        if not existing:
            session.add(
                Discovery(
                    employer_id=company.id,
                    source_id=source.source_id,
                    source_url_hash=url_hash,
                    source_url=item["url"],
                    evidence=item,
                    status="reviewed" if verified else "pending",
                )
            )
            return 1
        if verified and existing.status != "ignored":
            existing.status = "reviewed"
            existing.evidence = item
        return 0
    if source.adapter != "news_rss" or not website_host(item.get("url") or ""):
        return 0
    evidence = f"{item['title']} {item.get('description', '')}"[:4000]
    text = normalize(evidence)
    if re.search(
        r"\b(?:own shares|ιδιων μετοχων|rumou?rs?|unconfirmed|denies|not awarded|"
        r"no plans to|διαψευδει|διαψευση|φημεσ)\b",
        normalize(item["title"]),
    ):
        return 0
    event = next((name for name, expression in EVENTS.items() if re.search(expression, text)), None)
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
                "source_evidence": evidence,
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
