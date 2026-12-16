"""Jobfind employer searches, including accounts that publish for several divisions."""

import re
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


def account_links(html: str, account: str) -> list[str]:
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
    if page.select_one("a.gtnext[href]"):
        raise ValueError("Jobfind employer results need another page")
    if not links:
        if empty and not counter and not page.select_one('.jobitem, a[href^="/JobAd/View/"]'):
            return []
        raise CollectionError("awaiting_advertisements", "No vacancy table or explicit empty result")
    if (
        empty
        or not counter
        or counter.get_text(strip=True) != f"({len(links)})"
        or len(links) != len(page.select(".jobitem"))
        or len({url.rstrip("/") for url in links}) != len(links)
        or not all(AD_PATH.fullmatch(url) for url in links)
    ):
        raise ValueError("Invalid or incomplete Jobfind employer results")
    return links


async def collect_jobfind(client: PublicHTTP, spec: SourceSpec) -> Collected:
    url = employer_search(spec.options["jobfind_profile"])
    if url != spec.career_url:
        raise CollectionError("configuration_missing", "Jobfind account differs from its approval")
    page = await client.get(url, spec)
    if str(page.url) != url:
        raise CollectionError("parser_failure", "Jobfind redirected away from the reviewed account")
    result = Collected(response_status=page.status_code, pages=1)
    advertisers = {normalize(name) for name in spec.options["jobfind_advertisers"]}
    try:
        paths = account_links(page.text, spec.options["jobfind_company"])
        for path in paths:
            ad_url = urljoin(url, path)
            detail = await client.get(ad_url, spec)
            result.pages += 1
            jobs, rejected = structured(detail.text, str(detail.url))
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
        if not result.postings and (
            paths or normalize(spec.options["jobfind_company"]) not in advertisers
        ):
            raise CollectionError(
                "awaiting_advertisements", "No ads attributed to the reviewed advertiser"
            )
        return result
    except ValueError as exc:
        raise CollectionError("parser_failure", str(exc), result.response_status) from exc
