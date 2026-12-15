"""FastAPI dependency injection helpers for store, principal session, and clients."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, HTTPException, Request, status

from apps.utils.auth import AuthError, verify_session_token
from apps.utils.calendar_client import CalendarClientProtocol
from apps.utils.config import Settings, get_settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClientProtocol
from apps.utils.schemas import Principal


def get_app_settings(request: Request) -> Settings:
    """Return active Settings bound to app.state or cached environment settings."""
    app_settings = getattr(request.app.state, "settings", None)
    return app_settings if isinstance(app_settings, Settings) else get_settings()


def get_store(request: Request) -> EAStore:
    """Return the active EAStore repository bound to app.state."""
    store = getattr(request.app.state, "store", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database store is not initialized",
        )
    return store


def get_gmail_client_override(request: Request) -> GmailClientProtocol | None:
    """Return optional injected GmailClient (used by tests via app.state or overrides)."""
    return getattr(request.app.state, "gmail_client", None)


def get_calendar_client_override(request: Request) -> CalendarClientProtocol | None:
    """Return optional injected CalendarClient (used by tests via app.state or overrides)."""
    return getattr(request.app.state, "calendar_client", None)


def get_gemini_client_override(request: Request) -> Any | None:
    """Return optional injected Gemini client (used by tests via app.state or overrides)."""
    return getattr(request.app.state, "gemini_client", None)


def get_current_principal(
    request: Request,
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
) -> Principal:
    """Verify HTTP-only `ea_session` cookie and return the authenticated Principal."""
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    try:
        session = verify_session_token(token, secret=settings.app_session_secret)
    except AuthError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    principal = store.get_principal(session.principal_id)
    if principal is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Principal session not found",
        )
    return principal
