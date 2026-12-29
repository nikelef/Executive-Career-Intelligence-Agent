from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

from app.config import SourceSpec
from collectors.http import PublicHTTP


def date_value(value: Any) -> datetime | None:
    try:
        if isinstance(value, (int, float)):
            timestamp = value / 1000 if value > 10**11 else value
            return datetime.fromtimestamp(timestamp, UTC).replace(tzinfo=None)
        if value:
            serialized = str(value).strip()
            if serialized.endswith(" UTC"):
                serialized = f"{serialized.removesuffix(' UTC')}+00:00"
            result = datetime.fromisoformat(serialized.replace("Z", "+00:00"))
            if result.tzinfo:
                result = result.astimezone(UTC).replace(tzinfo=None)
            return result
    except (ValueError, OverflowError, OSError):
        return None
    return None


class Posting(BaseModel):
    company: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=500)
    url: str
    application_url: str | None = None
    requisition: str | None = None
    description: str = ""
    location: str | None = None
    country: str | None = None
    arrangement: str | None = None
    employment_type: str | None = None
    published_at: datetime | None = None
    closing_at: datetime | None = None
    salary: dict[str, Any] = {}
    mandatory: list[str] = []
    preferred: list[str] = []
    evidence: dict[str, Any] = {}

    @field_validator("url", "application_url")
    @classmethod
    def valid_link(cls, value: str | None) -> str | None:
        if value:
            parts = urlsplit(value)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
                raise ValueError("Invalid public posting URL")
            return value
        return None


@dataclass
class Collected:
    postings: list[Posting] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    rejected: int = 0
    skipped: int = 0
    unavailable_details: int = 0
    pages: int = 0
    response_status: int | None = None
    partial_reason: str | None = None
    listing_pages: dict[str, int] = field(default_factory=dict)
    advertiser_links: set[tuple[str, str]] = field(default_factory=set)
    retryable: bool = False
    reused_details: int = 0


class Collector(Protocol):
    async def validate(self, client: PublicHTTP, source: SourceSpec) -> Collected: ...

    async def collect(self, client: PublicHTTP, source: SourceSpec) -> Collected: ...

    async def detail(self, client: PublicHTTP, source: SourceSpec, url: str) -> Posting | None: ...
