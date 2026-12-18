import re
from typing import Any

import httpx
from lxml import etree
from pydantic import ValidationError

from app.config import SourceSpec
from collectors.base_collector import Collected, Posting, date_value
from collectors.http import TRANSIENT, CollectionError, PublicHTTP
from collectors.parsing import clean, general_application, structured


def localized(value: Any) -> str | None:
    if isinstance(value, dict):
        return value.get("name") or value.get("nameEn")
    return str(value) if value else None


def composite_location(value: dict) -> str | None:
    return (
        ", ".join(str(value[field]) for field in ("city", "region", "country") if value.get(field))
        or None
    )


def widget_locations(row: dict) -> list:
    return row.get("locations") or [
        {"country": row.get("country"), "city": row.get("city"), "region": row.get("state")}
    ]


def combine_widget_rows(rows: list) -> list:
    combined = []
    seen: dict[tuple[str, str], dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            combined.append(row)
            continue
        code = row.get("shortcode")
        url = row.get("url") or row.get("shortlink")
        if (
            not isinstance(code, str)
            or not isinstance(url, str)
            or (row.get("locations") and not isinstance(row["locations"], list))
        ):
            combined.append(row)
            continue
        key = (code, url)
        if earlier := seen.get(key):
            earlier["locations"] = widget_locations(earlier) + widget_locations(row)
            continue
        copy = dict(row)
        seen[key] = copy
        combined.append(copy)
    return combined


def recruitee_xml_offers(content: bytes) -> list[dict]:
    try:
        root = etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))
    except etree.XMLSyntaxError as exc:
        raise ValueError("Invalid Recruitee XML") from exc
    if root.tag != "offers" or root.getroottree().docinfo.doctype:
        raise ValueError("Not a public Recruitee offers feed")
    fields = (
        "id",
        "title",
        "careers_url",
        "location",
        "country_code",
        "department",
        "description",
        "requirements",
        "published_at",
        "close_at",
        "employment_type_code",
    )
    workplace_types = (("hybrid", "hybrid"), ("remote", "remote"), ("on_site", "onsite"))
    rows = []
    for offer in root:
        if not isinstance(offer.tag, str):
            continue
        if offer.tag != "offer":
            raise ValueError("Unexpected element in Recruitee offers feed")
        row = {field: offer.findtext(field) or None for field in fields}
        row["careers_apply_url"] = offer.findtext("apply_url") or None
        row["workplace_type"] = next(
            (
                label
                for field, label in workplace_types
                if (offer.findtext(field) or "").strip().lower() in {"true", "1"}
            ),
            None,
        )
        locations = offer.findall("locations/location")
        if len(locations) > 1:
            countries = {
                place.findtext("country_code") or place.findtext("country") for place in locations
            }
            row["country_code"] = next(iter(countries)) if len(countries) == 1 else None
            names = [
                composite_location(
                    {field: place.findtext(field) for field in ("city", "region", "country")}
                )
                or place.findtext("country_code")
                or "Location unconfirmed"
                for place in locations
            ]
            row["location"] = " or ".join(dict.fromkeys(names))
        rows.append(row)
    return rows


def parse_posting(adapter: str, row: dict, employer: str) -> Posting:
    data: dict[str, Any] = {"company": employer, "evidence": row}
    if adapter == "greenhouse":
        data.update(
            title=row.get("title"),
            url=row.get("absolute_url"),
            requisition=row.get("id") or row.get("requisition_id"),
            location=localized(row.get("location")),
            description=clean(row.get("content")),
            published_at=date_value(row.get("first_published")),
        )
    elif adapter == "lever":
        group = row.get("categories") or {}
        salary = row.get("salaryRange")
        data.update(
            title=row.get("text"),
            url=row.get("hostedUrl"),
            application_url=row.get("applyUrl"),
            requisition=row.get("id"),
            location=group.get("location"),
            employment_type=group.get("commitment"),
            arrangement=row.get("workplaceType"),
            description=clean(row.get("descriptionPlain") or row.get("description")),
            published_at=date_value(row.get("createdAt")),
        )
        if isinstance(salary, dict):
            data["salary"] = {
                "min": salary.get("min"),
                "max": salary.get("max"),
                "currency": salary.get("currency"),
                "period": salary.get("interval"),
                "type": "published_range",
                "evidence": "Lever salaryRange",
            }
    elif adapter == "ashby":
        primary = (row.get("address") or {}).get("postalAddress") or {}
        data.update(
            title=row.get("title"),
            url=row.get("jobUrl"),
            application_url=row.get("applyUrl"),
            requisition=row.get("id"),
            location=row.get("location"),
            country=primary.get("addressCountry"),
            arrangement=row.get("workplaceType") or ("remote" if row.get("isRemote") else None),
            employment_type=row.get("employmentType"),
            description=clean(row.get("descriptionPlain") or row.get("descriptionHtml")),
            published_at=date_value(row.get("publishedAt")),
        )
    elif adapter == "smartrecruiters":
        location = row.get("location") or {}
        slug = row.get("refNumber") or row.get("id")
        public_url = row.get("postingUrl") or row.get("releasedDateUrl")
        company = (row.get("company") or {}).get("identifier")
        if not public_url and company and slug:
            public_url = f"https://jobs.smartrecruiters.com/{company}/{slug}"
        sections = (row.get("jobAd") or {}).get("sections") or {}
        data.update(
            title=row.get("name"),
            url=public_url,
            requisition=row.get("id"),
            location=composite_location(location),
            country=location.get("country"),
            arrangement="remote" if location.get("remote") else None,
            employment_type=localized(row.get("typeOfEmployment")),
            published_at=date_value(row.get("releasedDate")),
            description=clean((sections.get("jobDescription") or {}).get("text")),
            mandatory=[clean(sections["qualifications"].get("text"))]
            if sections.get("qualifications")
            else [],
        )
    elif adapter == "recruitee":
        data.update(
            title=row.get("title"),
            url=row.get("careers_url"),
            application_url=row.get("careers_apply_url"),
            requisition=row.get("id"),
            location=row.get("location"),
            country=row.get("country_code"),
            arrangement=row.get("workplace_type") or ("remote" if row.get("remote") else None),
            employment_type=row.get("employment_type_code") or row.get("employment_type"),
            description=clean(row.get("description")),
            published_at=date_value(row.get("published_at")),
            closing_at=date_value(row.get("close_at")),
            mandatory=[clean(row["requirements"])] if row.get("requirements") else [],
        )
    elif adapter == "workable":
        data.update(
            title=row.get("title"),
            url=row.get("url") or row.get("application_url"),
            application_url=row.get("application_url"),
            requisition=row.get("shortcode") or row.get("id"),
            location=composite_location(row.get("location") or {}),
            description=clean(row.get("description")),
            arrangement="remote" if row.get("telecommuting") else None,
            employment_type=row.get("employment_type"),
            published_at=date_value(row.get("published")),
        )
    elif adapter == "workable_widget":
        locations = row.get("locations")
        if locations:
            public = [place for place in locations if not place.get("hidden")]
            names = [
                name
                for place in public
                if (
                    name := composite_location(
                        {**place, "country": place.get("country") or place.get("countryCode")}
                    )
                )
            ]
            countries = {place.get("countryCode") or place.get("country") for place in public}
            pair_separator = " or " if len(countries) > 1 else "; "
            location = pair_separator.join(dict.fromkeys(names)) or None
            country = next(iter(countries)) if len(countries) == 1 else None
        else:
            location = composite_location(
                {"city": row.get("city"), "region": row.get("state"), "country": row.get("country")}
            )
            country = row.get("country")
        data.update(
            title=row.get("title"),
            url=row.get("url") or row.get("shortlink"),
            application_url=row.get("application_url"),
            requisition=row.get("shortcode"),
            location=location,
            country=country,
            description=clean(row.get("description")),
            arrangement="remote" if row.get("telecommuting") else None,
            employment_type=row.get("employment_type") or None,
            published_at=date_value(row.get("published_on")),
        )
    else:
        raise ValueError(f"Unknown ATS adapter {adapter}")
    requisition = data.get("requisition")
    if requisition is not None:
        data["requisition"] = str(requisition)[:200]
    return Posting.model_validate(data)


class ATSCollector:
    async def validate(self, client: PublicHTTP, source: SourceSpec) -> Collected:
        return await self.collect(client, source)

    async def collect(self, client: PublicHTTP, source: SourceSpec) -> Collected:
        if not source.career_url or not source.options.get("employer"):
            raise CollectionError("configuration_missing", "ATS board URL and employer are required")
        adapter = source.adapter
        use_recruitee_xml = adapter == "recruitee" and source.options.get("recruitee_xml") is True
        fields = {
            "greenhouse": "jobs",
            "ashby": "jobs",
            "smartrecruiters": "content",
            "recruitee": "offers",
            "workable": "jobs",
            "workable_widget": "jobs",
        }
        result = Collected()
        limit = min(100, max(1, int(source.options.get("page_size", 100))))
        max_pages = min(100, max(1, int(source.options.get("max_pages", 100))))
        offset = 0
        url = httpx.URL(source.career_url)
        if adapter == "workable_widget":
            url = url.copy_merge_params({"details": "true"})
        seen = set()
        department_prefixes = tuple(
            prefix.casefold() for prefix in source.options.get("department_prefixes", [])
        )
        for _ in range(max_pages):
            page = url
            if adapter == "smartrecruiters":
                page = url.copy_merge_params({"offset": offset, "limit": limit})
            if adapter == "lever":
                page = url.copy_merge_params({"skip": offset, "limit": limit, "mode": "json"})
            try:
                response = await client.get(str(page), source)
                result.response_status = response.status_code
                body: Any = (
                    {"offers": recruitee_xml_offers(response.content)}
                    if use_recruitee_xml
                    else response.json()
                )
                if adapter == "workable_widget" and source.options.get("widget_name"):
                    if not isinstance(body, dict) or body.get("name") != source.options["widget_name"]:
                        raise ValueError("Unexpected Workable account")
                rows = body if adapter == "lever" else body[fields[adapter]]
                if not isinstance(rows, list):
                    raise ValueError("Expected a list of ATS postings")
            except (KeyError, TypeError, ValueError, CollectionError) as exc:
                if not result.pages:
                    if isinstance(exc, CollectionError):
                        raise
                    raise CollectionError(
                        "parser_failure", "Unexpected ATS response schema", result.response_status
                    ) from exc
                result.partial_reason = (
                    str(exc) if isinstance(exc, CollectionError) else "Invalid next page"
                )
                if isinstance(exc, CollectionError):
                    result.response_status = exc.status
                    result.retryable = exc.outcome in TRANSIENT
                return result
            result.pages += 1
            if adapter == "workable_widget":
                grouped = combine_widget_rows(rows)
                result.skipped += len(rows) - len(grouped)
                rows = grouped
            for row in rows:
                try:
                    if adapter == "ashby" and row.get("isListed") is False:
                        continue
                    if department_prefixes and not str(
                        row.get("department") or ""
                    ).casefold().startswith(department_prefixes):
                        result.skipped += 1
                        continue
                    posting = parse_posting(adapter, row, source.options["employer"])
                    if use_recruitee_xml:
                        for posting_url in filter(None, (posting.url, posting.application_url)):
                            if not posting_url.startswith("https://"):
                                raise ValueError("Recruitee feed link must use HTTPS")
                            client.destination(posting_url, source)
                    if general_application(posting.title):
                        result.skipped += 1
                        continue
                    key = (posting.requisition, posting.url)
                    if key in seen:
                        result.partial_reason = "Repeated ATS posting across pages"
                        continue
                    seen.add(key)
                    result.postings.append(posting)
                except (ValidationError, AttributeError, TypeError, ValueError, CollectionError):
                    result.rejected += 1
            if adapter not in {"smartrecruiters", "lever", "workable"} or not rows:
                return result
            if adapter == "workable":
                next_url = (body.get("paging") or {}).get("next")
                if not next_url:
                    return result
                url = httpx.URL(str(response.url)).join(next_url)
                continue
            offset += len(rows)
            if adapter == "smartrecruiters" and isinstance(body.get("totalFound"), int):
                if offset >= body["totalFound"]:
                    return result
            elif len(rows) < limit:
                return result
            if result.partial_reason:
                return result
        result.partial_reason = "Configured ATS page cap reached"
        return result

    async def detail(self, client: PublicHTTP, source: SourceSpec, url: str) -> Posting | None:
        response = await client.get(url, source)
        items, _ = structured(response.text, str(response.url), source.options.get("employer"))
        return items[0] if len(items) == 1 else None


def personio_postings(content: bytes, source: SourceSpec) -> tuple[list[Posting], int]:
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(content, parser)
    if root.tag != "workzag-jobs":
        raise ValueError("Not a Personio jobs export")
    template = source.options.get("job_url_template") or ""
    if not re.search(r"\{id\}", template):
        raise ValueError("Set job_url_template to a documented career-page URL containing {id}")
    rows = []
    rejected = 0
    for item in root.findall("position"):
        try:
            job_id = item.findtext("id")
            if not job_id or not job_id.isdigit():
                raise ValueError("Missing or invalid job ID")
            rows.append(
                Posting(
                    company=source.options["employer"],
                    title=item.findtext("name") or "",
                    requisition=job_id,
                    location=item.findtext("office"),
                    employment_type=item.findtext("employmentType"),
                    url=template.replace("{id}", job_id),
                    description=clean(" ".join(item.itertext())),
                    published_at=date_value(item.findtext("createdAt")),
                    evidence={"xml": etree.tostring(item, encoding="unicode")},
                )
            )
        except (ValidationError, KeyError, ValueError):
            rejected += 1
    return rows, rejected
