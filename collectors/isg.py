"""ISG's public search form, scoped to the Greece location filter."""

import re
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from lxml import etree

from app.config import SourceSpec
from collectors.base_collector import Collected, Posting
from collectors.http import ISG_SEARCH, CollectionError, PublicHTTP


def greece_selection(response: httpx.Response) -> tuple[str, str, str, str]:
    page = BeautifulSoup(response.content, "lxml")
    form = page.select_one('form[name="formSearchCriteria"][method="post"]')
    if not form or urljoin(str(response.url), str(form.get("action"))) != str(response.url):
        raise ValueError("Unexpected ISG search form")
    tree = form.select_one(".dienstort-tree")
    state = form.select_one('input[type="hidden"][name="javax.faces.ViewState"]')
    window = form.select_one('input[type="hidden"][name="javax.faces.ClientWindow"]')
    if not tree or not state or not window:
        raise ValueError("ISG location selector or form state missing")
    number = str(window["value"])
    if str(response.url) != f"{ISG_SEARCH}?dswid={number}":
        raise ValueError("ISG search window mismatch")
    rows = [
        item
        for item in tree.select("li.ui-treenode-leaf[data-rowkey]")
        if item.get_text(" ", strip=True) == "Greece"
    ]
    if len(rows) != 1:
        raise ValueError("ISG does not offer a unique Greece location")
    return number, str(state["value"]), str(tree["id"]), str(rows[0]["data-rowkey"])


def search_results(content: bytes) -> Collected:
    root = etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))
    if (
        root.tag != "partial-response"
        or root.find("error") is not None
        or root.find("redirect") is not None
    ):
        raise ValueError("ISG did not return a job search update")
    [counter] = root.findall('./changes/update[@id="formSearchCriteria:resultcount"]')
    [table] = root.findall('./changes/update[@id="stellenangebote"]')
    count = BeautifulSoup(counter.text or "", "lxml").get_text(" ", strip=True)
    total = re.fullmatch(r"(\d+) Search Results?", count)
    listing = BeautifulSoup(table.text or "", "lxml")
    body = listing.select_one('tbody[id="stellenangebote:inseratDataTable_data"]')
    if not total or not body:
        raise ValueError("Missing ISG job count or results table")
    rows = body.select("tr[data-ri]")
    if len(rows) != int(total[1]):
        raise ValueError("ISG returned only part of the Greece results")
    if not rows and not body.select_one("tr.ui-datatable-empty-message"):
        raise ValueError("Missing ISG empty result message")
    result = Collected(response_status=200, pages=2)
    seen = set()
    for row in rows:
        link = row.select_one('.description a[href^="/jobs/ad/"]:has(h5)')
        title = link.select_one("h5") if link else None
        place = row.select_one(".place small")
        date = row.select_one(".description .col-lg-3:not(.place) small")
        if not link or not title or not place or not date:
            raise ValueError("Incomplete ISG job card")
        path = urlsplit(str(link["href"])).path
        ad = re.fullmatch(r"/jobs/ad/([A-Za-z0-9_%().+-]+)-(\d+)", path)
        if not ad or ad[2] in seen:
            raise ValueError("Missing or repeated ISG job number")
        seen.add(ad[2])
        countries = [part.strip() for part in place.get_text(" ", strip=True).split(",")]
        if "Greece" not in countries:
            raise ValueError("ISG did not apply the Greece filter")
        # This board also returns international vacancies listing several countries.
        published = datetime.strptime(date.get_text(" ", strip=True), "%b %d, %Y")
        published = published.replace(tzinfo=ZoneInfo("Europe/Athens")).astimezone(UTC)
        summary = row.select_one('a[href^="/jobs/ad/"]:not(:has(h5))')
        result.postings.append(
            Posting(
                company="ISG Greece",
                title=title.get_text(" ", strip=True),
                requisition=ad[2],
                location=" or ".join(countries),
                url=f"https://www.isg.com{path}?displayISGJob=1",
                description=summary.get_text(" ", strip=True) if summary else "",
                published_at=published.replace(tzinfo=None),
                evidence={"listing_url": ISG_SEARCH, "location_filter": "Greece"},
            )
        )
    return result


async def collect_isg(client: PublicHTTP, spec: SourceSpec) -> Collected:
    try:
        page = await client.get(ISG_SEARCH, spec)
        response = await client.isg_greece_filter(spec, *greece_selection(page))
        return search_results(response.content)
    except (ValueError, KeyError, etree.XMLSyntaxError) as exc:
        raise CollectionError("parser_failure", "Could not verify the full ISG Greece search") from exc
