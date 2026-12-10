import asyncio
import re
from datetime import UTC, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urljoin, urlsplit
from zoneinfo import ZoneInfo

import feedparser
import httpx
from bs4 import BeautifulSoup, Tag
from lxml import etree
from pydantic import ValidationError
from soupsieve import SelectorSyntaxError

from app.config import SourceSpec
from app.db import utcnow
from app.registry import normalize
from collectors.ats import personio_postings
from collectors.base_collector import Collected, Posting, date_value
from collectors.http import CollectionError, PublicHTTP
from collectors.parsing import clean, general_application, structured


def listing_date(
    entry: Tag, options: dict, response_date: str | None = None, *, field: str = "publication"
) -> datetime | None:
    selector = options.get(f"{field}_selector")
    if not selector or (label := entry.select_one(selector)) is None:
        return None
    value = str(label.get("datetime") or label.get("content") or label.get_text(" ", strip=True))
    value = value.replace("\u200b", "").strip()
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
        today = datetime.now(ZoneInfo("Europe/Athens")).date()
        try:
            day, month = map(int, value.split("/"))
            return datetime(today.year - ((month, day) > (today.month, today.day)), month, day)
        except ValueError:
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


class WebCollector:
    async def validate(self, client: PublicHTTP, source: SourceSpec) -> Collected:
        return await self.collect(client, source)

    async def collect(self, client: PublicHTTP, source: SourceSpec) -> Collected:
        if not source.career_url:
            raise CollectionError("configuration_missing", "Source requires a collection URL")
        listings = list(
            dict.fromkeys([source.career_url, *source.options.get("additional_listing_urls", [])])
        )
        if len(listings) == 1:
            return await self.collect_listing(client, source, listings[0])

        combined = Collected()
        errors: list[CollectionError] = []
        reasons: list[str] = []
        unique_postings: dict[str, Posting] = {}
        for listing in listings:
            label = urlsplit(listing).path
            combined.listing_pages[label] = 0
            try:
                result = await self.collect_listing(client, source, listing)
            except CollectionError as exc:
                errors.append(exc)
                reasons.append(f"{label}: {exc}")
                continue
            if result.partial_reason:
                reasons.append(f"{label}: {result.partial_reason}")
            combined.listing_pages[label] = result.pages
            for posting in result.postings:
                previous = unique_postings.get(posting.url)
                if previous is None or len(posting.description) > len(previous.description):
                    unique_postings[posting.url] = posting
            combined.items.extend(result.items)
            combined.pages += result.pages
            combined.rejected += result.rejected
            combined.skipped += result.skipped
            combined.response_status = result.response_status
        if len(errors) == len(listings):
            raise CollectionError(errors[0].outcome, "; ".join(reasons), errors[0].status)
        combined.postings = list(unique_postings.values())
        combined.partial_reason = "; ".join(reasons) or None
        return combined

    async def collect_listing(self, client: PublicHTTP, source: SourceSpec, listing: str) -> Collected:
        result = Collected()
        url: str | None = listing
        opts = source.options
        page_limit = min(100, max(1, int(opts.get("max_pages", 10))))
        lookback = opts.get("chronological_lookback_days")
        earliest = utcnow() - timedelta(days=lookback) if lookback else None
        detail_days = opts.get("detail_lookback_days")
        detail_cutoff = utcnow() - timedelta(days=detail_days) if detail_days else None
        tile_offset, tile_total = 0, None
        seen: set[str] = set()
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
                first_posting = len(result.postings)
                url = self.parse(response, source, result, count)
                if endpoint := opts.get("sap_tile_endpoint"):
                    url, tile_offset, tile_total = sap_tile_next(
                        response, endpoint, tile_offset, tile_total
                    )
                page_postings = result.postings[first_posting:]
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
                    failures = await asyncio.gather(
                        *(
                            self.enrich_listing(client, source, job)
                            for job in page_postings
                            if not detail_cutoff
                            or (job.published_at and job.published_at >= detail_cutoff)
                        )
                    )
                    failed = sum(failures)
                    if failed:
                        reason = f"{failed} vacancy detail pages could not be read on page {count + 1}"
                        result.partial_reason = "; ".join(filter(None, (result.partial_reason, reason)))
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
        if adapter == "personio":
            postings, rejected = personio_postings(response.content, source)
            result.postings.extend(postings)
            result.rejected += rejected
            return None
        if adapter in {"rss", "news_rss", "teamtailor"}:
            feed = feedparser.parse(response.content, resolve_relative_uris=False)
            if not feed.version or (feed.bozo and not feed.entries):
                raise ValueError("Unrecognised feed or invalid XML")
            for row in feed.entries:
                try:
                    if adapter == "news_rss":
                        if urlsplit(row.link).scheme not in {"http", "https"}:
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
                        result.postings.append(
                            Posting(
                                title=row.title,
                                company=row.get("company") or opts["employer"],
                                url=urljoin(base, row.link),
                                description=clean(row.get("summary")),
                                requisition=row.get("id"),
                                location=row.get("location") or row.get("tt_location"),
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
        soup = BeautifulSoup(response.text, "lxml")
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
                if name:
                    result.items.append(
                        {
                            "name": name,
                            "listed_url": urljoin(base, str(link.get("href"))) if link else None,
                            "url": base,
                            "country": source.country,
                            "sector": source.sector,
                            "evidence": entry.get_text(" ", strip=True)[:2000],
                        }
                    )
            if not result.items and not (
                opts.get("empty_selector") and soup.select_one(opts["empty_selector"])
            ):
                raise ValueError("Directory entry selector matched no companies")
        else:
            postings, rejected = structured(response.text, base, opts.get("employer"))
            result.postings.extend(postings)
            result.rejected += rejected
            entries = soup.select(opts["entry_selector"]) if opts.get("entry_selector") else []
            if not postings:
                seen_links = {posting.url for posting in result.postings}
                for entry in entries:
                    try:
                        link = (
                            entry.select_one(opts["link_selector"])
                            if opts.get("link_selector")
                            else entry
                        )
                        if link is None:
                            raise ValueError("Missing job link")
                        target = str(link[opts.get("link_attribute", "href")])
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
                        title_node = (
                            entry.select_one(opts["title_selector"])
                            if opts.get("title_selector")
                            else link
                        )
                        if title_node is None:
                            raise ValueError("Missing job title")
                        title = title_node.get_text(" ", strip=True)
                        if general_application(title):
                            result.skipped += 1
                            continue
                        application_url = None
                        requisition = None
                        if opts.get("inline_descriptions"):
                            requisition = target
                            anchor = urlsplit(url).fragment if target.startswith("#") else ""
                            if urlsplit(url).scheme in {"http", "https"} and not anchor:
                                application_url = url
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
                        description = (
                            entry.select_one(opts["description_selector"])
                            if opts.get("description_selector")
                            else None
                        )
                        location_text = location.get_text(" ", strip=True) if location else None
                        if location_text and (prefix := opts.get("location_prefix")):
                            location_text = location_text.removeprefix(prefix).strip() or None
                        if location_text and (separator := opts.get("location_separator")):
                            location_text = location_text.split(separator, 1)[0].strip() or None
                        if location_text and (pattern := opts.get("location_pattern")):
                            match = re.search(pattern, location_text)
                            location_text = match[1] if match else None
                        country = None
                        if location_text and (pattern := opts.get("location_country_pattern")):
                            if match := re.search(pattern, location_text):
                                country = match[1]
                        result.postings.append(
                            Posting(
                                company=employer.get_text(" ", strip=True)
                                if employer
                                else opts["employer"],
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
            if (
                not postings
                and not entries
                and not (opts.get("empty_selector") and soup.select_one(opts["empty_selector"]))
            ):
                raise ValueError("No structured postings or explicit empty-state evidence")
        if selector := opts.get("numbered_page_selector"):
            next_link = next(
                (link for link in soup.select(selector) if link.get_text(strip=True) == str(count + 2)),
                None,
            )
        else:
            next_link = soup.select_one(opts.get("next_selector", "a[rel~=next][href]"))
        return (
            urljoin(base, str(next_link["href"])) if next_link and next_link.has_attr("href") else None
        )

    async def enrich_listing(self, client: PublicHTTP, source: SourceSpec, posting: Posting) -> int:
        try:
            response = await client.get(posting.url, source)
        except CollectionError:
            return 1
        opts = source.options
        soup = BeautifulSoup(response.text, "lxml")
        if opts.get("detail_structured"):
            entries, _ = structured(response.text, str(response.url), posting.company)
            job = next(
                (item for item in entries if normalize(item.title) == normalize(posting.title)),
                None,
            )
            if not job:
                return 1
            posting.company = job.company
            posting.description = job.description or posting.description
            posting.location = job.location or posting.location
            posting.country = job.country or posting.country
            posting.arrangement = job.arrangement or posting.arrangement
            posting.employment_type = job.employment_type or posting.employment_type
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
                except CollectionError:
                    return 1
                posting.application_url = application_url
        detail_dates = {
            key.removeprefix("detail_"): value
            for key, value in opts.items()
            if key.startswith(("detail_publication_", "detail_closing_"))
        }
        posting.published_at = listing_date(soup, detail_dates) or posting.published_at
        posting.closing_at = listing_date(soup, detail_dates, field="closing") or posting.closing_at
        return 0

    async def detail(self, client: PublicHTTP, source: SourceSpec, url: str) -> Posting | None:
        response = await client.get(url, source)
        items, _ = structured(response.text, str(response.url), source.options.get("employer"))
        if len(items) == 1:
            return items[0]
        return None
