"""Parse vacancy sections embedded in Greek news and startup directories."""

from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from app.registry import normalize
from collectors.base_collector import Posting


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
