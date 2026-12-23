import json
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from pydantic import ValidationError

from collectors.base_collector import Posting, date_value


def panel_position_code(title: str, target: str) -> str | None:
    """Prefer the advertised position code when the accordion ID changes on reload."""
    if not re.fullmatch(r"#acceluid[a-f0-9]+", target, re.I):
        return None
    match = re.search(r"\(Κωδικός\s+θέσης\s*:\s*([A-Z0-9_-]+)\s*\)", title, re.I)
    return match[1] if match else None


def clean(value: Any) -> str:
    if not value:
        return ""
    return " ".join(BeautifulSoup(str(value), "lxml").get_text(" ", strip=True).split())


def nodes(value: Any):
    if isinstance(value, dict):
        yield value
        for key in ("@graph", "itemListElement", "item", "mainEntity"):
            yield from nodes(value.get(key))
    elif isinstance(value, list):
        for item in value:
            yield from nodes(item)


def structured(
    html: str | BeautifulSoup, url: str, company: str | None = None
) -> tuple[list[Posting], int]:
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "lxml")
    postings = []
    rejected = 0
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            root = json.loads(script.string or script.get_text())
        except (ValueError, RecursionError):
            rejected += 1
            continue
        for row in nodes(root):
            kinds = row.get("@type", [])
            types = kinds if isinstance(kinds, list) else [kinds]
            if not any(
                kind in ("JobPosting", "https://schema.org/JobPosting", "http://schema.org/JobPosting")
                for kind in types
            ):
                continue
            try:
                org = row.get("hiringOrganization") or {}
                locations = row.get("jobLocation") or []
                if isinstance(locations, dict):
                    locations = [locations]
                addresses = [item.get("address") or {} for item in locations if isinstance(item, dict)]
                countries = set()
                labels = []
                for address in addresses:
                    if isinstance(address, str):
                        labels.append(address)
                        continue
                    country = address.get("addressCountry")
                    if isinstance(country, dict):
                        country = country.get("name")
                    if country:
                        countries.add(str(country))
                    labels.append(
                        ", ".join(
                            str(part)
                            for part in (
                                address.get("addressLocality"),
                                address.get("addressRegion"),
                                country,
                            )
                            if part
                        )
                    )
                scope = row.get("applicantLocationRequirements") or []
                requirements = scope if isinstance(scope, list) else [scope]
                allowed = ", ".join(
                    str(item["name"])
                    for item in requirements
                    if isinstance(item, dict) and item.get("name")
                )
                identifier = row.get("identifier")
                salary = row.get("baseSalary") or {}
                money = salary.get("value", {}) if isinstance(salary, dict) else {}
                compensation = {}
                if isinstance(money, dict) and money:
                    compensation = {
                        "min": money.get("minValue", money.get("value")),
                        "max": money.get("maxValue", money.get("value")),
                        "currency": salary.get("currency"),
                        "period": money.get("unitText"),
                        "type": "published_base",
                        "evidence": "JobPosting.baseSalary",
                    }
                apply = row.get("applicationUrl")
                location_type = row.get("jobLocationType")
                remote = location_type == "TELECOMMUTE" or location_type == ["TELECOMMUTE"]
                if remote and not any(labels) and not locations and len(requirements) == 1 and allowed:
                    labels.append(allowed)
                posting = Posting(
                    company=org.get("name") or company or "",
                    title=row.get("title") or row.get("name"),
                    url=urljoin(url, row.get("url") or url),
                    application_url=urljoin(url, apply) if apply else None,
                    requisition=identifier.get("value")
                    if isinstance(identifier, dict) and isinstance(identifier.get("value"), str)
                    else None,
                    description=clean(row.get("description"))
                    + (f" Eligible locations: {allowed}" if allowed else ""),
                    location="; ".join(filter(None, labels)) or None,
                    country=next(iter(countries)) if len(countries) == 1 else None,
                    arrangement="remote" if remote else None,
                    employment_type=" / ".join(row["employmentType"])
                    if isinstance(row.get("employmentType"), list)
                    else row.get("employmentType"),
                    published_at=date_value(row.get("datePosted")),
                    closing_at=date_value(row.get("validThrough")),
                    salary=compensation,
                    evidence={"job_posting": row},
                    mandatory=[clean(row["qualifications"])] if row.get("qualifications") else [],
                )
                postings.append(posting)
            except (ValidationError, TypeError, AttributeError, ValueError):
                rejected += 1
    return postings, rejected


def general_application(title: str) -> bool:
    if title.strip().lstrip(".").strip().casefold() == "join our talent network":
        return True
    if re.search(r"\btalent community(?:\s*\(open application\))?\s*$", title, re.I) or re.match(
        r"stay connected\s*[-–—]\s*talent community\b", title.strip(), re.I
    ):
        return True
    return title.strip().casefold() in {
        "future openings",
        "open application",
        "general application",
        "express your interest",
        "join us",
        "talent pool",
        "submit your cv",
        "submit your cv for future openings",
        "submit your resume for future consideration",
        "στείλτε το βιογραφικό σας",
    }
