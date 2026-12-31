"""Parse vacancy sections embedded in Greek news and startup directories."""

import json
import re
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.registry import normalize
from collectors.base_collector import Posting


def confirm_shore_notice(scope: Tag, source_id: str) -> None:
    """Only accept the reviewed empty state. A new card or changed status needs review."""
    if source_id == "eurobulk-gr":
        board = scope.select_one(":scope > section#slider")
        notice = board.select_one(".slider-caption strong") if board else None
        # The spelling is the employer's. The one email link is a general CV invitation.
        if (
            board
            and notice
            and [node.name for node in scope.find_all(recursive=False)]
            == ["header", "section", "footer"]
            and normalize(board.get_text(" ", strip=True)).startswith("careers on shore eurobulk ltd ")
            and len(list(board.stripped_strings)) == 7
            and list(notice.stripped_strings)[-1:] == ["CURRENTLY NO ANY OPEN POSSITIONS."]
            and len(board.select('a[href="/cdn-cgi/l/email-protection"]')) == 1
            and len(board.select("a, button, iframe, form, article, object")) == 1
        ):
            return
    elif source_id == "poseidon-marine-gr":
        sections = scope.select("section.elementor-top-section")
        if (
            len(sections) == 6
            and normalize(sections[0].get_text(" ", strip=True)).startswith("career ")
            and normalize(sections[1].get_text(" ", strip=True)) == "we are currently looking for"
            and normalize(sections[-1].get_text(" ", strip=True)).startswith("interest form ")
            and len(scope.select("section.elementor-top-section h2")) == 4
        ):
            for card in sections[2:-1]:
                titles = card.select("h2")
                states = card.select("a.elementor-button:not([href]) .btn-txt")
                if (
                    len(titles) != 1
                    or not titles[0].get_text(strip=True)
                    or card.select_one("a[href], button, iframe, form, article, object")
                    or len(states) != 1
                    or states[0].get_text(strip=True) != "Closed"
                    or list(card.stripped_strings)[-1:] != ["Closed"]
                ):
                    break
            else:
                return
    raise ValueError("Shore vacancy notice changed. Check for new positions before reporting zero")


def _panel_text(value):
    if isinstance(value, str):
        if not value.startswith("$"):
            yield value
    elif isinstance(value, list):
        for item in value[3:] if value[:1] == ["$"] else value:
            yield from _panel_text(item)
    elif isinstance(value, dict):
        yield from _panel_text(value.get("children"))


def plastika_positions(soup: BeautifulSoup, base: str) -> list[Posting]:
    """Match visible job headings to descriptions embedded in the same public page."""
    titles = [
        node.get_text(" ", strip=True)
        for node in soup.select(
            'section[data-section-id="sec-careers-positions"] h3 button > span:first-child'
        )
    ]
    if not titles or len(set(titles)) != len(titles):
        raise ValueError("Missing or repeated position headings")
    # Decode JSON arguments only. Never run page code or follow form actions.
    parts = []
    for script in soup.select("script"):
        raw = script.get_text().strip().removesuffix(";")
        if raw.startswith("self.__next_f.push(") and raw.endswith(")"):
            chunk = json.loads(raw.removeprefix("self.__next_f.push(")[:-1])
            if (
                isinstance(chunk, list)
                and len(chunk) == 2
                and chunk[0] == 1
                and isinstance(chunk[1], str)
            ):
                parts.append(chunk[1])
    stream = "".join(parts)
    decoder = json.JSONDecoder()
    jobs = []
    pattern = r'\{"id":"[\w-]{1,90}","title":"[^"]{1,500}","body":"\$undefined","expandedContent":'
    for found in re.finditer(pattern, stream):
        card, _ = decoder.raw_decode(stream, found.start())
        title = card["title"]
        if title not in titles:
            continue
        if (card.get("apply") or {}).get("position") != title:
            raise ValueError("Application position disagrees with heading")
        content = card["expandedContent"]
        if isinstance(content, str) and re.fullmatch(r"\$L[0-9a-f]+", content):
            key = f"\n{content[2:]}:"
            if stream.count(key) != 1:
                raise ValueError("Missing or ambiguous job description")
            content, _ = decoder.raw_decode(stream, stream.index(key) + len(key))
        description = " ".join(" ".join(_panel_text(content)).split())
        if not description:
            raise ValueError("Empty position description")
        # A statement about headquarters alone cannot establish the worksite.
        location = re.search(
            rf"{re.escape(title)}\s+based in (Heraklion(?: or Messara area)?)\b", description, re.I
        )
        jobs.append(
            Posting(
                title=title,
                company="Plastika Kritis",
                description=description,
                location=location[1] if location else None,
                url=f"{base}#:~:text={quote(title, safe='').replace('-', '%2D')}",
                evidence={"listing_url": base, "position": title},
            )
        )
    if sorted(job.title for job in jobs) != sorted(titles):
        raise ValueError("Position descriptions disagree with the published headings")
    return jobs


def stasy_notices(scope: Tag, base: str) -> list[Posting]:
    cards = scope.select("article")
    if not cards:
        raise ValueError("Missing STASY announcement cards")
    notices = []
    # The slider contains years of general news. Review the most recent 30 announcements.
    for card in cards[:30]:
        heading = card.select_one("h5.entry-title .light")
        link = card.select_one("a.gem-slider-blog-link[href]")
        if not heading or not link or not (title := heading.get_text(" ", strip=True)):
            raise ValueError("Incomplete STASY announcement")
        label = normalize(title.lstrip("\ufeff"))
        if not (
            (label.startswith("αγγελια πληρωσησ θεσεων προσωπικου ") and "για τη θεση " in label)
            or (label.startswith("προκηρυξη για την καλυψη ") and "θεσησ " in label)
        ):
            continue
        url = urljoin(base, str(link["href"]))
        if urlsplit(url).netloc != urlsplit(base).netloc or urlsplit(url).scheme != "https":
            raise ValueError("Unreviewed STASY announcement destination")
        notices.append(
            Posting(company="STASY", title=title, url=url, evidence={"text": title, "listing_url": base})
        )
    if not notices:
        raise ValueError("No matching STASY hiring notices to verify")
    return notices


def read_odes_role(soup: BeautifulSoup, posting: Posting) -> None:
    sections = soup.select('.elementor-widget-text-editor:has(a[href^="https://oodes.space/job?role="])')
    if len(sections) != 1:
        raise ValueError("Missing ODES job description")
    section = sections[0]
    paragraphs = [p.get_text(" ", strip=True) for p in section.select("p")]
    if (
        len(paragraphs) < 6
        or paragraphs[0].split(",", 1)[0].strip() != posting.title
        or paragraphs[4] != "About ODES"
        or not paragraphs[2].startswith("Location: ")
    ):
        raise ValueError("Unverified ODES role or employer")
    posting.title = paragraphs[0]
    posting.description = section.get_text(" ", strip=True)
    posting.location = paragraphs[2].removeprefix("Location: ").strip()
    if posting.location == "Remote · Athens lab":
        posting.country = "GR"
