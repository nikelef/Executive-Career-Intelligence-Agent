import base64
import imaplib
import re
import ssl
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup
from pydantic import SecretStr, ValidationError

from app.config import Settings
from app.linkedin_alerts import linkedin_postings
from collectors.base_collector import Posting, date_value
from collectors.parsing import structured

MAX_MESSAGE = 3 * 1024 * 1024
YAHOO_ALERT_FOLDER = "LinkedIn Jobs"


def yahoo_alerts(settings: Settings, address: str, app_password: str) -> list[bytes]:
    """One explicit, read-only import. Never save the form credentials in Settings."""
    address = address.strip()
    if settings.environment != "local":
        raise ValueError("Yahoo imports are available only in the local dashboard.")
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+@yahoo\.com", address, re.I):
        raise ValueError("Enter your full yahoo.com email address.")
    password = app_password.replace(" ", "")
    if not password or not password.isascii() or not password.isprintable():
        raise ValueError("Enter a Yahoo app password.")
    temporary = settings.model_copy(
        update={
            "imap_host": "imap.mail.yahoo.com",
            "imap_user": address,
            "imap_password": SecretStr(password),
        }
    )
    try:
        return authorized_mail(temporary, "imap", YAHOO_ALERT_FOLDER, 10)
    except (imaplib.IMAP4.error, OSError, ValueError) as exc:
        raise ValueError(
            "Could not read LinkedIn Jobs. Check your Yahoo app password and folder name, or paste the alert instead."
        ) from exc


def parse_email(raw: bytes, *, linkedin_only: bool = False) -> list[Posting]:
    if len(raw) > MAX_MESSAGE:
        raise ValueError("Message exceeds the 3 MiB import limit")
    message = BytesParser(policy=policy.default).parsebytes(raw)
    date_header = message.get("Date")
    try:
        published = (
            date_value(parsedate_to_datetime(str(date_header)).isoformat()) if date_header else None
        )
    except (ValueError, TypeError):
        published = None
    html = message.get_body(preferencelist=("html",))
    text = message.get_body(preferencelist=("plain",))
    body = html.get_content() if html else ""
    plain = text.get_content() if text else ""
    if (
        linkedin_only
        or re.search(r"@(?:[\w.-]+\.)?linkedin\.com\b", str(message.get("From", "")), re.I)
        or any(re.search(r"linkedin\.com/(?:comm/)?jobs/view/", part, re.I) for part in (body, plain))
    ):
        return linkedin_postings(plain, BeautifulSoup(body, "lxml") if body else None, published)
    postings: dict[str, Posting] = {}
    if html:
        for candidate in structured(body, "https://invalid.invalid/")[0]:
            if urlsplit(candidate.url).hostname != "invalid.invalid":
                postings[candidate.url] = candidate
        soup = BeautifulSoup(body, "lxml")
        for link in soup.select("a[href]"):
            label = " ".join(link.get_text(" ", strip=True).split())
            url = str(link["href"])
            parts = re.split(r"\s+(?:at|@|–|—|\|)\s+", label, maxsplit=2, flags=re.I)
            if len(parts) >= 2 and is_job_url(url):
                try:
                    postings.setdefault(
                        url,
                        Posting(
                            title=parts[0],
                            company=parts[1],
                            location=parts[2] if len(parts) > 2 else None,
                            url=url,
                            evidence={
                                "alert_text": label,
                                "alert_date": published.isoformat() if published else None,
                            },
                        ),
                    )
                except ValidationError:
                    continue
    if text:
        lines = [line.strip() for line in plain.splitlines() if line.strip()]
        for index, line in enumerate(lines[:-1]):
            match = re.match(r"(.+?)\s+(?:at|@|\|)\s+([^|]+)(?:\|\s*(.+))?$", line, re.I)
            if match and is_job_url(lines[index + 1]):
                try:
                    url = lines[index + 1]
                    postings.setdefault(
                        url,
                        Posting(
                            title=match[1].strip(),
                            company=match[2].strip(),
                            location=match[3],
                            url=url,
                            evidence={
                                "alert_text": line,
                                "alert_date": published.isoformat() if published else None,
                            },
                        ),
                    )
                except ValidationError:
                    continue
    return list(postings.values())


def is_job_url(url: str) -> bool:
    parts = urlsplit(url)
    return bool(
        parts.scheme == "https"
        and parts.hostname
        and not parts.username
        and (
            re.search(
                r"/(?:jobs?|viewjob|career|careers|position|vacancies|posting|job-detail)(?:/|$)",
                parts.path,
                re.I,
            )
            or ("indeed." in parts.hostname and "jk=" in parts.query)
        )
    )


def authorized_mail(settings: Settings, provider: str, folder: str, limit: int) -> list[bytes]:
    if not folder or folder.casefold() in {
        "inbox",
        "all",
        "all mail",
        "[gmail]/all mail",
        "mailfolders",
    }:
        raise ValueError("Specify a dedicated job-alert label or folder")
    if not 1 <= limit <= 100:
        raise ValueError("Limit must be between 1 and 100")
    if provider == "imap":
        with imaplib.IMAP4_SSL(
            settings.imap_host, timeout=30, ssl_context=ssl.create_default_context()
        ) as client:
            client.login(settings.imap_user, settings.imap_password.get_secret_value())
            status, _ = client.select(
                '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"', readonly=True
            )
            if status != "OK":
                raise ValueError("Dedicated IMAP folder could not be opened")
            status, ids = client.uid("search", "ALL")
            if status != "OK" or not ids:
                raise ValueError("Dedicated IMAP folder could not be searched")
            results: list[bytes] = []
            for uid in (ids[0] or b"").split()[-limit:]:
                status, parts = client.uid(
                    "fetch", uid.decode("ascii"), f"(BODY.PEEK[]<0.{MAX_MESSAGE + 1}>)"
                )
                if status == "OK":
                    results.extend(
                        item[1]
                        for item in parts
                        if isinstance(item, tuple) and len(item[1]) <= MAX_MESSAGE
                    )
            return results
    if provider not in {"gmail", "graph"}:
        raise ValueError("Unsupported mail provider")
    key = (
        settings.gmail_access_token if provider == "gmail" else settings.graph_access_token
    ).get_secret_value()
    if not key:
        raise ValueError("An authorised OAuth access token is required")
    with httpx.Client(
        headers={"Authorization": f"Bearer {key}"}, timeout=30, trust_env=False, follow_redirects=False
    ) as client:
        if provider == "gmail":
            if not re.fullmatch(r"Label_[A-Za-z0-9_-]+", folder):
                raise ValueError("Use the dedicated Gmail user label ID")
            root = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
            response = client.get(root, params={"labelIds": folder, "maxResults": limit})
            response.raise_for_status()
            messages = []
            for row in response.json().get("messages", []):
                if not re.fullmatch(r"[a-zA-Z0-9]+", row["id"]):
                    continue
                result = client.get(f"{root}/{row['id']}", params={"format": "raw"})
                result.raise_for_status()
                raw = result.json()["raw"]
                if len(raw) <= 4 * (MAX_MESSAGE // 3 + 1):
                    messages.append(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            return messages
        if not re.fullmatch(r"[A-Za-z0-9_=-]+", folder):
            raise ValueError("Use a dedicated Graph folder ID")
        root = "https://graph.microsoft.com/v1.0/me"
        response = client.get(
            f"{root}/mailFolders/{folder}/messages", params={"$top": limit, "$select": "id"}
        )
        response.raise_for_status()
        messages = []
        for row in response.json().get("value", []):
            if not re.fullmatch(r"[A-Za-z0-9_=-]+", row["id"]):
                continue
            with client.stream("GET", f"{root}/messages/{row['id']}/$value") as result:
                result.raise_for_status()
                body = bytearray()
                for part in result.iter_bytes():
                    body.extend(part)
                    if len(body) > MAX_MESSAGE:
                        break
                if len(body) <= MAX_MESSAGE:
                    messages.append(bytes(body))
        return messages
