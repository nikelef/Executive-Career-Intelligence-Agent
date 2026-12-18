import re

import httpx
from bs4 import BeautifulSoup

from app.config import SourceSpec
from app.db import utcnow
from app.models import Vacancy, VacancyHistory, Verification
from app.registry import normalize
from collectors.http import CollectionError, PublicHTTP
from collectors.parsing import structured

CLOSED = re.compile(
    r"\b(?:no longer (?:accepting applications|available|open)|position (?:has been )?filled|"
    r"job (?:has )?expired|job not found|job you are trying to apply for has been filled|posting (?:has been )?closed|"
    r"applications (?:are )?closed|this job is closed)\b",
    re.I,
)


def inspect_response(vacancy: Vacancy, response: httpx.Response) -> tuple[str, dict]:
    status = response.status_code
    evidence: dict = {"http_status": status, "final_url": str(response.url)}
    if status in {401, 403}:
        return "requires_authentication" if status == 401 else "temporarily_inaccessible", evidence
    if status in {404, 410}:
        return ("withdrawn" if status == 410 else "verification_pending"), {
            **evidence,
            "reason": "explicit HTTP Gone" if status == 410 else "not found; require corroboration",
        }
    if status != 200:
        return "temporarily_inaccessible", evidence
    soup = BeautifulSoup(response.text, "lxml")
    view = normalize(soup.get_text(" ", strip=True))
    closed = CLOSED.search(view)
    if closed:
        return "expired", {**evidence, "reason": closed.group(0)}
    jobs, _ = structured(response.text, str(response.url), vacancy.company_name)
    headings = {
        normalize(tag.get_text(" ", strip=True)) for tag in soup.select("h1, title, [itemprop~=title]")
    }
    title = normalize(vacancy.title)
    matched = [
        job
        for job in jobs
        if normalize(job.title) == title
        and (
            not job.requisition
            or not vacancy.requisition_id
            or job.requisition == vacancy.requisition_id
        )
    ]
    vacancy_specific = title in headings or bool(matched)
    if not vacancy_specific and response.url.host == "apply.workable.com" and vacancy.requisition_id:
        og_url = soup.select_one('meta[property="og:url"][content]')
        og_title = soup.select_one('meta[property="og:title"][content]')
        og_description = soup.select_one('meta[property="og:description"][content]')
        if og_url and og_title and og_description:
            public_url = str(og_url["content"]).partition("?")[0].rstrip("/")
            published_title = normalize(str(og_title["content"]))
            vacancy_specific = (
                public_url.startswith("https://apply.workable.com/")
                and public_url.rsplit("/", 1)[-1] == vacancy.requisition_id
                and response.url.path.rstrip("/").rsplit("/", 1)[-1] == vacancy.requisition_id
                and bool(str(og_description["content"]).strip())
                and (published_title == title or published_title.startswith(title + " "))
            )
    if not vacancy_specific:
        return "verification_pending", {**evidence, "reason": "no vacancy identity on page"}
    if any(job.closing_at and job.closing_at < utcnow() for job in matched):
        return "expired", {**evidence, "reason": "expired published closing date"}
    if re.search(r"\b(?:sign in to apply|log in to apply|login required)\b", view):
        return "requires_authentication", {**evidence, "reason": "application requires account access"}
    apply = [
        tag
        for tag in soup.select("a[href], form[action], button")
        if re.search(
            r"\bapply(?: now| for this (?:job|position))?\b", normalize(tag.get_text(" ", strip=True))
        )
    ]
    hrefs = [str(tag.get("href") or tag.get("action") or "") for tag in apply]
    mechanism = (
        any(
            link
            and not link.startswith(("javascript:", "mailto:", "/careers/"))
            and (
                "/apply" in link.lower()
                or "application" in link.lower()
                or (
                    vacancy.application_url is not None
                    and httpx.URL(str(response.url)).join(link) == httpx.URL(vacancy.application_url)
                )
                or (vacancy.requisition_id and vacancy.requisition_id in link)
            )
            for link in hrefs
        )
        or bool(soup.select_one("form input[type=file]"))
        or any(job.application_url for job in matched)
    )
    return ("verified_active" if mechanism else "employer_listed"), {
        **evidence,
        "reason": "vacancy identity matched",
        "application_mechanism": mechanism,
    }


async def check(client: PublicHTTP, vacancy: Vacancy, spec: SourceSpec) -> Verification:
    url = vacancy.source_url
    evidence: dict
    if vacancy.closing_at and vacancy.closing_at < utcnow():
        status, evidence = "expired", {"closing_date": vacancy.closing_at.isoformat()}
    else:
        try:
            response = await client.get(url, spec, accept_errors=True)
            status, evidence = inspect_response(vacancy, response)
            if status in {"verified_active", "employer_listed"} and (
                spec.category != "employer" and not spec.category.endswith("_employer")
            ):
                if "recruit" in spec.category or spec.category == "executive_search":
                    evidence["publisher_type"] = "recruiter"
                    if status == "employer_listed":
                        status = "recruiter_listed"
                else:
                    status = "indexed_only"
        except CollectionError as exc:
            status = (
                "requires_authentication"
                if exc.outcome == "authentication_required"
                else ("temporarily_inaccessible")
            )
            evidence = {"outcome": exc.outcome, "reason": str(exc), "http_status": exc.status}
    return Verification(vacancy_id=vacancy.id, status=status, evidence=evidence, url=url)


def apply_verification(vacancy: Vacancy, verification: Verification) -> VacancyHistory | None:
    now = utcnow()
    vacancy.last_verified = now
    old = vacancy.status
    vacancy.verification_status = verification.status
    if verification.status in {"expired", "withdrawn"}:
        vacancy.status = verification.status
    elif verification.status == "verified_active":
        vacancy.status = "active"
    if old != vacancy.status:
        vacancy.updated_at = now
        return VacancyHistory(
            vacancy_id=vacancy.id,
            at=now,
            event=vacancy.status,
            changes={"status": {"before": old, "after": vacancy.status}},
        )
    return None
