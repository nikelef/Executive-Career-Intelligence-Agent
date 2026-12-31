from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"
VACANCY_SCOPE_HEADER = "X-ECIA-Vacancy-Scope"
RECENT_VACANCY_DAYS = 3
REFRESH_SECONDS = 5 * 60
UNDATED_WINDOW_DAYS = 3


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ECIA_", env_file=ROOT / ".env", extra="ignore")

    database_url: str = "sqlite:///data/ecia.db"
    environment: str = "local"
    auth_token: SecretStr = SecretStr("")
    timezone: str = "Europe/Athens"
    http_concurrency: int = Field(20, ge=1, le=100)
    domain_concurrency: int = Field(2, ge=1, le=10)
    http_timeout: float = Field(30, gt=0, le=120)
    http_retries: int = Field(3, ge=1, le=6)
    allow_cloud_profile: bool = False
    ai_routes: dict[str, dict[str, str]] = {}
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    compatible_api_key: SecretStr = SecretStr("")
    compatible_base_url: str = ""
    ollama_base_url: str = "http://127.0.0.1:11434"
    local_evidence_model: str = ""
    local_profile_review: bool = False
    local_review_days: int = Field(RECENT_VACANCY_DAYS, ge=3, le=30)
    local_evidence_limit: int = Field(30, ge=1, le=60)
    local_discovery: bool = False
    local_discovery_limit: int = Field(8, ge=1, le=30)
    notification_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    notification_from: str = ""
    notification_to: str = ""
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    gmail_access_token: SecretStr = SecretStr("")
    graph_access_token: SecretStr = SecretStr("")
    imap_host: str = ""
    imap_user: str = ""
    imap_password: SecretStr = SecretStr("")
    linkedin_yahoo_address: str = Field("", repr=False)
    linkedin_yahoo_password_file: str = Field("", repr=False)

    @property
    def linkedin_auto_import(self) -> bool:
        return self.environment == "local" and bool(
            self.linkedin_yahoo_address and self.linkedin_yahoo_password_file
        )

    @property
    def profile_review_model(self) -> str:
        if self.environment != "local" or not self.local_profile_review:
            return ""
        return self.local_evidence_model.strip()

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        ZoneInfo(value)
        return value


class SourceSpec(BaseModel):
    source_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=160)
    name: str = Field(min_length=1, max_length=200)
    category: str = "discovery"
    sub_category: str = ""
    sector: str = "general"
    base_url: str | None = None
    career_url: str | None = None
    collection_method: str = "manual"
    adapter: str = "manual"
    priority: int = Field(50, ge=0, le=100)
    enabled: bool = False
    country: str | None = None
    language: str | None = None
    schedule: str = "international_remote"
    rate_limit: float = Field(1, gt=0, le=10)
    max_concurrency: int = Field(2, ge=1, le=10)
    requires_authentication: bool = False
    requires_subscription: bool = False
    access_policy: str = "pending"
    allowed_hosts: list[str] = []
    verification_status: str = "unverified"
    notes: str = ""
    options: dict[str, Any] = {}

    @field_validator("career_url", "base_url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is not None:
            from urllib.parse import urlsplit

            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
                raise ValueError("An HTTP(S) URL without credentials is required")
        return value


def load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


@cache
def careernet_accounts() -> dict:
    return load_yaml(CONFIG / "sources.yaml")["careernet_accounts"]
