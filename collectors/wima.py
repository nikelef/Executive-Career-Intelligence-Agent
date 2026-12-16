"""Verify reviewed marine businesses against their public WIMA profiles."""

import re

from bs4 import BeautifulSoup

from app.config import SourceSpec
from app.registry import normalize
from app.source_websites import website_host
from collectors.base_collector import Collected
from collectors.http import CollectionError, PublicHTTP

WIMA_DIRECTORY = "https://wima.gr/en/members/"
PROFILES = "https://wima.gr/en/business/"


def greek_office(address: str) -> bool:
    if not re.search(r"\d", address) or re.search(r"@|\+|www\.|\d{7}", address):
        return False
    text = normalize(address)
    return text.endswith(" greece") or bool(
        re.search(r"\b(?:185 ?\d{2} piraeus|piraeus 185 ?\d{2})$", text)
    )


def member_profile(html: str, url: str, expected: str) -> dict:
    page = BeautifulSoup(html, "lxml")
    [title] = page.select("h1.bd-profile-title")
    name = title.get_text(" ", strip=True)
    entries = page.select(".bd-profile-contacts li")
    if name != expected or not entries:
        raise ValueError("Missing or changed WIMA business")
    # Never retain the contact list, phone numbers, staff or e-mail addresses.
    address = " ".join(entries[0].stripped_strings)
    if len(address) > 200 or not greek_office(address):
        raise ValueError("Unconfirmed Greek office")
    sites = {
        str(a["href"])
        for a in page.select(".bd-profile-contacts li a[href]")
        if website_host(str(a["href"])) not in {None, "wima.gr"}
    }
    return {
        "name": name,
        "url": url,
        "listed_url": next(iter(sites)) if len(sites) == 1 else None,
        "country": "GR",
        "sector": "maritime",
        "directory": "WIMA",
        "evidence": address,
    }


async def collect_wima(client: PublicHTTP, source: SourceSpec) -> Collected:
    members = source.options.get("marine_businesses")
    if (
        source.source_id != "wima-members"
        or source.career_url != WIMA_DIRECTORY
        or not isinstance(members, dict)
        or not members
    ):
        raise CollectionError("configuration_missing", "Missing WIMA profile approvals")
    result = Collected()
    for slug, name in members.items():
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise CollectionError("configuration_missing", "Invalid WIMA profile")
        url = f"{PROFILES}{slug}/"
        response = await client.get(url, source)
        if str(response.url) != url:
            raise CollectionError("parser_failure", "WIMA profile redirected")
        result.response_status = response.status_code
        result.pages += 1
        try:
            result.items.append(member_profile(response.text, url, name))
        except ValueError as exc:
            raise CollectionError("parser_failure", f"Check WIMA profile {slug}") from exc
    return result
