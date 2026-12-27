import base64
import hashlib
import imaplib
import re
import ssl
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from pathlib import Path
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


def _yahoo_settings(settings: Settings, address: str, app_password: str) -> Settings:
    address = address.strip()
    if settings.environment != "local":
        raise ValueError("Yahoo imports are available only in the local dashboard.")
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+@yahoo\.com", address, re.I):
        raise ValueError("Enter your full yahoo.com email address.")
    password = app_password.replace(" ", "")
    if not password or not password.isascii() or not password.isprintable():
        raise ValueError("Enter a Yahoo app password.")
    return settings.model_copy(
        update={
            "imap_host": "imap.mail.yahoo.com",
            "imap_user": address,
            "imap_password": SecretStr(password),
        }
    )


def yahoo_alerts(settings: Settings, address: str, app_password: str) -> list[bytes]:
    """One explicit, read-only import. Never save the form credentials in Settings."""
    temporary = _yahoo_settings(settings, address, app_password)
    try:
        return authorized_mail(temporary, "imap", YAHOO_ALERT_FOLDER, 10)
    except (imaplib.IMAP4.error, OSError, ValueError) as exc:
        raise ValueError(
            "Could not read LinkedIn Jobs. Check your Yahoo app password and folder name, or paste the alert instead."
        ) from exc


@dataclass
class YahooBatch:
    cursor: dict
    messages: int = 0
    empty_files: int = 0
    skipped: int = 0
    pending: int = 0
    listings: list[Posting] = field(default_factory=list, repr=False)


def yahoo_search_batch(settings: Settings, previous: dict) -> YahooBatch:
    """Read only the dedicated folder. The caller commits the cursor with the matches."""
    if not settings.linkedin_auto_import:
        raise ValueError("Local Yahoo import is disabled")
    path = Path(settings.linkedin_yahoo_password_file)
    if not path.is_absolute() or not path.is_file():
        raise ValueError("Missing Yahoo app password file")
    with path.open("rb") as handle:
        secret = handle.read(513)
    if len(secret) > 512:
        raise ValueError("Invalid Yahoo app password file")
    mailbox = _yahoo_settings(
        settings, settings.linkedin_yahoo_address, secret.decode("utf-8-sig").strip()
    )
    with imaplib.IMAP4_SSL(
        mailbox.imap_host, timeout=20, ssl_context=ssl.create_default_context()
    ) as client:
        client.login(mailbox.imap_user, mailbox.imap_password.get_secret_value())
        status, _ = client.select(f'"{YAHOO_ALERT_FOLDER}"', readonly=True)
        if status != "OK":
            raise ValueError("Dedicated folder unavailable")
        validity = client.response("UIDVALIDITY")[1][0]
        if not validity or not validity.isdigit():
            raise ValueError("Missing mailbox identity")
        folder = hashlib.sha256(mailbox.imap_user.casefold().encode() + b":" + validity).hexdigest()
        last = previous["uid"] if previous.get("folder") == folder else 0
        # A server may return the highest UID even for a range starting beyond
        # the end. Always check the numeric boundary again on the client.
        status, data = client.uid("search", "UID", f"{last + 1}:*")
        if status != "OK" or not data or data[0] is None:
            raise ValueError("Mailbox search failed")
        uids = sorted({int(uid) for uid in data[0].split() if int(uid) > last})
        # Bound the initial backfill. Later bursts drain oldest-first without gaps.
        if previous.get("folder") != folder:
            uids = uids[-100:]
        batch = YahooBatch({"folder": folder, "uid": last}, pending=max(0, len(uids) - 100))
        for offset in range(0, min(len(uids), 100), 10):
            group = uids[offset : offset + 10]
            status, parts = client.uid(
                "fetch", ",".join(map(str, group)), f"(UID BODY.PEEK[]<0.{MAX_MESSAGE + 1}>)"
            )
            messages = [part[1] for part in parts if isinstance(part, tuple)]
            if status != "OK" or len(messages) != len(group):
                raise ValueError("Incomplete mailbox response")
            for raw in messages:
                batch.messages += 1
                try:
                    jobs = parse_email(raw, linkedin_only=True)
                except (ValueError, LookupError, TypeError, RecursionError):
                    batch.skipped += 1
                    continue
                batch.listings.extend(jobs)
                batch.empty_files += int(not jobs)
            batch.cursor["uid"] = group[-1]
        return batch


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
