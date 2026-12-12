"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    app_env: str
    database_path: str
    llm_provider: str
    llm_api_key: str
    llm_model: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    default_employee_capacity: int
    notification_cooldown_hours: int

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key.strip()) and self.llm_provider.lower() not in ("", "none", "demo")

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host.strip() and self.smtp_from.strip())


def get_settings() -> Settings:
    db_path = os.getenv("DATABASE_PATH", str(BASE_DIR / "data" / "vega_ops.db"))
    return Settings(
        app_env=os.getenv("APP_ENV", "development"),
        database_path=db_path,
        llm_provider=os.getenv("LLM_PROVIDER", "none").strip().lower(),
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
        smtp_host=os.getenv("SMTP_HOST", "").strip(),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_user=os.getenv("SMTP_USER", "").strip(),
        smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
        smtp_from=os.getenv("SMTP_FROM", "").strip(),
        default_employee_capacity=int(os.getenv("DEFAULT_EMPLOYEE_CAPACITY", "5")),
        notification_cooldown_hours=int(os.getenv("NOTIFICATION_COOLDOWN_HOURS", "12")),
    )


def utc_now() -> datetime:
    """Return current UTC datetime without tzinfo for consistent ISO storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return utc_now().isoformat()


def parse_dt(value: str | datetime | None) -> datetime | None:
    """Parse ISO date/datetime strings into naive UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None, microsecond=0)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1]
    if len(text) == 10:
        # Date only YYYY-MM-DD -> treat due dates as end of day or start of day?
        # Using 18:00:00 for date-only strings keeps same-day tasks unambiguous.
        return datetime.fromisoformat(f"{text}T18:00:00")
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt.replace(microsecond=0)
