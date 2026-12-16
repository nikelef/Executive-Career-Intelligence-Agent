"""Read only the reviewed business records in the HSA Companies panel."""

import re

from bs4 import BeautifulSoup

from app.config import SourceSpec
from app.registry import normalize
from app.source_websites import website_host
from collectors.base_collector import Collected
from collectors.http import CollectionError, PublicHTTP

HSA_SOURCE = "seed-hellenic-shipbrokers-association"
HSA_DIRECTORY = "https://www.hsa.gr/members/"


def greek_business_address(value: str) -> bool:
    if not 15 <= len(value) <= 175 or not re.search(r"\d", value):
        return False
    if re.search(r"@|\+|www\.|https?:|(?:\d[.\s()\-]*){8,}|\b(?:tel|fax|mobile)\b", value, re.I):
        return False
    return bool(re.search(r"\b(?:greece|piraeus|1\d\d ?\d{2} (?:kifissia )?athens)$", normalize(value)))


async def collect_hsa(client: PublicHTTP, source: SourceSpec) -> Collected:
    names = source.options.get("reviewed_companies")
    if (
        source.source_id != HSA_SOURCE
        or source.career_url != HSA_DIRECTORY
        or not isinstance(names, list)
        or not names
        or not all(isinstance(name, str) and name.strip() for name in names)
        or len(set(names)) != len(names)
    ):
        raise CollectionError("configuration_missing", "Invalid HSA company approvals")
    response = await client.get(HSA_DIRECTORY, source)
    page = BeautifulSoup(response.text, "lxml")
    panels = page.select('.hsa-dir__grid[data-panel="companies"]')
    if str(response.url) != HSA_DIRECTORY or len(panels) != 1:
        raise CollectionError("parser_failure", "Expected one HSA companies panel")

    # The separate members panel contains people. Never read or retain its cards.
    result = Collected(pages=1, response_status=response.status_code)
    reviewed = set(names)
    seen: set[str] = set()
    for card in panels[0].select(":scope > article.hsa-dir__card"):
        heading = card.select_one(":scope > h3.hsa-dir__name")
        name = heading.get_text(" ", strip=True) if heading else ""
        if name not in reviewed:
            continue
        if name in seen:
            raise CollectionError("parser_failure", "Ambiguous HSA business name")
        seen.add(name)
        lines = card.select(":scope > .hsa-dir__line")
        address = lines[0].get_text(" ", strip=True) if lines else ""
        if not greek_business_address(address):
            continue
        website = card.select_one(":scope > a.hsa-dir__web[href]")
        url = str(website["href"]) if website else ""
        result.items.append(
            {
                "name": name,
                "url": HSA_DIRECTORY,
                "listed_url": url if website_host(url) else None,
                "country": "GR",
                "sector": "maritime",
                "directory": "HSA",
                "evidence": address,
            }
        )
    if len(result.items) != len(reviewed):
        result.partial_reason = "One or more reviewed HSA companies or office addresses changed"
    return result
