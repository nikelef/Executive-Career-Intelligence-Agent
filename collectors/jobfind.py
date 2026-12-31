"""Jobfind employer searches, including accounts that publish for several divisions."""

import re
from time import monotonic
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from app.config import SourceSpec
from app.registry import normalize
from collectors.base_collector import Collected
from collectors.http import CollectionError, PublicHTTP
from collectors.parsing import structured

PROFILE = "https://www.jobfind.gr/Companies/View/GR/Etaireies/"
DIRECTORY = "https://www.jobfind.gr/Companies/List/all/GR/Etaireies"
SEARCH = "https://www.jobfind.gr/JobAds/all/all/GR/Theseis_Ergasias?bg="
GUID = r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}"
AD_PATH = re.compile(r"/JobAd/View/GR/Theseis_Ergasias/" + GUID + "/?")
EMPTY = "Δεν βρέθηκαν αποτελέσματα για την αναζήτηση σας!"
MAX_ACCOUNT_PAGES = 28


class ResultCountChanged(ValueError):
    """The live account changed during pagination."""


def advertisers(html: str) -> set[tuple[str, str]]:
    page = BeautifulSoup(html, "lxml")
    title = page.select_one("h1.sectiontitleextra")
    if not title or normalize(title.get_text(" ", strip=True)) != normalize(
        "Θέσεις Εργασίας ανά Εταιρεία"
    ):
        raise ValueError("Missing Jobfind employer directory")
    accounts = set()
    for link in page.select("a.brand[href]"):
        path = re.fullmatch(r"/Companies/View/GR/Etaireies/(" + GUID + r")/?", str(link["href"]))
        label = re.fullmatch(r"(.{1,150})\s+\([1-9]\d*\)", link.get_text(" ", strip=True))
        if path and label:
            accounts.add((normalize(label[1]), PROFILE + path[1]))
    if not accounts:
        raise ValueError("No readable Jobfind advertiser accounts")
    return accounts


def employer_search(board: str) -> str:
    account = board.removeprefix(PROFILE).rstrip("/")
    if not board.startswith(PROFILE) or not re.fullmatch(GUID, account):
        raise ValueError("Invalid Jobfind company profile")
    return f"{SEARCH}{account}/"


def account_page(html: str, account: str) -> tuple[list[str], int, str | None]:
    page = BeautifulSoup(html, "lxml")
    heading = page.select_one("h1.sectiontitlejobslist")
    if not heading:
        raise CollectionError("awaiting_advertisements", "Missing Jobfind employer search heading")
    counter = heading.select_one("span.counter")
    if counter:
        counter.extract()
    if normalize(heading.get_text(" ", strip=True)) != normalize(f"Νέες Θέσεις Εργασίας {account}"):
        raise ValueError("Jobfind did not apply the reviewed employer filter")
    links = [str(a["href"]) for a in page.select(".jobitem h3.title a[href]")]
    empty = any(tag.get_text(" ", strip=True) == EMPTY for tag in page.select("span.fs18 > strong"))
    following = page.select("a.gtnext[href]")
    if len(following) > 1 or (following and not links):
        raise ValueError("Invalid link to another page of Jobfind employer results")
    if not links:
        if empty and not counter and not page.select_one('.jobitem, a[href^="/JobAd/View/"]'):
            return [], 0, None
        raise CollectionError("awaiting_advertisements", "No vacancy table or explicit empty result")
    count = re.fullmatch(r"\(([1-9][0-9]{0,5})\)", counter.get_text(strip=True)) if counter else None
    if (
        empty
        or not count
        or int(count[1]) < len(links)
        or len(links) != len(page.select(".jobitem"))
        or len({url.rstrip("/") for url in links}) != len(links)
        or not all(AD_PATH.fullmatch(url) for url in links)
    ):
        raise ValueError("Invalid or incomplete Jobfind employer results")
    return links, int(count[1]), str(following[0]["href"]) if following else None


def account_links(html: str, account: str) -> list[str]:
    """Read a complete single page for callers without a reviewed search URL."""
    links, total, following = account_page(html, account)
    if following or total != len(links):
        raise ValueError("Invalid or incomplete Jobfind employer results")
    return links


async def listing_paths(client: PublicHTTP, spec: SourceSpec, result: Collected, url: str) -> list[str]:
    """Accept only consecutive next links retaining the exact approved account filter."""
    paths: list[str] = []
    seen: set[str] = set()
    expected = None
    address = url
    for number in range(1, MAX_ACCOUNT_PAGES + 1):
        page = await client.get(address, spec)
        if str(page.url) != address:
            raise ValueError("Jobfind redirected away from the reviewed account")
        result.pages += 1
        result.response_status = page.status_code
        links, total, following = account_page(page.text, spec.options["jobfind_company"])
        if expected is not None and total != expected:
            raise ResultCountChanged("Jobfind employer result count changed between pages")
        expected = total
        paths.extend(links)
        seen.update(path.rstrip("/") for path in links)
        if len(seen) != len(paths) or len(paths) > total:
            raise ValueError("Duplicate or excess Jobfind employer results")
        if not following:
            if len(paths) != total:
                raise ValueError("Incomplete Jobfind employer results")
            return paths
        address = urljoin(url, following)
        pattern = re.escape(url.removesuffix("/")) + r"(?:%2[fF]|/)&pageid=" + str(number + 1)
        if len(paths) >= total or not re.fullmatch(pattern, address):
            raise ValueError("Unexpected Jobfind account pagination")
    raise ValueError("Jobfind employer page cap reached")


async def collect_jobfind(
    client: PublicHTTP, spec: SourceSpec, *, validating: bool = False
) -> Collected:
    url = employer_search(spec.options["jobfind_profile"])
    if url != spec.career_url:
        raise CollectionError("configuration_missing", "Jobfind account differs from its approval")
    # A successful validation can share parsed details once with the same account's
    # collection in this run. Always fetch the listing again and recheck its identity.
    key = (spec.source_id, url)
    previous = client.validated_details.pop(key, None)
    details = {}
    started = monotonic()
    if not validating and previous and started - previous[0] < 900:
        details = previous[1]
    fresh = {}
    result = Collected()
    advertisers = {normalize(name) for name in spec.options["jobfind_advertisers"]}
    try:
        try:
            paths = await listing_paths(client, spec, result, url)
        except ResultCountChanged:
            # Discard the mixed snapshot before opening any job. Only a complete,
            # independently consistent second pass can supply advertisements.
            paths = await listing_paths(client, spec, result, url)
        for path in paths:
            ad_url = urljoin(url, path)
            if (saved := details.get(ad_url)) and normalize(saved.company) in advertisers:
                result.postings.append(saved)
                result.reused_details += 1
                continue
            detail = await client.get(ad_url, spec)
            result.pages += 1
            # Jobfind sometimes emits literal line breaks inside JSON-LD strings.
            # Fold those to spaces here and keep strict JSON decoding for all other errors.
            jobs, rejected = structured(
                detail.text.replace("\r", " ").replace("\n", " "), str(detail.url)
            )
            if (
                rejected
                or len(jobs) != 1
                or str(detail.url).rstrip("/") != ad_url.rstrip("/")
                or jobs[0].url.rstrip("/") != ad_url.rstrip("/")
            ):
                raise ValueError("Could not verify an individual Jobfind advertisement")
            job = jobs[0]
            if normalize(job.company) not in advertisers:
                result.skipped += 1
                continue
            job.evidence["listing_url"] = url
            result.postings.append(job)
            if validating and "no-store" not in detail.headers.get("cache-control", "").lower():
                fresh[ad_url] = job.model_copy(deep=True)
        if not result.postings and (
            paths or normalize(spec.options["jobfind_company"]) not in advertisers
        ):
            raise CollectionError(
                "awaiting_advertisements", "No ads attributed to the reviewed advertiser"
            )
        if fresh:
            client.validated_details[key] = (started, fresh)
        return result
    except ValueError as exc:
        raise CollectionError("parser_failure", str(exc), result.response_status) from exc
