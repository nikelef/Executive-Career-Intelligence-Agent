import asyncio
import hashlib
import ipaddress
import random
import re
import socket
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from protego import Protego
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.config import Settings, SourceSpec
from app.db import utcnow
from app.models import HttpCache, SourcePolicy

if TYPE_CHECKING:
    from collectors.base_collector import Posting

USER_AGENT = "ECIA/0.1 (public recruitment monitoring)"
ISG_SEARCH = "https://www.isg.com/jobs/search/index.jsf"
INTERTANKO_SEARCH = "https://intertanko.com/about-us/membership/member-search"
MAX_BODY = 32 * 1024 * 1024
REDIRECT_STATUS = {301, 302, 303, 307, 308}
TRANSIENT = {"rate_limited", "temporarily_unavailable"}


def canonical_host_pair(first: str, second: str) -> bool:
    first, second = sorted((first, second), key=len)
    return (
        "." in first
        and not first.startswith("www.")
        and not first.rpartition(".")[2].isdigit()
        and second == f"www.{first}"
    )


class CollectionError(Exception):
    def __init__(self, outcome: str, message: str, status: int | None = None):
        super().__init__(message)
        self.outcome = outcome
        self.status = status


@dataclass
class Domain:
    concurrency: asyncio.Semaphore
    pacing: asyncio.Lock
    next_request: float = 0


def retry_delay(value: str | None, attempt: int) -> float:
    if value:
        try:
            return max(0, float(int(value)))
        except ValueError:
            try:
                return max(0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return 2**attempt + random.uniform(0, 0.5)
    return 2**attempt + random.uniform(0, 0.5)


async def public_address(host: str, port: int) -> str:
    records = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(item[4][0] for item in records))
    if not addresses:
        raise CollectionError("invalid_url", "Host returned no DNS addresses")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback:
            raise CollectionError("access_prohibited", "Destination resolved to a non-public address")
    return next((ip for ip in addresses if ":" not in ip), addresses[0])


class PublicHTTP:
    def __init__(self, settings: Settings, engine: Engine | None = None, transport=None):
        self.settings = settings
        self.engine = engine
        self.global_limit = asyncio.Semaphore(settings.http_concurrency)
        self.domains: dict[str, Domain] = {}
        self.robots: dict[str, Protego | None] = {}
        self.robot_locks: dict[str, asyncio.Lock] = {}
        self.source_limits: dict[str, asyncio.Semaphore] = {}
        self.validated_details: dict[tuple[str, str], tuple[float, dict[str, Posting]]] = {}
        self.canonical_redirects: dict[str, dict[tuple[str, str], dict[str, str | int]]] = {}
        self.client = httpx.AsyncClient(
            timeout=settings.http_timeout,
            trust_env=False,
            transport=transport,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=False,
            # Each pinned IP connection must use the current hostname's TLS SNI.
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.validated_details.clear()
        await self.client.aclose()

    @staticmethod
    def _destination_parts(url: str) -> tuple[str, str, int]:
        try:
            if any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
                raise ValueError
            parts = urlsplit(url)
            host = (parts.hostname or "").rstrip(".").lower().encode("idna").decode("ascii")
            port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
        except (ValueError, UnicodeError) as exc:
            raise CollectionError("invalid_url", "Malformed destination URL") from exc
        if not host or parts.scheme not in {"http", "https"} or parts.username is not None:
            raise CollectionError("invalid_url", "Only HTTP(S) URLs without credentials are supported")
        if port != (443 if parts.scheme == "https" else 80):
            raise CollectionError("access_prohibited", "Non-standard destination port")
        return host, f"{parts.scheme}://{host}", port

    def destination(self, url: str, spec: SourceSpec) -> tuple[str, str, int]:
        host, origin, port = self._destination_parts(url)
        if account := spec.options.get("smartcv_account"):
            parts = urlsplit(url)
            if (
                origin != "https://apply.smartcv.co"
                or parts.query
                or not re.fullmatch(
                    rf"/(?:robots\.txt|{re.escape(account)}(?:/job/[\w-]+)?/?)", parts.path
                )
            ):
                raise CollectionError("access_prohibited", "Outside the approved SmartCV account")
        allowed = {entry.lower().rstrip(".") for entry in spec.allowed_hosts}
        if host not in allowed and not any(
            target == host and previous in allowed
            for previous, target in self.canonical_redirects.get(spec.source_id, {})
        ):
            raise CollectionError(
                "access_prohibited", f"Destination host {host} is outside source policy"
            )
        return host, origin, port

    def redirect_evidence(self, source_id: str) -> list[dict[str, str | int]]:
        return list(self.canonical_redirects.get(source_id, {}).values())

    def retry_not_before(self, spec: SourceSpec) -> datetime | None:
        now = asyncio.get_running_loop().time()
        remaining = max(
            (
                domain.next_request - now
                for host in spec.allowed_hosts
                if (domain := self.domains.get(host.lower().rstrip(".").removeprefix("www.")))
            ),
            default=0,
        )
        if remaining <= 60:
            return None
        now_utc = utcnow()
        if remaining >= (datetime.max - now_utc).total_seconds():
            return datetime.max
        return now_utc + timedelta(seconds=remaining)

    def _redirect(self, response: httpx.Response, spec: SourceSpec, *, robots: bool = False) -> str:
        if not (location := response.headers.get("location")):
            raise CollectionError("invalid_url", "Redirect lacked a destination")
        previous, origin, _ = self.destination(str(response.url), spec)
        url, _ = urldefrag(urljoin(str(response.url), location))
        # The public JSF portal appends a window number using an HTTP Location.
        # Keep the original HTTPS endpoint and accept only the new numeric query.
        if (
            not robots
            and spec.source_id == "seed-isg-greece"
            and spec.adapter == "isg_greece"
            and str(response.url) == spec.career_url == ISG_SEARCH
            and re.fullmatch(r"http://www\.isg\.com/jobs/search/index\.jsf\?dswid=-?\d{1,12}", url)
        ):
            url = ISG_SEARCH + "?" + urlsplit(url).query
        target, target_origin, _ = self._destination_parts(url)
        if spec.options.get("registered_redirects_only") and target not in spec.allowed_hosts:
            raise CollectionError("access_prohibited", f"Unregistered redirect host {target}")
        alias = canonical_host_pair(previous, target)
        if not alias:
            self.destination(url, spec)
        if origin.startswith("https:") and target_origin.startswith("http:"):
            raise CollectionError("access_prohibited", "Redirect attempted to downgrade HTTPS to HTTP")
        if alias or (previous == target and origin != target_origin):
            # Register only the exact destination advertised by the approved origin.
            self.canonical_redirects.setdefault(spec.source_id, {}).setdefault(
                (previous, target),
                {
                    "from": origin,
                    "to": target_origin,
                    "status": response.status_code,
                    "phase": "robots" if robots else "page",
                },
            )
        self.destination(url, spec)
        return url

    async def _request(
        self,
        url: str,
        spec: SourceSpec,
        headers: dict[str, str],
        crawl_delay=0,
        *,
        search_form: dict[str, str] | None = None,
    ):
        host, _, port = self.destination(url, spec)
        domain = self.domains.setdefault(
            host.removeprefix("www."),
            Domain(asyncio.Semaphore(self.settings.domain_concurrency), asyncio.Lock()),
        )
        source_limit = self.source_limits.setdefault(
            spec.source_id, asyncio.Semaphore(spec.max_concurrency)
        )
        loop = asyncio.get_running_loop()
        async with source_limit, domain.concurrency:
            async with domain.pacing:
                wait = max(0, domain.next_request - loop.time())
                if wait > 60:
                    raise CollectionError(
                        "rate_limited", "Domain is paused by Retry-After or robots pacing"
                    )
                await asyncio.sleep(wait)
                domain.next_request = loop.time() + max(1 / spec.rate_limit, crawl_delay)
            async with self.global_limit:
                address = await asyncio.wait_for(public_address(host, port), self.settings.http_timeout)
                original = httpx.URL(url)
                pinned = original.copy_with(host=address)
                request_headers = {**headers, "Host": host}
                async with self.client.stream(
                    "POST" if search_form is not None else "GET",
                    pinned,
                    data=search_form,
                    headers=request_headers,
                    extensions={"sni_hostname": host},
                ) as response:
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_BODY:
                            raise CollectionError("parser_failure", "Response exceeds configured limit")
                    response_headers = [
                        (key, value)
                        for key, value in response.headers.raw
                        if key.lower()
                        not in {b"content-encoding", b"content-length", b"transfer-encoding"}
                    ]
                    return httpx.Response(
                        response.status_code,
                        headers=response_headers,
                        content=bytes(body),
                        request=httpx.Request(response.request.method, original),
                    )

    async def _retry(self, url, spec, headers, crawl_delay=0):
        for attempt in range(self.settings.http_retries):
            try:
                response = await self._request(url, spec, headers, crawl_delay)
            except (httpx.HTTPError, OSError, TimeoutError) as exc:
                if attempt + 1 == self.settings.http_retries:
                    if isinstance(exc, socket.gaierror):
                        host, _, _ = self.destination(url, spec)
                        raise CollectionError(
                            "temporarily_unavailable", f"DNS lookup failed for {host}"
                        ) from exc
                    raise CollectionError("temporarily_unavailable", type(exc).__name__) from exc
                await asyncio.sleep(retry_delay(None, attempt))
                continue
            if response.status_code not in {408, 429, 500, 502, 503, 504}:
                return response
            delay = retry_delay(response.headers.get("Retry-After"), attempt)
            host, _, _ = self.destination(url, spec)
            domain = self.domains[host.removeprefix("www.")]
            domain.next_request = max(domain.next_request, asyncio.get_running_loop().time() + delay)
            if delay > 60 or attempt + 1 == self.settings.http_retries:
                return response
        raise AssertionError("At least one retry attempt is required")

    async def _robots(self, url, spec) -> float:
        _, origin, _ = self.destination(url, spec)
        lock = self.robot_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self.robots:
                robots_url = origin + "/robots.txt"
                for _ in range(6):
                    response = await self._retry(robots_url, spec, {})
                    if response.status_code not in REDIRECT_STATUS:
                        break
                    robots_url = self._redirect(response, spec, robots=True)
                else:
                    raise CollectionError("invalid_url", "robots.txt redirect limit exceeded")
                if response.status_code in {404, 410}:
                    self.robots[origin] = None
                elif response.status_code == 200 and not response.text.lstrip().startswith("<"):
                    self.robots[origin] = Protego.parse(response.text)
                else:
                    outcome = {
                        401: "authentication_required",
                        403: "access_prohibited",
                        429: "rate_limited",
                    }.get(response.status_code, "temporarily_unavailable")
                    raise CollectionError(
                        outcome, "Could not safely read robots.txt", response.status_code
                    )
        rules = self.robots[origin]
        if not rules:
            return 0
        if not rules.can_fetch(url, "ECIA"):
            raise CollectionError("access_prohibited", "robots.txt disallows this path")
        frequency = rules.request_rate("ECIA")
        paced = frequency.seconds / frequency.requests if frequency and frequency.requests else 0
        return max(rules.crawl_delay("ECIA") or 0, paced)

    def _check_policy(self, spec: SourceSpec, cache_key: str | None = None) -> HttpCache | None:
        if spec.access_policy != "approved_public":
            raise CollectionError("access_prohibited", "Public access policy is not approved")
        if spec.options.get("local_only") and self.settings.environment != "local":
            raise CollectionError("access_prohibited", "Publisher permits individual local use only")
        if spec.adapter == "isg_greece" and (
            spec.source_id != "seed-isg-greece"
            or spec.career_url != ISG_SEARCH
            or spec.country != "GR"
            or self.settings.environment != "local"
        ):
            raise CollectionError("access_prohibited", "Unapproved ISG search")
        if self.engine:
            with Session(self.engine) as session:
                # A queued or paginated search can outlive an approval.
                policy = session.get(SourcePolicy, spec.source_id)
                if policy and policy.access == "restricted":
                    raise CollectionError("access_prohibited", "Source access was withdrawn")
                if cache_key and spec.adapter != "isg_greece" and spec.source_id != "seed-intertanko":
                    return session.get(HttpCache, cache_key)
        return None

    async def intertanko_greece(self, spec: SourceSpec, token_name: str, page: int) -> httpx.Response:
        """Select Greece on the public INTERTANKO directory. Never submit a login or follow a POST redirect."""
        self._check_policy(spec)
        if (
            spec.source_id != "seed-intertanko"
            or spec.career_url != INTERTANKO_SEARCH
            or spec.adapter != "directory"
            or spec.country != "GR"
            or spec.options.get("verify_greek_shipping_members") is not True
            or not re.fullmatch(r"[a-f0-9]{32}", token_name)
            or type(page) is not int
            or not 0 <= page < 30
        ):
            raise CollectionError("access_prohibited", "Unapproved member directory search")
        delay = await self._robots(INTERTANKO_SEARCH, spec)
        form = {token_name: "1", "country": "Greece", "keyword": ""}
        if page:
            form["pagenum"] = str(page)
        try:
            response = await self._request(INTERTANKO_SEARCH, spec, {}, delay, search_form=form)
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            raise CollectionError("temporarily_unavailable", type(exc).__name__) from exc
        if response.status_code != 200:
            outcome = (
                "access_prohibited" if response.status_code in {401, 403} else "temporarily_unavailable"
            )
            raise CollectionError(outcome, "INTERTANKO filter unavailable", response.status_code)
        return response

    async def boston_careers_page(self, spec: SourceSpec, page: int) -> httpx.Response:
        """Only the public Boston Dynamics careers pagination action, with no user input."""
        self._check_policy(spec)
        if (
            spec.source_id != "seed-boston-dynamics"
            or spec.adapter != "html"
            or spec.career_url != "https://bostondynamics.com/careers"
            or spec.options.get("public_index") != "boston_careers"
            or type(page) is not int
            or not 2 <= page <= 20
        ):
            raise CollectionError("access_prohibited", "Unapproved careers pagination request")
        url = "https://bostondynamics.com/wp-admin/admin-ajax.php"
        self.destination(url, spec)
        delay = await self._robots(url, spec)
        form = {
            "action": "clickedContent",
            "paged": str(page),
            "searchTerm": "",
            "location": "",
            "timeType": "",
            "jobType": "",
            "jobFamily": "",
        }
        try:
            response = await self._request(url, spec, {}, delay, search_form=form)
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            raise CollectionError("temporarily_unavailable", type(exc).__name__) from exc
        if response.status_code != 200:
            outcome = (
                "access_prohibited" if response.status_code in {401, 403} else "temporarily_unavailable"
            )
            raise CollectionError(outcome, "Careers pagination failed", response.status_code)
        return response

    async def isg_greece_filter(
        self, spec: SourceSpec, window: str, state: str, tree: str, row: str
    ) -> httpx.Response:
        """Only the public ISG job search's location selection. No other form actions."""
        self._check_policy(spec)
        if (
            spec.adapter != "isg_greece"
            or not re.fullmatch(r"-?\d{1,12}", window)
            or not re.fullmatch(r"formSearchCriteria:j_idt\d{1,6}", tree)
            or not re.fullmatch(r"\d{1,4}(?:_\d{1,4}){0,3}", row)
            or not 1 <= len(state) <= 8192
        ):
            raise CollectionError("access_prohibited", "Unapproved ISG search")
        url = f"{ISG_SEARCH}?dswid={window}"
        delay = await self._robots(url, spec)
        form = {
            "javax.faces.partial.ajax": "true",
            "javax.faces.source": tree,
            "javax.faces.partial.execute": tree,
            "javax.faces.partial.render": "formSearchCriteria:resultcount stellenangebote",
            "javax.faces.behavior.event": "select",
            "javax.faces.partial.event": "select",
            "formSearchCriteria": "formSearchCriteria",
            f"{tree}_selection": row,
            f"{tree}_instantSelection": row,
            "javax.faces.ViewState": state,
            "javax.faces.ClientWindow": window,
        }
        try:
            response = await self._request(
                url,
                spec,
                {"Faces-Request": "partial/ajax", "X-Requested-With": "XMLHttpRequest"},
                delay,
                search_form=form,
            )
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            raise CollectionError("temporarily_unavailable", type(exc).__name__) from exc
        if response.status_code != 200:
            outcome = (
                "access_prohibited" if response.status_code in {401, 403} else "temporarily_unavailable"
            )
            raise CollectionError(outcome, "ISG search unavailable", response.status_code)
        return response

    async def get(self, url: str, spec: SourceSpec, *, accept_errors=False) -> httpx.Response:
        for _ in range(6):
            key = hashlib.sha256(url.encode()).hexdigest()
            cached = self._check_policy(spec, key)
            self.destination(url, spec)
            delay = await self._robots(url, spec)
            headers = {}
            if cached and cached.etag:
                headers["If-None-Match"] = cached.etag
            if cached and cached.modified:
                headers["If-Modified-Since"] = cached.modified
            response = await self._retry(url, spec, headers, delay)
            if response.status_code in REDIRECT_STATUS:
                url = self._redirect(response, spec)
                continue
            if response.status_code == 304 and cached:
                response = httpx.Response(
                    200,
                    content=cached.body,
                    headers={"Content-Type": cached.content_type or "", "X-ECIA-Cache": "revalidated"},
                    request=response.request,
                )
            if response.status_code == 200:
                prefix = response.content[:65536].lower()
                if b"one moment, please" in prefix and b"your request is being verified" in prefix:
                    raise CollectionError(
                        "temporarily_unavailable", "Publisher returned a verification page", 200
                    )
            if (
                self.engine
                and spec.adapter != "isg_greece"
                and spec.source_id != "seed-intertanko"
                and response.status_code == 200
                and (response.headers.get("etag") or response.headers.get("last-modified"))
                and "no-store" not in response.headers.get("cache-control", "").lower()
            ):
                with Session(self.engine) as session, session.begin():
                    session.merge(
                        HttpCache(
                            key=key,
                            body=response.content,
                            etag=response.headers.get("etag"),
                            modified=response.headers.get("last-modified"),
                            content_type=response.headers.get("content-type"),
                            updated_at=utcnow(),
                        )
                    )
            # HTTP 202 acknowledges a request without delivering a completed
            # result. Leave the normal scheduler to retry it later.
            if response.status_code == 202 and not accept_errors:
                raise CollectionError("temporarily_unavailable", "Publisher returned HTTP 202", 202)
            if response.is_success or accept_errors:
                return response
            outcome = {
                401: "authentication_required",
                402: "subscription_required",
                403: "access_prohibited",
                404: "invalid_url",
                410: "invalid_url",
                429: "rate_limited",
            }.get(response.status_code, "temporarily_unavailable")
            raise CollectionError(outcome, f"HTTP {response.status_code}", response.status_code)
        raise CollectionError("invalid_url", "Redirect limit exceeded")
