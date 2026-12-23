"""Read the public job indexes selected in the source registry. Follow only reviewed links."""

import json
import re
from datetime import UTC, datetime, time
from urllib.parse import urljoin, urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from app.config import SourceSpec
from app.db import utcnow
from app.ranking import GREECE, US_ATHENS
from app.registry import normalize
from collectors.base_collector import Collected, Posting, date_value
from collectors.http import TRANSIENT, CollectionError, PublicHTTP
from collectors.parsing import clean, general_application, structured


def greek_location(label: str) -> bool:
    return bool(re.search(GREECE, normalize(label)) and not US_ATHENS.search(label))


def ashby_jobs(html: str, url: str, employer: str) -> list[Posting]:
    # The employer's public board embeds the listings as JSON. Never evaluate page scripts.
    text = html.partition("window.__appData = ")[2].lstrip()
    data, _ = json.JSONDecoder().raw_decode(text)
    org, board = data["organization"], data["jobBoard"]
    slug = urlsplit(url).path.strip("/")
    if (
        org["hostedJobsPageSlug"] != slug
        or normalize(org["name"]) != normalize(employer)
        or board.get("stealthAccess") is not False
        or not isinstance(board["jobPostings"], list)
    ):
        raise ValueError("Ashby board identity or visibility changed")
    jobs = []
    for row in board["jobPostings"]:
        key = str(UUID(row["id"]))
        locations = [row["locationName"], *(item["locationName"] for item in row["secondaryLocations"])]
        jobs.append(
            Posting(
                company=employer,
                title=row["title"].strip(),
                requisition=key,
                url=f"{url.rstrip('/')}/{key}",
                location="; ".join(locations),
                arrangement=row.get("workplaceType"),
                employment_type=row.get("employmentType"),
                evidence={"listing_url": url, "locations": locations},
            )
        )
    return jobs


def bamboo_jobs(data: dict, url: str, employer: str) -> list[Posting]:
    rows = data["result"]
    if (
        not isinstance(rows, list)
        or type(data["meta"]["totalCount"]) is not int
        or len(rows) != data["meta"]["totalCount"]
    ):
        raise ValueError("Incomplete BambooHR job index")
    jobs = []
    for row in rows:
        key = str(row["id"])
        if not key.isdecimal():
            raise ValueError("Invalid BambooHR vacancy ID")
        location = row.get("location") or {}
        ats = row.get("atsLocation") or {}
        parts = [
            ats.get("city") or location.get("city"),
            ats.get("state") or location.get("state"),
            ats.get("country"),
        ]
        jobs.append(
            Posting(
                company=employer,
                title=row["jobOpeningName"].strip(),
                url=urljoin(url, key),
                location=", ".join(dict.fromkeys(filter(None, parts))),
                country=ats.get("country"),
                requisition=key,
                employment_type=row.get("employmentStatusLabel"),
                evidence={"listing_url": url, "location": location},
            )
        )
    return jobs


def pinpoint_jobs(data: dict, url: str, employer: str) -> list[Posting]:
    rows = data["data"]
    if not isinstance(rows, list) or not rows or data.get("next") or data.get("links", {}).get("next"):
        raise ValueError("Expected the complete Pinpoint job index")
    jobs = []
    for row in rows:
        key = str(row["id"])
        if not key.isdecimal() or row["url"] != urljoin(url, f"/en/jobs/{key}"):
            raise ValueError("Unrecognised Pinpoint job address")
        jobs.append(
            Posting(
                company=employer,
                title=row["title"].strip(),
                url=row["url"],
                requisition=key,
                location=(row.get("location") or {}).get("name"),
                employment_type=row.get("employment_type"),
                arrangement=row.get("workplace_type"),
                closing_at=date_value(row.get("deadline_at")),
                evidence={"listing_url": url},
            )
        )
    return jobs


def reed_jobs(soup: BeautifulSoup, url: str) -> list[Posting]:
    state = soup.select_one("script#__NEXT_DATA__")
    if not state:
        raise ValueError("Missing Reed search state")
    page = json.loads(state.get_text())["props"]["pageProps"]
    results = page["searchResults"]
    if (
        normalize(page["criteria"]["location"]["locationName"]) != "greece"
        or not isinstance(results["jobs"], list)
        or results["count"] != len(results["jobs"])
    ):
        raise ValueError("Reed Greece filter or result total changed")
    jobs = []
    for row in results["jobs"]:
        detail = row["jobDetail"]
        key = str(detail["jobId"])
        path = row["url"]
        if not key.isdecimal() or not re.fullmatch(r"/jobs/[\w-]+/" + key, path):
            raise ValueError("Invalid Reed job link")
        if detail.get("isWithdrawn") or row.get("isWithdrawn"):
            continue
        jobs.append(
            Posting(
                title=detail["jobTitle"],
                company=detail["ouName"],
                url=urljoin(url, path),
                requisition=key,
                location=detail["displayLocationName"],
                evidence={"listing_url": url},
            )
        )
    return jobs


def space_jobs(soup: BeautifulSoup, url: str) -> list[Posting]:
    cards = soup.select(".result-list a.result, .result-list > article.job-card")
    note = soup.select_one(".limit-note")
    total = re.fullmatch(r"Showing 1[–-](\d+) roles?\.", note.get_text(strip=True) if note else "")
    if (
        not cards
        or not total
        or len(cards) != int(total[1])
        or soup.select_one('a[rel~="next"], a[href*="page="]')
    ):
        raise ValueError("Outer Space Jobs listing missing or pagination changed")
    jobs = []
    for card in cards:
        if card.name == "article":
            heading = card.select_one("h3 a.title[href]")
            fields = card.select(".meta > span")
            if not heading or len(fields) != 2:
                raise ValueError("Incomplete space job card")
            path = str(heading["href"])
            employer, location = (field.get_text(" ", strip=True) for field in fields)
        else:
            heading = card.select_one(".result-main strong")
            meta = card.select_one(".result-main small")
            if not heading or not meta:
                raise ValueError("Incomplete space job card")
            path = str(card["href"])
            employer, _, location = meta.get_text(" ", strip=True).partition("·")
        if not employer.strip() or not re.fullmatch(r"/jobs/[\w-]+", path):
            raise ValueError("Invalid space job card")
        if not greek_location(location):
            raise ValueError("Space job board no longer filtered to Greece")
        jobs.append(
            Posting(
                title=heading.get_text(" ", strip=True),
                company=employer.strip(),
                url=urljoin(url, path),
                location=location.strip(),
                evidence={"listing_url": url},
            )
        )
    return jobs


def afry_jobs(data: dict, url: str, employer: str) -> list[Posting]:
    if data["CacheCold"] is not False or not data["Adverts"]:
        raise ValueError("AFRY did not return its populated vacancy index")
    jobs = []
    for row in data["Adverts"]:
        if "gr" not in row["Location"]:
            continue
        deadline = date_value(row.get("LastApplyDate"))
        if deadline:
            deadline = (
                datetime.combine(deadline.date(), time.max, ZoneInfo("Europe/Athens"))
                .astimezone(UTC)
                .replace(tzinfo=None)
            )
            if deadline < utcnow():
                continue
        if not row["DetailUrl"].startswith("/en/careers/available-jobs/"):
            raise ValueError("Unexpected AFRY role URL")
        sites = [city["Name"] for city in row["Cities"] if city["CountryId"] == "gr"]
        jobs.append(
            Posting(
                company=employer,
                title=row["Title"],
                url=urljoin(url, row["DetailUrl"]),
                location=", ".join([*sites, "Greece"]),
                country="GR",
                closing_at=deadline,
                requisition=str(row["Id"]),
                evidence={"listing_url": url, "countries": row["Countries"]},
            )
        )
    return jobs


def eightfold_jobs(data: dict, url: str, employer: str) -> list[Posting]:
    result = data["data"]
    if (
        data["status"] != 200
        or not isinstance(result["positions"], list)
        or result["count"] != len(result["positions"])
    ):
        raise ValueError("Eightfold returned an incomplete location search")
    jobs = []
    for row in result["positions"]:
        if row["positionUrl"] != "/careers/job/" + str(row["id"]):
            raise ValueError("Unexpected job path")
        jobs.append(
            Posting(
                company=employer,
                title=row["name"],
                url=urljoin(url, row["positionUrl"]),
                location="; ".join(row["locations"]),
                published_at=date_value(row.get("postedTs")),
                requisition=str(row["id"]),
                evidence={"listing_url": url},
            )
        )
    return jobs


def google_jobs(soup: BeautifulSoup, url: str, employer: str) -> list[Posting]:
    base = "https://www.google.com/about/careers/applications/"
    count = re.search(r"\b([\d,]+) jobs? matched\b", soup.get_text(" ", strip=True))
    cards = soup.select('li:has(a[href^="jobs/results/"])')
    if (
        not count
        or not soup.find("span", string="Greece")
        or int(count[1].replace(",", "")) != len(cards)
    ):
        raise ValueError("Google job location filter or advertised total changed")
    if not cards and not soup.find("h2", string="No results"):
        raise ValueError("Google returned no explicit empty result")
    jobs = []
    for card in cards:
        title = card.select_one("h3")
        location = card.select_one("span.r0wTof")
        link = card.select_one('a[href^="jobs/results/"]')
        if not title or not location or not link:
            raise ValueError("Incomplete Google job")
        jobs.append(
            Posting(
                company=employer,
                title=title.get_text(" ", strip=True),
                url=urljoin(base, str(link["href"])),
                location=location.get_text(" ", strip=True),
                evidence={"listing_url": url},
            )
        )
    return jobs


def sap_location_jobs(soup: BeautifulSoup, url: str, employer: str) -> list[Posting]:
    query = httpx.URL(url).params["locationsearch"]
    tiles = soup.select("li.job-tile[data-row-index]")
    notice = soup.select_one("#noresults #attention label")
    if notice:
        if tiles or " ".join(notice.stripped_strings) not in {
            f'There are currently no open positions matching " {query} ".',
            f'Es sind momentan keine passenden Stellen offen für " {query} ".',
        }:
            raise ValueError("SAP search notice conflicts with the requested location")
        return []
    label = soup.select_one("#tile-search-results-label")
    total = re.search(r"(?:of|von) (\d+) (?:Jobs|Stellen)", label.get_text(strip=True) if label else "")
    if not tiles or not total or len(tiles) != int(total[1]):
        raise ValueError("Incomplete SAP location search")
    jobs = []
    for number, tile in enumerate(tiles, 1):
        link = tile.select_one('a.jobTitle-link[href^="/job/"]')
        location = tile.select_one(".multilocation div")
        if not link or int(str(tile["data-row-index"])) != number:
            raise ValueError("Unexpected SAP result card")
        jobs.append(
            Posting(
                company=employer,
                title=link.get_text(" ", strip=True),
                url=urljoin(url, str(link["href"])),
                location=location.get_text(" ", strip=True) if location else None,
                evidence={"listing_url": url},
            )
        )
    return jobs


def parse_index(response: httpx.Response, source: SourceSpec) -> list[Posting]:
    kind = source.options["public_index"]
    url = str(response.url)
    employer = source.options["employer"]
    if not source.career_url or response.url != httpx.URL(source.career_url):
        raise ValueError("Redirected away from the reviewed vacancy index")
    if kind == "ashby_board":
        return ashby_jobs(response.text, url, employer)
    if kind == "bamboohr":
        return bamboo_jobs(response.json(), url, employer)
    if kind == "pinpoint":
        return pinpoint_jobs(response.json(), url, employer)
    if kind == "afry":
        return afry_jobs(response.json(), url, employer)
    if kind == "eightfold":
        return eightfold_jobs(response.json(), url, employer)
    soup = BeautifulSoup(response.text, "lxml")
    if kind == "reed":
        return reed_jobs(soup, url)
    if kind == "space":
        return space_jobs(soup, url)
    if kind == "google":
        return google_jobs(soup, url, employer)
    if kind == "sap_location":
        return sap_location_jobs(soup, url, employer)
    raise ValueError("Unsupported public job index")


def enrich(job: Posting, response: httpx.Response, source: SourceSpec) -> Posting:
    kind = source.options["public_index"]
    if kind == "bamboohr":
        row = response.json()["result"]["jobOpening"]
        if (
            row["jobOpeningShareUrl"] != job.url
            or row["jobOpeningStatus"] != "Open"
            or normalize(row["jobOpeningName"]) != normalize(job.title)
        ):
            raise ValueError("BambooHR detail does not match the listed opening")
        job.description = clean(row["description"])
        job.published_at = date_value(row["datePosted"])
        job.country = (row.get("location") or {}).get("addressCountry")
        return job
    soup = BeautifulSoup(response.text, "lxml")
    roles, _ = structured(soup, str(response.url))
    if len(roles) != 1 or normalize(roles[0].title) != normalize(job.title):
        raise ValueError("The detailed advert does not match the listing")
    role = roles[0]
    if kind in {"ashby_board", "pinpoint", "space"} and normalize(role.company) != normalize(
        job.company
    ):
        raise ValueError("Wrong hiring organisation on the vacancy page")
    if kind == "ashby_board" and role.requisition != job.requisition:
        raise ValueError("Different Ashby posting ID")
    # Keep the reviewed detail URL. An index may link to the employer for applications.
    role.url = job.url
    role.application_url = None
    role.evidence.update(job.evidence)
    if kind == "space":
        apply = soup.select_one("a.apply-below[href]")
        if apply:
            destination = urlsplit(str(apply["href"]))
            if (
                destination.scheme == "https"
                and destination.netloc in source.options["employer_link_hosts"]
            ):
                role.application_url = destination.geturl()
    return role


async def boston_careers(client: PublicHTTP, source: SourceSpec, first: httpx.Response) -> Collected:
    soup = BeautifulSoup(first.text, "lxml")
    label = soup.select_one(".Careers-pagination__mobile p")
    count = re.fullmatch(r"Page 1 of (\d+)", label.get_text(strip=True) if label else "")
    if not count or not 1 <= int(count[1]) <= 20:
        raise CollectionError("parser_failure", "Missing or unsupported Boston Dynamics page count")
    result = Collected(response_status=first.status_code)
    seen = set()
    for page in range(1, int(count[1]) + 1):
        if page > 1:
            try:
                response = await client.boston_careers_page(source, page)
            except CollectionError as exc:
                result.partial_reason = f"Careers page {page} failed ({exc.outcome})"
                result.retryable = exc.outcome in TRANSIENT
                return result
            soup = BeautifulSoup(response.text, "lxml")
        result.pages += 1
        cards = soup.select(".Careers-listing li")
        if not cards:
            raise CollectionError("parser_failure", "Missing careers listing")
        for card in cards:
            link = card.select_one("a.Careers-title[href]")
            location = card.select_one(".Careers-location")
            if not link or not location:
                raise CollectionError("parser_failure", "Incomplete employer job card")
            url = str(link["href"])
            if (
                not url.startswith("https://bostondynamics.wd1.myworkdayjobs.com/Boston_Dynamics/job/")
                or url in seen
            ):
                raise CollectionError("parser_failure", "Repeated or unknown employer job link")
            seen.add(url)
            result.postings.append(
                Posting(
                    title=link.get_text(" ", strip=True),
                    url=url,
                    company=source.name,
                    location=location.get_text(" ", strip=True),
                    evidence={"listing_url": str(first.url), "page": page},
                )
            )
    return result


async def collect_index(client: PublicHTTP, source: SourceSpec, url: str) -> Collected:
    response = await client.get(url, source)
    if source.options["public_index"] == "boston_careers":
        return await boston_careers(client, source, response)
    result = Collected(pages=1, response_status=response.status_code)
    try:
        rows = parse_index(response, source)
        if len({job.url for job in rows}) != len(rows):
            raise ValueError("Repeated vacancy in employer index")
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError) as exc:
        raise CollectionError(
            "parser_failure", f"Invalid vacancy index: {type(exc).__name__}", response.status_code
        ) from exc
    kind = source.options["public_index"]
    for job in rows:
        if general_application(job.title) or (
            kind != "sap_location" and not greek_location(job.location or "")
        ):
            result.skipped += 1
            continue
        if kind in {"ashby_board", "bamboohr", "pinpoint", "space", "reed"}:
            target = job.url + ("/detail" if kind == "bamboohr" else "")
            try:
                detail = await client.get(target, source)
                result.pages += 1
                job = enrich(job, detail, source)
            except CollectionError as exc:
                result.retryable |= exc.outcome in TRANSIENT
                result.partial_reason = f"Could not verify a vacancy detail ({exc.outcome})"
                continue
            except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
                result.rejected += 1
                continue
        result.postings.append(job)
    return result
