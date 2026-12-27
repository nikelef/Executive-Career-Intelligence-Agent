"""Extract job cards from supplied LinkedIn alert emails. No network access."""

import re
from datetime import datetime, timedelta
from itertools import chain, islice
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from app.config import UNDATED_WINDOW_DAYS
from app.db import utcnow
from collectors.base_collector import Posting

_HOST = re.compile(r"(?:(?:www|[a-z]{2})\.)?linkedin\.com", re.ASCII | re.I)
_PATH = re.compile(r"/(?:comm/)?jobs/view/(?:[^/]+-)?([1-9][0-9]{0,18})/?")
_URL = re.compile(r"https://[^\s<>]+", re.I)
_IGNORE = re.compile(
    r"^(?:view (?:job|position)|see (?:job|details)|apply(?: now)?|easy apply|promoted|"
    r"actively (?:recruiting|hiring)|be an early applicant|hiring now|προβολή θέσης(?: εργασίας)?|"
    r"\d+ connections? work here|early applicant|your profile matches this job|"
    r"\d+ (?:minute|hour|day|week)s? ago|(?:on[- ]?site|remote|hybrid))[:.! ]*$",
    re.I,
)
_SEPARATOR = re.compile(r"\s+(?:[·•|]|–|—)\s+")
_UNSAFE = re.compile(r"[<>@\x00-\x1f\u202a-\u202e\u2066-\u2069]|https?://|www\.", re.I)
_CLOSED = re.compile(
    r"(?:(?:this (?:job|position) is )?(?:no longer|not) accepting (?:new )?applications|"
    r"applications (?:are )?closed|(?:this )?(?:job|position) (?:has expired|is closed|has been filled)|"
    r"δεν (?:γίνονται (?:πλέον )?δεκτές|δέχεται(?: πλέον)?) αιτήσεις|οι αιτήσεις έκλεισαν)[.!]?",
    re.I,
)
_AGE = re.compile(
    r"(?:(?:re)?posted )?(\d{1,5}|a|an|one) (hour|day|week|month|year)s? ago[.]?|"
    r"πριν (?:από )?(\d{1,5}|ένα|μία|μια) (ώρ|ημέρ|εβδομάδ|μήν|χρόν)\w*[.]?",
    re.I,
)


def _card_metadata(part: str, evidence: dict, sent: datetime | None) -> bool:
    """Keep availability hints separate from publication and verification evidence."""
    if _CLOSED.fullmatch(part):
        evidence["applications_closed"] = True
        return True
    age = _AGE.fullmatch(part)
    if not age:
        return False
    number, unit = age.group(1, 2) if age[1] else age.group(3, 4)
    count = int(number) if number.isdecimal() else 1
    window = 24 * UNDATED_WINDOW_DAYS
    hours = {"hour": 1, "ώρ": 1, "day": 24, "ημέρ": 24}.get(unit.lower(), window)
    # A relative age can shorten the display window, never establish a posting date.
    now = utcnow()
    elapsed = timedelta(hours=min(count * hours, window))
    start = min(sent or now, now)
    if start >= datetime.min + elapsed:
        window_start = (start - elapsed).isoformat()
        evidence["window_start"] = min(evidence.get("window_start", window_start), window_start)
    return True


def job_id(url: str) -> str | None:
    """Only direct HTTPS job identifiers. Never retain tokens, slugs or redirect parameters."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or not _HOST.fullmatch(parts.netloc):
        return None
    match = _PATH.fullmatch(parts.path)
    return match[1] if match else None


def _card(lines: list[str], identifier: str, sent: datetime | None) -> Posting | None:
    fields: list[str] = []
    evidence = {"provider": "linkedin", "alert_date": sent.isoformat() if sent else None}
    for raw in lines:
        line = " ".join(raw.split()).strip(" |·•")
        if not line:
            continue
        # Both separate rows and "company · city, region, country" occur in alerts.
        pieces = [p for p in _SEPARATOR.split(line) if not _card_metadata(p, evidence, sent)]
        if len(fields) >= 3 or not pieces:
            continue
        if (
            not fields
            and len(pieces) == 2
            and re.search(r"\s+[–—]\s+", line)
            and not re.search(r"\s+(?:at|@)\s+", pieces[0], re.I)
        ):
            # A dash in a standalone title often introduces a specialization.
            pieces = [line]
        if len(pieces) == 2 and not fields:
            pieces = [*re.split(r"\s+(?:at|@)\s+", pieces[0], maxsplit=1, flags=re.I), pieces[1]]
        for part in pieces:
            if part and not _IGNORE.fullmatch(part) and (not fields or fields[-1] != part):
                fields.append(part)
    if len(fields) != 3 or any(len(f) > 250 or _UNSAFE.search(f) for f in fields):
        return None
    title, company, location = fields
    if not all(any(ch.isalnum() for ch in f) for f in fields):
        return None
    return Posting(
        title=title,
        company=company,
        location=location,
        url=f"https://www.linkedin.com/jobs/view/{identifier}",
        requisition=f"linkedin:{identifier}",
        evidence=evidence,
    )


def _html_cards(soup: BeautifulSoup, sent: datetime | None):
    for tag in soup.select("script,style,head,template"):
        tag.decompose()
    for link in soup.select("a[href]"):
        identifier = job_id(str(link["href"]))
        label = " ".join(link.stripped_strings)
        if not identifier or not label or _IGNORE.fullmatch(label):
            continue
        # A linked title can have sibling rows for the employer and location. Stop
        # at the card boundary rather than borrowing data from an adjacent job.
        candidate = None
        for parent in (link, *islice(link.parents, 7)):
            if not isinstance(parent, Tag):
                break
            lines = list(islice(parent.stripped_strings, 18))
            anchors = parent.find_all("a", href=True, limit=12)
            if (
                len(lines) == 18
                or len(anchors) == 12
                or any(other != identifier for a in anchors if (other := job_id(str(a["href"]))))
            ):
                break
            if not lines or not label.startswith(lines[0]):
                continue
            if card := _card(lines, identifier, sent):
                # Status text can be a sibling of the anchor wrapping the whole card.
                candidate = card
                if parent is not link:
                    break
        if candidate:
            yield candidate


def _text_cards(text: str, sent: datetime | None):
    # The plain-text email puts a link after each job. Reset at every URL,
    # including non-job links, so one listing cannot supply another's location.
    block: list[str] = []
    for line in text.splitlines():
        if match := _URL.search(line):
            if identifier := job_id(match[0]):
                for start in range(len(block) - 1, -1, -1):
                    if card := _card(block[start:], identifier, sent):
                        yield card
                        break
            block.clear()
        elif line.strip():
            block.append(line.strip())
            block = block[-10:]


def linkedin_postings(
    text: str, soup: BeautifulSoup | None = None, sent: datetime | None = None
) -> list[Posting]:
    jobs: dict[str, Posting] = {}
    html_cards = _html_cards(soup, sent) if soup is not None else ()
    for job in chain(html_cards, _text_cards(text, sent)):
        existing = jobs.setdefault(job.url, job)
        # A multipart alert can include availability in only one representation.
        if job.evidence.get("applications_closed"):
            existing.evidence["applications_closed"] = True
        if start := job.evidence.get("window_start"):
            existing.evidence["window_start"] = min(existing.evidence.get("window_start", start), start)
        if len(jobs) > 100:
            raise ValueError("Too many LinkedIn cards in a single alert")
    return list(jobs.values())
