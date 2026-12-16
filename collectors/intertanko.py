"""Public country-filtered association search for Greek tanker operators."""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.config import SourceSpec
from app.registry import normalize
from app.source_websites import website_host
from collectors.base_collector import Collected
from collectors.http import INTERTANKO_SEARCH, CollectionError, PublicHTTP


def search_field(page: BeautifulSoup) -> str:
    form = page.select_one("form#searchForm")
    if (
        not form
        or str(form.get("method")).lower() != "post"
        or urljoin(INTERTANKO_SEARCH, str(form.get("action"))) != INTERTANKO_SEARCH
        or not form.select_one('select[name="country"] option[value="Greece"]')
    ):
        raise ValueError("Missing INTERTANKO country filter")
    [control] = form.select('input[type="hidden"][name][value="1"]')
    return str(control["name"])


def member_page(page: BeautifulSoup, number: int) -> tuple[list[dict], int, int]:
    if not page.select_one('#searchForm select[name="country"] option[selected][value="Greece"]'):
        raise ValueError("Missing Greece selection")
    nav = page.select_one("ul.pagination")
    if not nav:
        raise ValueError("No directory pagination")
    current = nav.select_one("li.active")
    if not current or current.get_text(strip=True) != str(number):
        raise ValueError("Wrong directory page")
    numbered = [a for a in nav.select("li.page-item a") if a.get_text(strip=True).isdigit()]
    numbers = [int(a.get_text(strip=True)) for a in numbered]
    if not numbers or numbers != list(range(1, len(numbers) + 1)):
        raise ValueError("Incomplete directory navigation")
    if number < len(numbers):
        next_control = numbered[number]
        if f"setPage({number})" not in str(next_control.get("onclick")):
            raise ValueError("Missing next page control")
    rows = page.select(".compamyPanel")
    if not rows or len(rows) > 30 or (number < len(numbers) and len(rows) != 30):
        raise ValueError("Unexpected INTERTANKO results per page")
    items = []
    for row in rows:
        title = row.select_one("h3")
        location = row.select_one(".address")
        if not title or not location:
            raise ValueError("Incomplete INTERTANKO member")
        name = title.get_text(" ", strip=True)
        address = location.get_text(" ", strip=True)
        # A country-only row can be discovered, but cannot verify an office.
        if not name or normalize(address).split()[-1:] != ["greece"]:
            raise ValueError("Inconsistent INTERTANKO company address")
        # Only Full Members have the published blue member border. Never take
        # phone numbers, staff names or other text outside the address field.
        if "memberPanel" not in row.get("class", []):
            continue
        urls = [
            str(a["href"])
            for a in row.select("a[href]")
            if website_host(str(a["href"])) and "://" not in str(a["href"]).split("://", 1)[-1]
        ]
        items.append(
            {
                "name": name,
                "listed_url": urls[0] if len(urls) == 1 else None,
                "url": INTERTANKO_SEARCH,
                "country": "GR",
                "sector": "maritime",
                "evidence": address,
                "directory": "INTERTANKO",
                "membership": "full",
                "page": number,
            }
        )
    return items, len(numbers), len(rows) - len(items)


async def collect_intertanko(client: PublicHTTP, source: SourceSpec) -> Collected:
    if source.source_id != "seed-intertanko" or source.career_url != INTERTANKO_SEARCH:
        raise CollectionError("configuration_missing", "Unapproved membership search")
    response = await client.get(INTERTANKO_SEARCH, source)
    if str(response.url) != INTERTANKO_SEARCH:
        raise CollectionError("parser_failure", "Member search redirected")
    result = Collected(response_status=response.status_code, pages=1)
    names: set[str] = set()
    total = None
    try:
        for index in range(30):
            field = search_field(BeautifulSoup(response.text, "lxml"))
            response = await client.intertanko_greece(source, field, index)
            result.pages += 1
            rows, count, skipped = member_page(BeautifulSoup(response.text, "lxml"), index + 1)
            if total is not None and count != total:
                raise ValueError("Member search page count changed")
            total = count
            for item in rows:
                key = normalize(item["name"])
                if key in names:
                    raise ValueError("Repeated full member")
                names.add(key)
            result.items.extend(rows)
            result.skipped += skipped
            if index + 1 == count and result.items:
                return result
    except (ValueError, TypeError, KeyError) as exc:
        raise CollectionError(
            "parser_failure", "Could not confirm the entire Greek member list"
        ) from exc
    raise CollectionError("parser_failure", "Member search incomplete")
