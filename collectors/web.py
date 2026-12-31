import asyncio
import json
import re
from datetime import UTC, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from math import ceil
from urllib.parse import quote, unquote, urljoin, urlsplit
from zoneinfo import ZoneInfo

import feedparser
import httpx
from bs4 import BeautifulSoup, Tag
from lxml import etree
from pydantic import ValidationError
from soupsieve import SelectorSyntaxError

from app.config import SourceSpec, careernet_accounts
from app.db import utcnow
from app.ranking import GREEK_COUNTRIES
from app.registry import normalize
from app.source_websites import website_host
from collectors.ats import personio_postings
from collectors.base_collector import Collected, Posting, date_value
from collectors.greek_notices import (
    confirm_shore_notice,
    plastika_positions,
    read_odes_role,
    stasy_notices,
)
from collectors.hsa import HSA_SOURCE, collect_hsa
from collectors.http import TRANSIENT, CollectionError, PublicHTTP
from collectors.international import collect_index, greek_location
from collectors.intertanko import collect_intertanko
from collectors.isg import collect_isg
from collectors.jobfind import collect_jobfind
from collectors.parsing import clean, general_application, panel_position_code, structured
from collectors.sap_sitemap import collect_sap_sitemap
from collectors.wima import collect_wima

GREEK_MONTHS = (
    "ιανουαριοσ",
    "φεβρουαριοσ",
    "μαρτιοσ",
    "απριλιοσ",
    "μαιοσ",
    "ιουνιοσ",
    "ιουλιοσ",
    "αυγουστοσ",
    "σεπτεμβριοσ",
    "οκτωβριοσ",
    "νοεμβριοσ",
    "δεκεμβριοσ",
)
TEAMTAILOR_NS = "{https://teamtailor.com/locations}"
ISSUER_FEED = "https://athens.euronext.com/en/rss/issuer-announcements"


def check_issuer_feed(response: httpx.Response, source: SourceSpec, feed) -> None:
    """Keep the Exchange's rolling feed tied to its approved route and dated links."""
    url = response.url
    dates = url.params.get_list("date")
    if (
        source.career_url != ISSUER_FEED
        or str(url).partition("?")[0] != ISSUER_FEED
        or (
            url.query
            and (
                set(url.params) != {"date"}
                or len(dates) != 1
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", dates[0])
                or not date_value(dates[0])
            )
        )
        or feed.feed.get("title") != "Issuer Announcements"
        or not feed.entries
        or any(
            not row.get("title")
            or not row.get("published_parsed")
            or website_host(row.get("link", "")) != "athens.euronext.com"
            or urlsplit(row.link).hostname != url.host
            or urlsplit(row.link).scheme != "https"
            for row in feed.entries
        )
    ):
        raise ValueError("Unexpected Athens Exchange feed, issuer links or publication dates")


def recruiter_rss(feed, source: SourceSpec, base: str) -> list[Posting]:
    """Only accept the reviewed rolling feed and its own dated assignment links."""
    opts = source.options
    if (
        base != source.career_url
        or feed.bozo
        or feed.version != "rss20"
        or feed.feed.get("title") != opts["rss_title"]
        or (opts.get("rss_channel") and feed.feed.get("link") != opts["rss_channel"])
        or not feed.entries
        or any(link.get("rel") == "next" for link in feed.feed.get("links", []))
    ):
        raise ValueError("Unexpected or empty recruiter RSS feed")
    jobs = []
    seen = set()
    for row in feed.entries:
        url = row.get("link", "")
        parts = urlsplit(url)
        published = row.get("published_parsed")
        if (
            parts.scheme != "https"
            or parts.netloc != urlsplit(base).netloc
            or not re.fullmatch(opts["listing_path"], parts.path)
            or "\\" in url
            or url in seen
            or not published
            or not row.get("title", "").strip()
        ):
            raise ValueError("Invalid or repeated recruiter RSS listing")
        seen.add(url)
        location = clean(row.get("job_listing_location")).strip(" ,")
        content = next((item.get("value") for item in row.get("content", []) if item.get("value")), None)
        jobs.append(
            Posting(
                title=clean(row["title"]),
                company=opts["employer"],
                url=url,
                description=clean(content or row.get("summary")),
                location=location or None,
                employment_type=row.get("job_listing_job_type"),
                published_at=datetime(*published[:6]),
                evidence={"listing_url": base, "guid": row.get("id"), "published": row.get("published")},
            )
        )
    return jobs


def teamtailor_locations(content: bytes, base: str) -> dict[str, tuple[str | None, str | None]]:
    root = etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))
    result = {}
    for item in root.findall("./channel/item"):
        link = item.findtext("link")
        places = item.findall(f"{TEAMTAILOR_NS}locations/{TEAMTAILOR_NS}location")
        if not link or not places:
            continue
        countries = set()
        labels = []
        for place in places:
            country = (place.findtext(f"{TEAMTAILOR_NS}country") or "").strip()
            city = (place.findtext(f"{TEAMTAILOR_NS}city") or "").strip()
            name = (place.findtext(f"{TEAMTAILOR_NS}name") or "").strip()
            countries.add(country)
            label = ", ".join(part for part in (city or name, country) if part)
            if label:
                labels.append(label)
        location = " or ".join(dict.fromkeys(labels)) or None
        single_country = next(iter(countries), None) if len(countries) == 1 else None
        result[urljoin(base, link.strip())] = (location, single_country or None)
    return result


def phenom_search(soup: BeautifulSoup, key: str) -> tuple[list[dict], int]:
    for script in soup.select("script:not([src])"):
        content = script.get_text()
        assignment = re.search(r"\bphApp\.ddo\s*=\s*(?=\{)", content)
        if assignment:
            break
    else:
        raise ValueError("Missing embedded Phenom job search")
    try:
        payload, _ = json.JSONDecoder().raw_decode(content[assignment.end() :])
        search = payload[key]
        rows = search["data"]["jobs"]
        total = search["totalHits"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid embedded Phenom job search") from exc
    if search.get("status") != 200 or not isinstance(rows, list) or type(total) is not int or total < 0:
        raise ValueError("Invalid embedded Phenom job search")
    return rows, total


def collect_phenom_jobs(
    rows: list[dict], source: SourceSpec, base: str, prefix: str, result: Collected
) -> None:
    for row in rows:
        try:
            job_id = str(row["jobId"])
            if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
                raise ValueError("Invalid Phenom job ID")
            title = row["title"]
            if general_application(title):
                result.skipped += 1
                continue
            result.postings.append(
                Posting(
                    company=source.options["employer"],
                    title=title,
                    url=urljoin(base, f"{prefix}{job_id}"),
                    requisition=job_id,
                    location=row.get("location"),
                    country=row.get("country"),
                    description=clean(row.get("descriptionTeaser")),
                    published_at=date_value(row.get("postedDate")),
                    evidence={
                        "listing_url": base,
                        "text": title,
                        "posted_on_listing": row.get("postedDate"),
                    },
                )
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            result.rejected += 1


def listing_date(
    entry: Tag, options: dict, response_date: str | None = None, *, field: str = "publication"
) -> datetime | None:
    selector = options.get(f"{field}_selector")
    if not selector or (label := entry.select_one(selector)) is None:
        return None
    value = str(label.get("datetime") or label.get("content") or label.get_text(" ", strip=True))
    value = value.replace("\u200b", "").strip()
    if options.get(f"{field}_greek_month"):
        parts = normalize(value).split()
        if len(parts) != 3:
            return None
        day_text, month_name, year_text = parts
        if month_name.endswith("ου"):
            month_name = f"{month_name.removesuffix('ου')}οσ"
        if month_name not in GREEK_MONTHS:
            return None
        value = f"{day_text}/{GREEK_MONTHS.index(month_name) + 1}/{year_text}"
    if options.get(f"{field}_relative_greek"):
        if not response_date:
            return None
        athens = ZoneInfo("Europe/Athens")
        try:
            page_day = parsedate_to_datetime(response_date).astimezone(athens).date()
        except (ValueError, TypeError, OverflowError):
            return None
        ago = re.fullmatch(r"Δημοσιεύθηκε (?:σήμερα|χθες|πριν ([0-9]{1,4}) ημέρες)", value)
        if not ago:
            return None
        days = int(ago[1]) if ago[1] else int(value.endswith("χθες"))
        start = datetime.combine(page_day - timedelta(days=days), time.min, athens)
        return start.astimezone(UTC).replace(tzinfo=None)
    if options.get(f"{field}_day_month"):
        zone = ZoneInfo(options.get(f"{field}_timezone", "Europe/Athens"))
        try:
            reference = parsedate_to_datetime(response_date) if response_date else datetime.now(UTC)
            today = reference.astimezone(zone).date()
            day, month = map(int, value.split("/"))
            year = today.year - ((month, day) > (today.month, today.day))
            return datetime(year, month, day, tzinfo=zone).astimezone(UTC).replace(tzinfo=None)
        except (ValueError, TypeError, OverflowError):
            return None
    if date_format := options.get(f"{field}_format"):
        try:
            published = datetime.strptime(value, date_format)
            if field == "closing" and not any(code in date_format for code in ("%H", "%I", "%M")):
                published = datetime.combine(published.date(), time.max)
            if timezone := options.get(f"{field}_timezone"):
                return published.replace(tzinfo=ZoneInfo(timezone)).astimezone(UTC).replace(tzinfo=None)
            return published
        except ValueError:
            return None
    return date_value(value)


def careernet_advertisers(soup: BeautifulSoup, base: str) -> set[tuple[str, str]]:
    """Keep only public numeric employer filters on the listing's own host."""
    host = urlsplit(base).netloc
    path = {"marine.careernet.gr": "jobs", "www.careernet.gr": "aggelies"}.get(host)
    if not path or urlsplit(base).scheme != "https":
        return set()
    accounts = set()
    for link in soup.select('a[href*="customer="]'):
        account = re.fullmatch(rf"/{path}(?:/all)?\?customer=([1-9]\d{{0,9}})", str(link["href"]))
        if account:
            label = re.sub(r"\s*\(\d+\)$", "", link.get_text(" ", strip=True))
            if label and len(label) <= 150:
                accounts.add((normalize(label), f"https://{host}/{path}?customer={account[1]}"))
    return accounts


def careernet_account_total(soup: BeautifulSoup, entries: list[Tag], options: dict) -> int:
    """Require the selected employer, not just a customer ID in the requested URL."""
    company = normalize(options["employer"])
    filters = soup.select(".clear-filters .list-group-item-text")
    # CareerNet repeats the selected filter in its desktop and mobile layouts.
    if {normalize(tag.get_text(" ", strip=True)) for tag in filters} != {company}:
        raise ValueError("CareerNet did not apply the reviewed employer filter")
    for entry in entries:
        label = entry.select_one(options["company_selector"])
        if not label or normalize(label.get_text(" ", strip=True)) != company:
            raise ValueError("CareerNet advertisement does not match the reviewed employer")
    title = soup.select_one("h2.list-body-title")
    heading = title.get_text(" ", strip=True) if title else ""
    if options.get("empty_selector") and soup.select_one(options["empty_selector"]):
        if entries or re.match(r"^[1-9]\d*\s", heading) or soup.select_one(options["next_selector"]):
            raise ValueError("CareerNet reports both listings and an empty notice")
        return 0
    if heading in {"JOB", "ΘΕΣΗ ΕΡΓΑΣΙΑΣ"} and len(entries) == 1:
        return 1
    total = re.match(r"^(\d+)\s", heading)
    if not total or not entries:
        raise ValueError("CareerNet employer result count or advertisements missing")
    return int(total[1])


def indexed_employer_total(soup: BeautifulSoup, entries: list[Tag], options: dict) -> int:
    """Validate a complete single-page employer index before reading its job links."""
    expected = normalize(options["indexed_employer"])
    heading = soup.select_one("h1")
    if not heading or normalize(heading.get_text(" ", strip=True)) != f"jobs at {expected}":
        raise ValueError("Employer index heading does not match the reviewed publisher")
    count = soup.select_one("strong:-soup-contains-own('job')")
    match = re.fullmatch(r"(\d+) jobs?", count.get_text(" ", strip=True)) if count else None
    if not match or int(match[1]) != len(entries) or not entries:
        raise ValueError("Employer index does not expose all advertised job links")
    for row in entries:
        label = row.select_one(".co")
        if not label or normalize(label.get_text(" ", strip=True)) != expected:
            raise ValueError("Employer index contains an unexpected publisher")
    return int(match[1])


def sap_tile_next(
    response: httpx.Response, endpoint: str, offset: int, total: int | None
) -> tuple[str | None, int, int]:
    # The publisher exposes the result count and renders the same tile markup on each page.
    soup = BeautifulSoup(response.text, "lxml")
    if total is None:
        label = soup.select_one("#tile-search-results-label")
        count = re.search(r"\bof ([0-9]+) Jobs\b", label.get_text(" ", strip=True)) if label else None
        if not count:
            raise ValueError("SAP job tile pagination is missing its advertised result count")
        total = int(count[1])
    rows = soup.select("li.job-tile[data-row-index]")
    indices = [int(str(row["data-row-index"])) for row in rows]
    if indices != list(range(offset + 1, offset + 1 + len(rows))) or (not rows and offset < total):
        raise ValueError("SAP tile response did not contain the expected result rows")
    offset += len(rows)
    if offset >= total:
        return None, offset, total
    url = httpx.URL(str(response.url)).join(endpoint)
    return str(url.copy_merge_params({"q": "", "startrow": offset})), offset, total


def centrofin_postings(scope: Tag, base: str, employer: str) -> list[Posting]:
    # The first roles are wrapped in a nested div. Follow the published order
    # across wrappers, pairing each heading with its own duties and requirements.
    jobs: list[Posting] = []
    blocks = scope.select("p, ul")
    for index, block in enumerate(blocks):
        heading = block.get_text(" ", strip=True)
        if block.name != "p" or not re.match(r"^\d+\.", heading):
            continue
        parts = block.find_all("strong", recursive=False)
        if len(parts) != 2 or parts[0].get_text(strip=True) != f"{len(jobs) + 1}.":
            raise ValueError("Invalid shore vacancy numbering or title")
        title = parts[1].get_text(" ", strip=True)
        body = blocks[index + 1 : index + 4]
        if (
            [tag.name for tag in body] != ["ul", "p", "ul"]
            or not body[0].select_one("li")
            or not body[2].select_one("li")
            or not body[1].get_text(" ", strip=True).lower().startswith("the ideal candidate")
        ):
            raise ValueError("Incomplete shore vacancy description")
        jobs.append(
            Posting(
                title=title,
                company=employer,
                url=f"{base}#:~:text={quote(title, safe='').replace('-', '%2D')}",
                description="\n".join(tag.get_text(" ", strip=True) for tag in body),
                evidence={"text": heading, "listing_url": base},
            )
        )
    if not jobs or len(scope.select("ul")) != 2 * len(jobs):
        raise ValueError("Unexpected shore vacancy layout")
    return jobs


class WebCollector:
    async def validate(self, client: PublicHTTP, source: SourceSpec) -> Collected:
        if source.options.get("jobfind_profile"):
            return await collect_jobfind(client, source, validating=True)
        return await self.collect(client, source)

    async def collect(self, client: PublicHTTP, source: SourceSpec) -> Collected:
        if not source.career_url:
            raise CollectionError("configuration_missing", "Source requires a collection URL")
        if source.adapter == "isg_greece":
            return await collect_isg(client, source)
        if source.adapter == "directory" and source.source_id == "seed-intertanko":
            return await collect_intertanko(client, source)
        if source.adapter == "directory" and source.source_id == "wima-members":
            return await collect_wima(client, source)
        if source.adapter == "directory" and source.source_id == HSA_SOURCE:
            return await collect_hsa(client, source)
        if source.options.get("jobfind_profile"):
            return await collect_jobfind(client, source)
        if source.options.get("sap_job_sitemap"):
            return await collect_sap_sitemap(client, source, source.career_url)
        if source.options.get("public_index"):
            return await collect_index(client, source, source.career_url)
        listings = list(
            dict.fromkeys([source.career_url, *source.options.get("additional_listing_urls", [])])
        )
        if len(listings) == 1:
            return await self.collect_listing(client, source, listings[0])

        combined = Collected()
        errors: list[CollectionError] = []
        reasons: list[str] = []
        unique_postings: dict[str, Posting] = {}
        details: dict[str, Posting] = {}
        for listing in listings:
            label = urlsplit(listing).path
            combined.listing_pages[label] = 0
            try:
                result = await self.collect_listing(client, source, listing, details)
            except CollectionError as exc:
                errors.append(exc)
                reasons.append(f"{label}: {exc}")
                combined.retryable |= exc.outcome in TRANSIENT
                continue
            if result.partial_reason:
                reasons.append(f"{label}: {result.partial_reason}")
            combined.retryable |= result.retryable
            combined.reused_details += result.reused_details
            combined.advertiser_links.update(result.advertiser_links)
            combined.listing_pages[label] = result.pages
            for posting in result.postings:
                previous = unique_postings.get(posting.url)
                if previous is None or len(posting.description) > len(previous.description):
                    unique_postings[posting.url] = posting
            combined.items.extend(result.items)
            combined.pages += result.pages
            combined.rejected += result.rejected
            combined.skipped += result.skipped
            combined.unavailable_details += result.unavailable_details
            combined.response_status = result.response_status
        if len(errors) == len(listings):
            raise CollectionError(errors[0].outcome, "; ".join(reasons), errors[0].status)
        combined.postings = list(unique_postings.values())
        combined.partial_reason = "; ".join(reasons) or None
        return combined

    async def collect_listing(
        self,
        client: PublicHTTP,
        source: SourceSpec,
        listing: str,
        details: dict[str, Posting] | None = None,
    ) -> Collected:
        result = Collected()
        url: str | None = listing
        opts = source.options
        page_limit = min(100, max(1, int(opts.get("max_pages", 10))))
        lookback = opts.get("chronological_lookback_days")
        earliest = utcnow() - timedelta(days=lookback) if lookback else None
        detail_days = opts.get("detail_lookback_days")
        detail_cutoff = utcnow() - timedelta(days=detail_days) if detail_days else None
        listing_total: int | None = None
        tile_offset, tile_total = 0, None
        seen: set[str] = set()
        phenom_ids: set[str] = set()
        for count in range(page_limit):
            if not url:
                return result
            if url in seen:
                result.partial_reason = "Repeated pagination URL"
                return result
            seen.add(url)
            try:
                response = await client.get(url, source)
                result.response_status = response.status_code
                result.pages += 1
                if (
                    source.source_id == "seed-plastika-kritis"
                    and str(response.url) == "https://www.plastikakritis.com/careers"
                ):
                    result.postings = plastika_positions(
                        BeautifulSoup(response.text, "lxml"), str(response.url)
                    )
                    return result
                if opts.get("preserve_listing_scope"):
                    requested = httpx.URL(listing)
                    if response.url.path.rstrip("/") != requested.path.rstrip("/") and count == 0:
                        raise ValueError("Redirected away from the reviewed vacancy listing")
                    if any(
                        response.url.params.get_list(key) != requested.params.get_list(key)
                        for key in requested.params
                        if key != "from" or not opts.get("phenom_page_size")
                    ):
                        raise ValueError("Vacancy search lost a reviewed filter")
                if opts.get("sap_group_index") and response.url.path != urlsplit(listing).path:
                    raise ValueError("SAP redirected away from the reviewed subsidiary board")
                first_posting = len(result.postings)
                if size := opts.get("phenom_page_size"):
                    rows, total = phenom_search(
                        BeautifulSoup(response.text, "lxml"),
                        opts.get("phenom_search_key", "eagerLoadRefineSearch"),
                    )
                    offset = len(phenom_ids)
                    identifiers = {
                        str(row["jobId"]) for row in rows if isinstance(row, dict) and row.get("jobId")
                    }
                    if (
                        response.url.path.rstrip("/") != urlsplit(listing).path.rstrip("/")
                        or response.url.params.get("from", "0") != str(offset)
                        or (listing_total is not None and listing_total != total)
                        or len(identifiers) != len(rows)
                        or any(not re.fullmatch(r"[A-Za-z0-9_-]+", job_id) for job_id in identifiers)
                        or phenom_ids.intersection(identifiers)
                        or len(rows) != min(size, total - offset)
                    ):
                        raise ValueError("Phenom vacancies or pages disagree with the published total")
                    listing_total = total
                    phenom_ids.update(identifiers)
                    collect_phenom_jobs(
                        rows, source, str(response.url), opts["phenom_job_url_prefix"], result
                    )
                    url = (
                        str(httpx.URL(listing).copy_merge_params({"from": len(phenom_ids), "s": 1}))
                        if len(phenom_ids) < total
                        else None
                    )
                else:
                    url = self.parse(response, source, result, count)
                if opts.get("facetwp_pagination"):
                    raw = response.text.partition("window.FWP_JSON = ")[2].lstrip()
                    state, _ = json.JSONDecoder().raw_decode(raw)
                    pager = state.get("preload_data", {}).get("settings", {}).get("pager", {})
                    page, size, total, pages = (
                        pager.get(key) for key in ("page", "per_page", "total_rows", "total_pages")
                    )
                    if (
                        any(type(value) is not int for value in (page, size, total, pages))
                        or state.get("prefix") != "_"
                        or page != count + 1
                        or size < 1
                        or total < 0
                        or pages != ceil(total / size)
                        or (listing_total is not None and total != listing_total)
                        or len({job.url for job in result.postings}) != min(total, page * size)
                    ):
                        raise ValueError("FacetWP vacancies or pages disagree with the published total")
                    listing_total = total
                    url = (
                        str(httpx.URL(listing).copy_merge_params({"_paged": page + 1}))
                        if page < pages
                        else None
                    )
                if endpoint := opts.get("sap_tile_endpoint"):
                    url, tile_offset, tile_total = sap_tile_next(
                        response, endpoint, tile_offset, tile_total
                    )
                if opts.get("phenom_page_size"):
                    # Keep the publisher's paginated search together before visiting details,
                    # which can change its search session or take longer than the listing crawl.
                    if url:
                        continue
                    first_posting = 0
                page_postings = result.postings[first_posting:]
                if selector := opts.get("listing_total_selector"):
                    soup = BeautifulSoup(response.text, "lxml")
                    label = soup.select_one(selector)
                    total_match = re.fullmatch(
                        opts["listing_total_pattern"], label.get_text(" ", strip=True) if label else ""
                    )
                    if not total_match:
                        raise ValueError("Missing or unreadable vacancy result count")
                    current_total = int(total_match[1].replace(",", ""))
                    if (
                        (listing_total is not None and current_total != listing_total)
                        or len({job.url for job in result.postings}) > current_total
                        or (not url and len({job.url for job in result.postings}) != current_total)
                    ):
                        raise ValueError("Vacancy results disagree with the published total")
                    listing_total = current_total
                if (
                    earliest
                    and page_postings
                    and all(job.published_at and job.published_at < earliest for job in page_postings)
                ):
                    result.skipped += len(page_postings)
                    del result.postings[first_posting:]
                    return result
                if opts.get("detail_structured") or any(
                    opts.get(f"detail_{field}_selector")
                    for field in ("publication", "closing", "location", "description", "application")
                ):
                    to_enrich = [
                        job
                        for job in page_postings
                        if (
                            not opts.get("detail_greek_location_only")
                            or (
                                normalize(job.country) in GREEK_COUNTRIES
                                if job.country
                                else greek_location(job.location or "")
                            )
                        )
                        and (
                            not detail_cutoff
                            or (job.published_at and job.published_at >= detail_cutoff)
                            or (
                                opts.get("detail_always_title_pattern")
                                and re.search(opts["detail_always_title_pattern"], job.title, re.I)
                            )
                        )
                    ]
                    if source.source_id == "marine-careernet-jobs":
                        # The same ad returns to a shortened card outside the detail window.
                        # A genuine edit on an individual job page must still take precedence.
                        fetching = {id(job) for job in to_enrich}
                        for job in page_postings:
                            job.evidence["listing_only"] = id(job) not in fetching
                    # Only identical previews within this publisher's current search can
                    # share a successful detail. Preserve the current category as evidence.
                    keys: dict[int, str] = {}
                    if details is not None:
                        keys = {
                            id(job): job.model_dump_json(exclude={"evidence": {"listing_url"}})
                            for job in to_enrich
                        }
                        for index, preview in enumerate(page_postings):
                            if cached := details.get(keys.get(id(preview), "")):
                                copy = cached.model_copy(deep=True)
                                if "listing_url" in preview.evidence:
                                    copy.evidence["listing_url"] = preview.evidence["listing_url"]
                                page_postings[index] = copy
                                result.postings[first_posting + index] = copy
                                result.reused_details += 1
                        to_enrich = [job for job in to_enrich if keys[id(job)] not in details]
                    outcomes = await asyncio.gather(
                        *(self.enrich_listing(client, source, job) for job in to_enrich)
                    )
                    if details is not None:
                        for job, outcome in zip(to_enrich, outcomes, strict=True):
                            if outcome is None:
                                details[keys[id(job)]] = job
                    unavailable = {
                        job.url
                        for job, outcome in zip(to_enrich, outcomes, strict=True)
                        if outcome == "detail_not_found"
                    }
                    closed = {
                        job.url
                        for job, outcome in zip(to_enrich, outcomes, strict=True)
                        if outcome == "detail_closed"
                    }
                    if unavailable or closed:
                        result.postings[first_posting:] = [
                            job for job in page_postings if job.url not in (unavailable | closed)
                        ]
                        result.unavailable_details += len(unavailable)
                        result.skipped += len(unavailable | closed)
                    failed = sum(
                        outcome not in {None, "detail_not_found", "detail_closed"}
                        for outcome in outcomes
                    )
                    if failed and (
                        opts.get("detail_title_selector") or source.source_id == "seed-esa-bic-greece"
                    ):
                        # A preview alone cannot establish the worksite for these jobs.
                        incomplete = {
                            job.url for job, outcome in zip(to_enrich, outcomes, strict=True) if outcome
                        }
                        result.postings[first_posting:] = [
                            job for job in result.postings[first_posting:] if job.url not in incomplete
                        ]
                    if failed or (unavailable and len(unavailable) == len(page_postings)):
                        result.retryable |= any(outcome in TRANSIENT for outcome in outcomes)
                        reason = (
                            f"{failed} vacancy detail pages could not be read on page {count + 1}"
                            if failed
                            else f"All vacancy details returned HTTP 404 or 410 on page {count + 1}"
                        )
                        result.partial_reason = "; ".join(filter(None, (result.partial_reason, reason)))
                    if source.source_id == "seed-stasy":
                        cutoff = utcnow() - timedelta(days=30)
                        recent = [
                            job
                            for job in result.postings[first_posting:]
                            if job.published_at and job.published_at >= cutoff
                        ]
                        result.skipped += len(result.postings[first_posting:]) - len(recent)
                        result.postings[first_posting:] = recent
            except (
                CollectionError,
                SelectorSyntaxError,
                ValueError,
                TypeError,
                etree.XMLSyntaxError,
            ) as exc:
                if result.pages <= 1 and not (result.postings or result.items):
                    if isinstance(exc, CollectionError):
                        raise
                    raise CollectionError("parser_failure", str(exc), result.response_status) from exc
                if isinstance(exc, CollectionError):
                    result.retryable |= exc.outcome in TRANSIENT
                result.partial_reason = "; ".join(filter(None, (result.partial_reason, str(exc))))
                return result
        if url:
            result.partial_reason = "; ".join(
                filter(None, (result.partial_reason, "Configured page cap reached"))
            )
        return result

    def parse(
        self, response: httpx.Response, source: SourceSpec, result: Collected, count: int
    ) -> str | None:
        base = str(response.url)
        opts = source.options
        adapter = source.adapter
        # Older approved accounts predate the explicit empty-state selector.
        # Apply only that selector, on the exact approved first page. Keep all
        # existing employer, count and pagination checks and local overrides.
        if (
            opts.get("careernet_account")
            and "empty_selector" not in opts
            and not count
            and base == source.career_url
            and re.fullmatch(
                r"https://(?:www[.]careernet[.]gr/aggelies|marine[.]careernet[.]gr/jobs)[?]customer=[1-9][0-9]{0,9}",
                base,
            )
        ):
            template = careernet_accounts()[response.url.host]
            if all(
                opts.get(key) == template[key]
                for key in ("entry_selector", "company_selector", "next_selector")
            ):
                opts = {**opts, "empty_selector": template["empty_selector"]}
        if adapter == "personio":
            postings, rejected = personio_postings(response.content, source)
            result.postings.extend(postings)
            result.rejected += rejected
            return None
        if adapter in {"rss", "news_rss", "teamtailor"}:
            feed = feedparser.parse(response.content, resolve_relative_uris=False)
            if adapter == "rss" and opts.get("rss_title"):
                result.postings.extend(recruiter_rss(feed, source, base))
                return None
            if not feed.version or (feed.bozo and not feed.entries):
                raise ValueError("Unrecognised feed or invalid XML")
            if source.source_id == "seed-athens-exchange":
                check_issuer_feed(response, source, feed)
            locations = teamtailor_locations(response.content, base) if adapter == "teamtailor" else {}
            for row in feed.entries:
                try:
                    if adapter == "news_rss":
                        if not website_host(row.link) or not row.title.strip():
                            raise ValueError("Invalid feed link")
                        result.items.append(
                            {
                                "title": row.title,
                                "description": clean(row.get("summary")),
                                "url": row.link,
                                "published_at": row.get("published"),
                                "company": opts.get("employer"),
                            }
                        )
                    else:
                        published = row.get("published_parsed")
                        url = urljoin(base, row.link)
                        location, country = locations.get(
                            url, (row.get("location") or row.get("tt_location"), None)
                        )
                        result.postings.append(
                            Posting(
                                title=row.title,
                                company=row.get("company") or opts["employer"],
                                url=url,
                                description=clean(row.get("summary")),
                                requisition=row.get("id"),
                                location=location,
                                country=country,
                                arrangement=row.get("remote"),
                                published_at=datetime(*published[:6])
                                if published
                                else date_value(row.get("published")),
                                evidence=dict(row),
                            )
                        )
                except (AttributeError, KeyError, ValueError, ValidationError):
                    result.rejected += 1
            if adapter == "teamtailor" and len(feed.entries) >= int(opts.get("page_size", 100)):
                size = int(opts.get("page_size", 100))
                return str(
                    httpx.URL(base).copy_merge_params({"offset": (count + 1) * size, "per_page": size})
                )
            next_links = [
                entry.href for entry in feed.feed.get("links", []) if entry.get("rel") == "next"
            ]
            return urljoin(base, next_links[0]) if next_links else None
        # Some publishers close a small HTML preamble before the actual careers page.
        # lxml stops at that boundary, while html.parser reads the subsequent document.
        parser = "html.parser" if opts.get("multiple_html_documents") else "lxml"
        soup = BeautifulSoup(response.text, parser)
        if expected_base := opts.get("reviewed_link_base"):
            base_tag = soup.select_one("base[href]")
            if (
                not base_tag
                or base_tag["href"] != expected_base
                or urlsplit(expected_base).netloc != response.url.netloc.decode()
                or urlsplit(expected_base).scheme != response.url.scheme
            ):
                raise ValueError("Recruiter listing link base changed")
            base = expected_base
        if source.source_id in {"seed-careernet-gr", "marine-careernet-jobs"}:
            result.advertiser_links.update(careernet_advertisers(soup, base))
        if prefix := opts.get("phenom_job_url_prefix"):
            rows, total = phenom_search(soup, opts.get("phenom_search_key", "eagerLoadRefineSearch"))
            if total != len(rows):
                result.partial_reason = f"The public page contains {len(rows)} of {total} Phenom results"
            collect_phenom_jobs(rows, source, base, prefix, result)
            return None
        if opts.get("teamtailor_pagination") and soup.select_one("turbo-stream"):
            streams = soup.select(
                'turbo-stream[action="append"][target="jobs_list_container"] > template, '
                'turbo-stream[action="update"][target="show_more_button"] > template'
            )
            soup = BeautifulSoup("".join(template.decode_contents() for template in streams), "lxml")
        if adapter == "directory":
            if not opts.get("entry_selector"):
                raise ValueError("Directory requires a reviewed entry selector")
            for entry in soup.select(opts["entry_selector"]):
                name_tag = (
                    entry.select_one(opts["name_selector"]) if opts.get("name_selector") else entry
                )
                link = entry.select_one(opts.get("link_selector", "a[href]"))
                name = name_tag.get_text(" ", strip=True) if name_tag else ""
                location = (
                    entry.select_one(opts["address_selector"]) if opts.get("address_selector") else None
                )
                if name:
                    result.items.append(
                        {
                            "name": name,
                            "listed_url": urljoin(base, str(link.get("href"))) if link else None,
                            "url": base,
                            "country": source.country,
                            "sector": source.sector,
                            "evidence": location.get_text(" ", strip=True)
                            if location
                            else entry.get_text(" ", strip=True)[:2000],
                        }
                    )
            if not result.items and not (
                opts.get("empty_selector") and soup.select_one(opts["empty_selector"])
            ):
                raise ValueError("Directory entry selector matched no companies")
        else:
            scope: Tag = soup
            if scope_selector := opts.get("listing_scope"):
                sections = soup.select(scope_selector)
                if len(sections) != 1:
                    raise ValueError("Expected one reviewed vacancy section")
                scope = sections[0]
                if source.source_id in {"eurobulk-gr", "poseidon-marine-gr"}:
                    if soup.select_one(
                        'script[type="application/ld+json"]:-soup-contains("JobPosting")'
                    ):
                        raise ValueError("New structured shore vacancy requires review")
                    confirm_shore_notice(scope, source.source_id)
                    return None
                if source.source_id == "seed-stasy":
                    result.postings.extend(stasy_notices(scope, base))
                    return None
                if expected := opts.get("verified_empty_text"):
                    # These boards have only published an explicit no-openings statement so far.
                    # A new ad or a layout change must be reviewed before reporting zero again.
                    if (
                        " ".join(scope.stripped_strings) != expected
                        or scope.select_one("a[href], article, iframe, form, object")
                        or soup.select_one(
                            'script[type="application/ld+json"]:-soup-contains("JobPosting")'
                        )
                    ):
                        raise ValueError("Vacancy notice changed. Review the new board contents")
                    return None
                if source.source_id == "seed-centrofin":
                    result.postings.extend(centrofin_postings(scope, base, opts["employer"]))
                    return None
            entries = scope.select(opts["entry_selector"]) if opts.get("entry_selector") else []
            if source.source_id == "seed-lavinia":
                # The group also lists jobs from subsidiaries with their own boards.
                # Missing attribution would create a second employer for the same role.
                links = soup.select('a[href*="job-position/"]')
                if (
                    not entries
                    or links != [entry.select_one(opts["link_selector"]) for entry in entries]
                    or len({a["href"] for a in links}) != len(entries)
                    or any(not re.fullmatch(r"job-position/[0-9]+", str(a["href"])) for a in links)
                    or soup.select_one(".pagination a[href], a[rel~=next][href]")
                    or any(
                        len(nodes := entry.select(opts[key])) != 1 or not nodes[0].get_text(strip=True)
                        for entry in entries
                        for key in ("company_selector", "location_selector", "title_selector")
                    )
                ):
                    raise ValueError("Incomplete Lavinia shore vacancy listing")
            if account := opts.get("smartcv_account"):
                # A changed card layout or a second tenant must not yield a partial board.
                title = soup.title.get_text(" ", strip=True) if soup.title else ""
                cards = [entry.select_one(opts["link_selector"]) for entry in entries]
                links = scope.select('a[href*="/job/"]')
                if (
                    response.url.host != "apply.smartcv.co"
                    or response.url.path.rstrip("/") != f"/{account}"
                    or normalize(title.rsplit(" - ", 1)[-1])
                    != normalize(opts.get("smartcv_name", opts["employer"]))
                    or not links
                    or links != cards
                    or len({a["href"] for a in links}) != len(links)
                    or any(
                        not re.fullmatch(rf"/{re.escape(account)}/job/[\w-]+/?", str(a["href"]))
                        for a in links
                    )
                    or soup.select_one(".pagination a[href], a[rel~=next][href]")
                ):
                    raise ValueError("Unexpected SmartCV account or incomplete vacancy index")
            explicit_empty = opts.get("empty_selector") and scope.select_one(opts["empty_selector"])
            expected_total = None
            if scope_selector:
                # The rest of the page may include a different department or a general CV form.
                if entries and explicit_empty:
                    raise ValueError("Vacancy section contains both ads and an empty notice")
                postings, rejected = [], 0
            elif opts.get("sap_group_index"):
                tenant = response.url.path.split("/")[1]
                for entry in entries:
                    job = entry.select_one(opts["link_selector"])
                    if not job or not str(job.get("href", "")).startswith(f"/{tenant}/job/"):
                        raise ValueError("Job link belongs to a different subsidiary")
                postings, rejected = [], 0
            elif opts.get("careernet_account") or opts.get("indexed_employer"):
                expected_total = (
                    careernet_account_total(soup, entries, opts)
                    if opts.get("careernet_account")
                    else indexed_employer_total(soup, entries, opts)
                )
                # Only the checked cards belong to this employer, even if the page includes other ads.
                postings, rejected = [], 0
            else:
                postings, rejected = structured(soup, base, opts.get("employer"))
            result.postings.extend(postings)
            result.rejected += rejected
            if not postings:
                seen_links = {posting.url for posting in result.postings}
                for entry in entries:
                    try:
                        if (selector := opts.get("entry_skip_selector")) and entry.select_one(selector):
                            result.skipped += 1
                            continue
                        link = (
                            entry.select_one(opts["link_selector"])
                            if opts.get("link_selector")
                            else entry
                        )
                        if link is None:
                            raise ValueError("Missing job link")
                        inline = opts.get("inline_descriptions")
                        link_attribute = opts.get("link_attribute", "href")
                        if inline and not opts.get("link_selector"):
                            target = str(link.get(link_attribute) or "")
                        else:
                            target = str(link[link_attribute])
                        url = urljoin(base, target)
                        group = (
                            entry.find_parent(class_=opts["location_group_class"])
                            if opts.get("location_group_class")
                            else entry
                        )
                        location = (
                            group.select_one(opts["location_selector"])
                            if opts.get("location_selector") and isinstance(group, Tag)
                            else None
                        )
                        if opts.get("title_from_entry_text"):
                            title = " ".join(
                                value.strip()
                                for value in entry.find_all(string=True, recursive=False)
                                if value.strip()
                            ).rstrip(" ·")
                        else:
                            title_node = (
                                entry.select_one(opts["title_selector"])
                                if opts.get("title_selector")
                                else link
                            )
                            title = (
                                title_node.get_text(" ", strip=True)
                                if title_node is not None
                                else opts.get("title_by_path", {}).get(urlsplit(url).path)
                            )
                            if title_node is not None and (attr := opts.get("title_attribute")):
                                title = str(title_node[attr]).strip()
                        if not title:
                            raise ValueError("Missing job title")
                        if prefix := opts.get("title_prefix"):
                            if not title.startswith(prefix):
                                raise ValueError("Missing vacancy title prefix")
                            title = title.removeprefix(prefix).strip()
                        if general_application(title):
                            result.skipped += 1
                            continue
                        application_url = None
                        requisition = None
                        if inline:
                            requisition = target if target not in {"", "#"} else None
                            anchor = urlsplit(url).fragment if target.startswith("#") else ""
                            if (
                                target not in {"", "#"}
                                and urlsplit(url).scheme in {"http", "https"}
                                and not anchor
                            ):
                                application_url = url
                            if code := panel_position_code(title, target):
                                requisition, anchor = code, ""
                            # Scroll to the corresponding card even when its description is inline.
                            url = f"{base}#{anchor}:~:text={quote(title, safe='').replace('-', '%2D')}"
                        elif (selector := opts.get("application_selector")) and (
                            application := entry.select_one(selector)
                        ) is not None:
                            application_url = urljoin(base, str(application["href"]))
                        if url in seen_links:
                            result.skipped += 1
                            continue
                        employer = (
                            entry.select_one(opts["company_selector"])
                            if opts.get("company_selector")
                            else None
                        )
                        if opts.get("sap_group_index") and not (
                            employer and employer.get_text(strip=True)
                        ):
                            raise ValueError("Missing hiring company on subsidiary board")
                        company = employer.get_text(" ", strip=True) if employer else opts["employer"]
                        if not company and (logo := opts.get("company_logo_selector")):
                            image = entry.select_one(logo)
                            if image is not None:
                                company = str(image.get("alt", "")).strip()
                        description = (
                            entry.select_one(opts["description_selector"])
                            if opts.get("description_selector")
                            else None
                        )
                        location_text = location.get_text(" ", strip=True) if location else None
                        if pattern := opts.get("title_location_pattern"):
                            if match := re.search(pattern, title, re.I):
                                location_text = match[1]
                        if location_text and (prefix := opts.get("location_prefix")):
                            location_text = location_text.removeprefix(prefix).strip() or None
                        if location_text and (separator := opts.get("location_separator")):
                            location_text = location_text.split(separator, 1)[0].strip() or None
                        if location_text and (pattern := opts.get("location_pattern")):
                            match = re.search(pattern, location_text)
                            location_text = match[1] if match else None
                        country = None
                        if location_text:
                            country = opts.get("country_by_location", {}).get(location_text)
                        if location_text and (pattern := opts.get("location_country_pattern")):
                            if match := re.search(pattern, location_text):
                                country = match[1]
                        result.postings.append(
                            Posting(
                                company=opts.get("company_aliases", {}).get(company, company),
                                title=title,
                                url=url,
                                application_url=application_url,
                                requisition=requisition,
                                location=location_text,
                                country=country,
                                description=description.get_text(" ", strip=True) if description else "",
                                published_at=listing_date(entry, opts, response.headers.get("date")),
                                closing_at=listing_date(entry, opts, field="closing"),
                                evidence={"text": title, "listing_url": base},
                            )
                        )
                        seen_links.add(url)
                    except (KeyError, ValueError):
                        result.rejected += 1
            if not postings and not entries and not explicit_empty:
                if (
                    source.source_id == "isea-careers"
                    and base == source.career_url
                    and soup.find(
                        ["h1", "h2", "h3"], string=re.compile(r"^\s*Career opportunities\s*$", re.I)
                    )
                    and "We are constantly looking for talented and creative professionals"
                    in soup.get_text(" ", strip=True)
                    and not soup.select_one('a[href*="/isea-jobs/"]')
                ):
                    raise CollectionError(
                        "awaiting_advertisements",
                        "iSea shows a general invitation only. No job call or explicit vacancy count was published.",
                        response.status_code,
                    )
                raise ValueError("No structured postings or explicit empty-state evidence")
            if expected_total is not None and not soup.select_one(
                opts.get("next_selector", "a[rel~=next][href]")
            ):
                if len({job.url for job in result.postings}) + result.skipped != expected_total:
                    raise ValueError("Employer advertisement count does not match the board")
        if selector := opts.get("numbered_page_selector"):
            next_link = next(
                (link for link in soup.select(selector) if link.get_text(strip=True) == str(count + 2)),
                None,
            )
        else:
            next_link = soup.select_one(opts.get("next_selector", "a[rel~=next][href]"))
        if opts.get("sap_table_pagination"):
            label = soup.select_one(".paginationLabel")
            bounds = re.fullmatch(
                r"Results\s+(\d+)\s*[–-]\s*(\d+)\s+of\s+(\d+)",
                label.get_text(" ", strip=True) if label else "",
            )
            if not bounds:
                raise ValueError("Missing SAP vacancy result range")
            first, last, total = map(int, bounds.groups())
            if (
                not 1 <= first <= last <= total
                or last - first + 1 != len(soup.select(opts["entry_selector"]))
                or last != len({job.url for job in result.postings})
                or (last < total) != bool(next_link)
            ):
                raise ValueError("SAP vacancy rows or pagination disagree with the published range")
        return (
            urljoin(base, str(next_link["href"])) if next_link and next_link.has_attr("href") else None
        )

    async def enrich_listing(
        self, client: PublicHTTP, source: SourceSpec, posting: Posting
    ) -> str | None:
        try:
            response = await client.get(posting.url, source)
        except CollectionError as exc:
            if exc.outcome == "invalid_url" and exc.status in {404, 410}:
                return "detail_not_found"
            return exc.outcome
        opts = source.options
        soup = BeautifulSoup(response.text, "lxml")
        if source.source_id == "seed-esa-bic-greece":
            if response.url.path.rstrip("/") != urlsplit(posting.url).path.rstrip("/"):
                return "parser_failure"
            try:
                read_odes_role(soup, posting)
            except ValueError:
                return "parser_failure"
            return None
        if selector := opts.get("detail_title_selector"):
            headings = soup.select(selector)
            descriptions = soup.select(opts["detail_description_selector"])
            if (
                response.url.path.rstrip("/") != unquote(urlsplit(posting.url).path).rstrip("/")
                or len(headings) != 1
                or normalize(headings[0].get_text(" ", strip=True)) != normalize(posting.title)
                or len(descriptions) != 1
                or not descriptions[0].get_text(strip=True)
            ):
                return "parser_failure"
        if opts.get("detail_structured"):
            entries, _ = structured(soup, str(response.url), posting.company)
            listed_title = normalize(posting.title)
            job = next(
                (item for item in entries if normalize(item.title) == listed_title),
                None,
            )
            if job is None and opts.get("phenom_job_url_prefix") and posting.requisition:
                # The publisher can revise a title between indexing and rendering the detail.
                # A matching explicit requisition on the reviewed board still identifies the role.
                candidates = [item for item in entries if item.requisition == posting.requisition]
                if len(candidates) == 1:
                    job = candidates[0]
            if job is None and listed_title and posting.title.rstrip().endswith(("…", "...")):
                page_url = response.url.copy_with(query=None, fragment=None)
                candidates = [
                    item
                    for item in entries
                    if normalize(item.title).startswith(listed_title)
                    and httpx.URL(item.url).copy_with(query=None, fragment=None) == page_url
                ]
                if len(candidates) == 1:
                    job = candidates[0]
            if job is None and (fallback := opts.get("detail_fallback_title_selector")):
                heading = soup.select_one(fallback)
                description = soup.select_one(opts["detail_fallback_description_selector"])
                if (
                    heading
                    and normalize(heading.get_text(" ", strip=True)) == listed_title
                    and description
                    and (body := description.get_text(" ", strip=True))
                ):
                    job = posting.model_copy(update={"description": body})
            if not job:
                if (
                    source.source_id == "ergazomenos-gr"
                    and not entries
                    and response.url.path.rstrip("/") == urlsplit(posting.url).path.rstrip("/")
                    and (notice := soup.select_one("h1.job-unavailable-title"))
                    and normalize(notice.get_text(" ", strip=True))
                    == normalize("Η συγκεκριμένη αγγελία δεν είναι πλέον διαθέσιμη")
                ):
                    return "detail_closed"
                closed_selector = opts.get("detail_closed_selector")
                if closed_selector and not entries and soup.select_one(closed_selector):
                    if response.url.path.rstrip("/") == urlsplit(posting.url).path.rstrip("/"):
                        return "detail_closed"
                return "parser_failure"
            posting.title = job.title
            posting.company = job.company
            posting.description = job.description or posting.description
            posting.location = job.location or posting.location
            posting.country = job.country or posting.country
            posting.arrangement = job.arrangement or posting.arrangement
            posting.employment_type = job.employment_type or posting.employment_type
            if posting.published_at is None or not opts.get("prefer_listing_publication"):
                posting.published_at = job.published_at or posting.published_at
            posting.closing_at = job.closing_at or posting.closing_at
            posting.salary = job.salary
            posting.mandatory = job.mandatory
            posting.evidence = {**posting.evidence, **job.evidence}
            if job.application_url:
                posting.application_url = job.application_url
        if locator := opts.get("detail_location_selector"):
            location = soup.select_one(locator)
            if location:
                posting.location = location.get_text(" ", strip=True)
        if selector := opts.get("detail_description_selector"):
            description = soup.select_one(selector)
            if description:
                posting.description = description.get_text(" ", strip=True)
        if selector := opts.get("detail_application_selector"):
            link = soup.select_one(selector)
            if link and link.get("href"):
                application_url = urljoin(str(response.url), str(link["href"]))
                try:
                    client.destination(application_url, source)
                except CollectionError as exc:
                    return exc.outcome
                posting.application_url = application_url
        detail_dates = {
            key.removeprefix("detail_"): value
            for key, value in opts.items()
            if key.startswith(("detail_publication_", "detail_closing_"))
        }
        posting.published_at = listing_date(soup, detail_dates) or posting.published_at
        if source.source_id == "seed-stasy":
            if not posting.published_at:
                return "parser_failure"
            role = re.split(r"ΓΙΑ ΤΗ ΘΕΣΗ (?:ΕΡΓΑΣΙΑΣ )?|ΘΕΣΗΣ ", posting.title, maxsplit=1, flags=re.I)
            if len(role) == 2:
                posting.title = role[1].removesuffix(" ΓΙΑ ΠΡΟΣΚΑΙΡΕΣ ΑΝΑΓΚΕΣ")
        posting.closing_at = listing_date(soup, detail_dates, field="closing") or posting.closing_at
        return None

    async def detail(self, client: PublicHTTP, source: SourceSpec, url: str) -> Posting | None:
        response = await client.get(url, source)
        items, _ = structured(response.text, str(response.url), source.options.get("employer"))
        if len(items) == 1:
            return items[0]
        return None
