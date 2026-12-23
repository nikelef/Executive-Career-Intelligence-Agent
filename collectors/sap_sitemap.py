"""Job-only SAP careers sitemaps with publisher-specific detail pages."""

import asyncio
import re
from datetime import UTC, datetime, time
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup
from lxml import etree

from app.config import SourceSpec
from collectors.base_collector import Collected, Posting
from collectors.http import TRANSIENT, CollectionError, PublicHTTP
from collectors.parsing import general_application


def job_links(response: httpx.Response, prefixes: tuple[str, ...] = ()) -> list[str]:
    try:
        root = etree.fromstring(
            response.content, etree.XMLParser(resolve_entities=False, no_network=True)
        )
    except etree.XMLSyntaxError as exc:
        raise CollectionError("parser_failure", "Invalid job sitemap XML") from exc
    if etree.QName(root).localname != "urlset" or root.getroottree().docinfo.doctype:
        raise CollectionError("parser_failure", "Expected a job URL set without a DTD")
    rows = root.findall("{*}url")
    if not 1 <= len(rows) <= 5000:
        raise CollectionError("parser_failure", "Empty or oversized job sitemap")
    links: dict[str, None] = {}
    for row in rows:
        url = (row.findtext("{*}loc") or "").strip()
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise CollectionError("invalid_url", "Malformed sitemap link") from exc
        path = unquote(parts.path)
        if prefixes and not path.startswith(prefixes):
            continue
        pattern = r"/(?:[A-Za-z0-9_-]+/)?job/" if prefixes else r"/job/"
        if (
            parts.scheme != "https"
            or parts.netloc != response.url.host
            or parts.query
            or parts.fragment
            or not re.fullmatch(pattern + r"(?!\.{1,2}/)[^/\\?#]+/[0-9]+/", path)
        ):
            raise CollectionError("access_prohibited", "Unexpected destination in job sitemap")
        links[url] = None
    if not 1 <= len(links) <= 500:
        raise CollectionError("parser_failure", "No matching jobs or job sitemap scope exceeded")
    return list(links)


def labeled_posting(soup: BeautifulSoup, source: SourceSpec, listed_url: str, final_url: str) -> Posting:
    fields = {}
    for token in soup.select(".job .joblayouttoken"):
        label = token.select_one(".joblayouttoken-label")
        value = token.select_one(".rtltextaligneligible")
        if label and value:
            fields[label.get_text(strip=True).rstrip(":")] = value.get_text(" ", strip=True)
    title = soup.select_one(".job h1")
    location = fields.get("Primary Location") or fields.get("City") or fields.get("Location")
    date = fields.get("Posting Start Date") or fields.get("Date")
    body = (
        fields.get("Job Description")
        or fields.get("Description")
        or " ".join(
            node.get_text(" ", strip=True) for node in soup.select('.job [itemprop="description"]')
        )
    )
    if not title or not location or not date or not body.strip():
        raise ValueError("Missing labeled job fields")
    zone = ZoneInfo(source.options["publication_timezone"])
    posted = datetime.strptime(date, source.options["publication_format"]).replace(tzinfo=zone)
    closing = None
    if pattern := source.options.get("application_deadline_pattern"):
        if match := re.search(pattern, body):
            deadline = datetime.strptime(match[1], "%d.%m.%Y")
            closing = datetime.combine(deadline.date(), time.max, zone).astimezone(UTC)
    return Posting(
        company=source.options["employer"],
        title=fields.get("Title") or title.get_text(" ", strip=True),
        url=final_url,
        requisition=fields.get("Requisition ID") or fields.get("Job ID") or listed_url.split("/")[-2],
        location=source.options.get("site_labels", {}).get(location, location),
        published_at=posted.astimezone(UTC).replace(tzinfo=None),
        closing_at=closing.replace(tzinfo=None) if closing else None,
        description=body.strip(),
        evidence={
            "listing_url": source.career_url,
            "sitemap_job_url": listed_url,
            "listed_location": location,
        },
    )


def sap_posting(response: httpx.Response, source: SourceSpec, listed_url: str) -> Posting:
    # SAP redirects a numeric sitemap link to a localized requisition URL.
    path = response.url.path
    if "/job/" not in path or response.url.host != urlsplit(listed_url).hostname:
        raise ValueError("Missing job detail page")
    soup = BeautifulSoup(response.text, "lxml")
    if source.options.get("sap_labeled_fields"):
        return labeled_posting(soup, source, listed_url, str(response.url))
    title = soup.select_one(".job .joblayouttoken h1")
    date = soup.select_one(".job .joblayouttoken.displayTMD")
    body = soup.select_one(".job .joblayouttoken.displayTMD + .joblayouttoken")
    if not title or not date or not body:
        raise ValueError("Missing SAP job fields")
    label = date.get_text(strip=True)
    short_year = (
        source.source_id == "seed-metlen"
        and path.rstrip("/").endswith("-el_GR")
        and re.fullmatch(r"\d{2}/\d{2}/\d{2}", label)
    )
    day = datetime.strptime(label, "%d/%m/%y" if short_year else "%d/%m/%Y")
    local = day.replace(tzinfo=ZoneInfo(source.options["publication_timezone"]))
    # Only use reviewed site labels present on both publisher URLs. The employer's
    # country and the sitemap's lastmod are not vacancy location or posting date.
    original = unquote(urlsplit(listed_url).path)
    location = next(
        (
            label
            for prefix, label in source.options.get("job_site_prefixes", {}).items()
            if original.startswith(f"/job/{prefix}-") and path.startswith(f"/job/{prefix}-")
        ),
        None,
    )
    return Posting(
        company=source.options["employer"],
        title=title.get_text(" ", strip=True),
        url=str(response.url),
        requisition=path.rstrip("/").rsplit("/", 1)[-1],
        location=location,
        published_at=local.astimezone(UTC).replace(tzinfo=None),
        description=body.get_text(" ", strip=True).removeprefix("Job Description:").strip(),
        evidence={"listing_url": source.career_url, "sitemap_job_url": listed_url},
    )


async def collect_sap_sitemap(client: PublicHTTP, source: SourceSpec, url: str) -> Collected:
    index = await client.get(url, source)
    links = job_links(index, tuple(source.options.get("sitemap_path_prefixes", [])))
    result = Collected(response_status=index.status_code, pages=1)
    seen: set[str] = set()
    queue = iter(links)

    async def read_jobs() -> None:
        for link in queue:
            if result.partial_reason:
                return
            try:
                response = await client.get(link, source)
                result.pages += 1
                posting = sap_posting(response, source, link)
            except CollectionError as exc:
                if exc.status in {404, 410}:
                    result.unavailable_details += 1
                    result.skipped += 1
                    continue
                result.partial_reason = f"SAP job detail unavailable ({exc.outcome})"
                result.retryable |= exc.outcome in TRANSIENT
                result.response_status = exc.status
                return
            except ValueError:
                result.rejected += 1
                continue
            if posting.url in seen or general_application(posting.title):
                result.skipped += 1
                continue
            seen.add(posting.url)
            result.postings.append(posting)

    await asyncio.gather(*(read_jobs() for _ in range(min(2, source.max_concurrency))))
    if result.unavailable_details == len(links):
        result.partial_reason = "All SAP job links returned HTTP 404 or 410"
    return result
