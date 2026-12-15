"""Application configuration loaded from environment variables and `.env`."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_SECRET_FIELD_NAMES = frozenset(
    {
        "gemini_key",
        "database_url",
        "supabase_publishable_key",
        "google_client_secret",
        "app_session_secret",
        "token_encryption_key",
    }
)


class Settings(BaseSettings):
    """Typed application settings loaded from `.env` without exposing secret values."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        populate_by_name=True,
    )

    gemini_key: str = Field(default="", repr=False)
    gemini_model: str = Field(default="gemini-2.5-flash")

    database_url: str = Field(default="", repr=False)
    supabase_url: str = Field(default="")
    supabase_publishable_key: str = Field(default="", repr=False)

    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="", repr=False)
    google_redirect_uri: str = Field(
        default="http://localhost:8000/api/v1/auth/google/callback",
        validation_alias=AliasChoices("google_redirect_uri", "google_direct_id"),
    )
    google_oauth_scopes: str = Field(default="")

    frontend_url: str = Field(default="http://localhost:3000")

    app_session_secret: str = Field(
        default="dev-insecure-session-secret-change-me",
        repr=False,
        validation_alias=AliasChoices(
            "app_session_secret", "oauth_state_signing_secret"
        ),
    )
    token_encryption_key: str = Field(
        default="",
        repr=False,
        validation_alias=AliasChoices(
            "token_encryption_key", "oauth_token_encryption_key"
        ),
    )

    gmail_poll_interval_seconds: int = Field(default=30, ge=5)
    enable_background_poller: bool = Field(default=True)
    cookie_secure: bool = Field(default=False)
    log_format: str = Field(default="pretty")

    session_cookie_name: str = Field(default="ea_session")
    oauth_state_cookie_name: str = Field(default="ea_oauth_state")
    session_ttl_seconds: int = Field(default=60 * 60 * 24 * 7, ge=60)

    def safe_summary(self) -> dict[str, Any]:
        """Return non-secret configuration values safe for diagnostics."""
        data = self.model_dump()
        for field_name in _SECRET_FIELD_NAMES:
            if field_name in data:
                data[field_name] = "***REDACTED***" if data[field_name] else ""
        return data

    def __repr__(self) -> str:
        safe = self.safe_summary()
        pairs = ", ".join(f"{k}={v!r}" for k, v in safe.items())
        return f"Settings({pairs})"

    def __str__(self) -> str:
        return self.__repr__()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear the cached settings instance (primarily for tests)."""
    get_settings.cache_clear()
