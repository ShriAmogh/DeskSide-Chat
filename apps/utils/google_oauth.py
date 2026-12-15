"""Google OAuth 2.0 Authorization Code + PKCE flow and encrypted token lifecycle."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Sequence
from urllib.parse import urlencode
from uuid import UUID

import httpx
import jwt
from pydantic import BaseModel, Field

from apps.utils.config import Settings, get_settings
from apps.utils.crypto import TokenCipher
from apps.utils.db import EAStore
from apps.utils.logging import get_logger
from apps.utils.schemas import OAuthConnectionPublic

logger = get_logger(__name__)

CALENDAR_READONLY_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
CALENDAR_EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
CALENDAR_FULL_SCOPE = "https://www.googleapis.com/auth/calendar"

GOOGLE_OAUTH_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    CALENDAR_READONLY_SCOPE,
    CALENDAR_EVENTS_SCOPE,
    "openid",
    "email",
)

GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_ENDPOINT = "https://www.googleapis.com/oauth2/v3/userinfo"


class GoogleOAuthError(RuntimeError):
    """Raised when Google OAuth exchange, refresh, or connection lookup fails."""


class CalendarScopeError(GoogleOAuthError):
    """Raised when the connected Google OAuth grant lacks required Calendar scopes."""


def has_calendar_scopes(scopes: Sequence[str] | None) -> tuple[bool, bool]:
    """Return (can_read, can_write) booleans for Google Calendar OAuth scopes."""
    scope_set = {s.strip() for s in (scopes or []) if s and s.strip()}
    can_write = CALENDAR_EVENTS_SCOPE in scope_set or CALENDAR_FULL_SCOPE in scope_set
    can_read = can_write or CALENDAR_READONLY_SCOPE in scope_set
    return can_read, can_write


def require_calendar_scopes(
    store: EAStore, principal_id: UUID, *, write: bool = False
) -> list[str]:
    """Verify the principal's Google OAuth grant includes required Calendar scopes."""
    record = store.get_oauth_connection(principal_id, "google")
    if record is None:
        raise GoogleOAuthError(
            f"No Google OAuth connection found for principal {principal_id}"
        )
    can_read, can_write = has_calendar_scopes(record.scopes)
    if (write and not can_write) or (not write and not can_read):
        raise CalendarScopeError(
            "Google Calendar permissions are not granted on this session. "
            "Please sign out and sign back in with Google to grant Calendar access."
        )
    return list(record.scopes)


class GoogleOAuthTokens(BaseModel):
    """Transient in-memory OAuth token bundle (never persisted unencrypted or returned via API)."""

    access_token: str = Field(repr=False)
    refresh_token: str | None = Field(default=None, repr=False)
    expires_at: datetime | None = None
    scopes: list[str] = Field(default_factory=list)
    google_email: str = ""
    display_name: str | None = None


def resolve_google_scopes(
    settings: Settings | None = None,
    scopes: tuple[str, ...] | list[str] | None = None,
) -> list[str]:
    """Return least-privilege Gmail scopes plus openid/email needed for principal login."""
    if scopes is not None:
        raw_list = list(scopes)
    else:
        cfg = settings or get_settings()
        configured = (cfg.google_oauth_scopes or "").replace(",", " ").split()
        raw_list = configured if configured else list(GOOGLE_OAUTH_SCOPES)

    resolved: list[str] = []
    for item in raw_list:
        cleaned = item.strip()
        if cleaned and cleaned not in resolved:
            resolved.append(cleaned)
    for required_identity_scope in ("openid", "email"):
        if required_identity_scope not in resolved:
            resolved.append(required_identity_scope)
    return resolved


def _extract_google_oauth_error(resp: httpx.Response) -> str:
    """Extract safe OAuth error/error_description from Google token response."""
    try:
        data = resp.json()
        err = data.get("error")
        desc = data.get("error_description")
        parts = [str(p) for p in (err, desc) if p]
        if parts:
            return ": ".join(parts)
    except Exception:
        pass
    return f"HTTP {resp.status_code}"


def build_google_auth_url(
    state: str,
    code_challenge: str,
    settings: Settings | None = None,
    scopes: tuple[str, ...] | list[str] | None = None,
) -> str:
    """Construct the Google OAuth 2.0 consent URL with PKCE and least-privilege scopes."""
    cfg = settings or get_settings()
    if not cfg.google_client_id:
        raise GoogleOAuthError("GOOGLE_CLIENT_ID is not configured")

    effective_scopes = resolve_google_scopes(settings=cfg, scopes=scopes)
    params = {
        "client_id": cfg.google_client_id,
        "redirect_uri": cfg.google_redirect_uri,
        "response_type": "code",
        "scope": " ".join(effective_scopes),
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}"


def _parse_id_token_claims(id_token: str | None) -> dict[str, object]:
    if not id_token:
        return {}
    try:
        # id_token came directly from Google's TLS token endpoint over server-to-server POST.
        return jwt.decode(id_token, options={"verify_signature": False})
    except Exception:
        return {}


def _fetch_userinfo(
    access_token: str, client: httpx.Client
) -> dict[str, object]:
    resp = client.get(
        GOOGLE_USERINFO_ENDPOINT,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=15.0,
    )
    if resp.status_code >= 400:
        raise GoogleOAuthError(
            f"Google userinfo request failed with status {resp.status_code}"
        )
    return resp.json()


def exchange_code_for_tokens(
    code: str,
    code_verifier: str,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
) -> GoogleOAuthTokens:
    """Exchange an authorization code + PKCE verifier for Google OAuth tokens and user email."""
    cfg = settings or get_settings()
    if not cfg.google_client_id or not cfg.google_client_secret:
        raise GoogleOAuthError("Google OAuth client credentials are not configured")

    payload = {
        "code": code,
        "client_id": cfg.google_client_id,
        "client_secret": cfg.google_client_secret,
        "redirect_uri": cfg.google_redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        try:
            resp = client.post(GOOGLE_TOKEN_ENDPOINT, data=payload)
        except httpx.HTTPError as exc:
            logger.error("Google token exchange HTTP error", extra={"error_type": type(exc).__name__})
            raise GoogleOAuthError(f"Google token exchange network error ({type(exc).__name__})") from exc
        if resp.status_code >= 400:
            detail = _extract_google_oauth_error(resp)
            logger.error("Google token exchange failed", extra={"oauth_error": detail})
            raise GoogleOAuthError(
                f"Google token exchange failed ({detail})"
            )
        token_data = resp.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise GoogleOAuthError("Google token response missing access_token")

        refresh_token = token_data.get("refresh_token")
        expires_in = int(token_data.get("expires_in", 3600))
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)

        raw_scope = str(token_data.get("scope", ""))
        scopes = raw_scope.split() if raw_scope else list(GOOGLE_OAUTH_SCOPES)

        claims = _parse_id_token_claims(token_data.get("id_token"))
        google_email = str(claims.get("email", "")).strip().lower()
        display_name = claims.get("name")
        if not google_email:
            userinfo = _fetch_userinfo(access_token, client)
            google_email = str(userinfo.get("email", "")).strip().lower()
            display_name = display_name or userinfo.get("name")

        if not google_email:
            raise GoogleOAuthError("Unable to determine Google account email")

        return GoogleOAuthTokens(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scopes=scopes,
            google_email=google_email,
            display_name=str(display_name) if display_name else None,
        )
    finally:
        if owns_client:
            client.close()


def refresh_google_access_token(
    refresh_token: str,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
) -> GoogleOAuthTokens:
    """Refresh an expired Google OAuth access token using a decrypted refresh token."""
    cfg = settings or get_settings()
    if not cfg.google_client_id or not cfg.google_client_secret:
        raise GoogleOAuthError("Google OAuth client credentials are not configured")

    payload = {
        "refresh_token": refresh_token,
        "client_id": cfg.google_client_id,
        "client_secret": cfg.google_client_secret,
        "grant_type": "refresh_token",
    }

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=20.0)
    try:
        try:
            resp = client.post(GOOGLE_TOKEN_ENDPOINT, data=payload)
        except httpx.HTTPError as exc:
            logger.error("Google token refresh HTTP error", extra={"error_type": type(exc).__name__})
            raise GoogleOAuthError(f"Google token refresh network error ({type(exc).__name__})") from exc
        if resp.status_code >= 400:
            detail = _extract_google_oauth_error(resp)
            logger.error("Google token refresh failed", extra={"oauth_error": detail})
            raise GoogleOAuthError(
                f"Google token refresh failed ({detail})"
            )
        token_data = resp.json()
        access_token = token_data.get("access_token")
        if not access_token:
            raise GoogleOAuthError("Google refresh response missing access_token")

        expires_in = int(token_data.get("expires_in", 3600))
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        raw_scope = str(token_data.get("scope", ""))
        scopes = raw_scope.split() if raw_scope else []

        return GoogleOAuthTokens(
            access_token=access_token,
            refresh_token=token_data.get("refresh_token"),
            expires_at=expires_at,
            scopes=scopes,
        )
    finally:
        if owns_client:
            client.close()


def store_google_oauth_connection(
    store: EAStore,
    principal_id: UUID,
    tokens: GoogleOAuthTokens,
    cipher: TokenCipher | None = None,
) -> OAuthConnectionPublic:
    """Encrypt and store Google OAuth tokens in private.oauth_connections."""
    token_cipher = cipher or TokenCipher()
    existing = store.get_oauth_connection(principal_id, "google")

    encrypted_access = token_cipher.encrypt(tokens.access_token)
    if tokens.refresh_token:
        encrypted_refresh = token_cipher.encrypt(tokens.refresh_token)
    elif existing is not None:
        encrypted_refresh = existing.encrypted_refresh_token
    else:
        raise GoogleOAuthError(
            "Google did not return a refresh_token and no existing refresh token is stored"
        )

    record = store.upsert_oauth_connection(
        principal_id=principal_id,
        provider="google",
        google_email=tokens.google_email,
        scopes=tokens.scopes or list(GOOGLE_OAUTH_SCOPES),
        encrypted_access_token=encrypted_access,
        encrypted_refresh_token=encrypted_refresh,
        token_expires_at=tokens.expires_at,
        gmail_history_id=existing.gmail_history_id if existing else None,
    )
    logger.info(
        "Stored encrypted Google OAuth connection",
        extra={"principal_id": str(principal_id), "scopes_count": len(record.scopes)},
    )
    return record.to_public()


def get_valid_access_token(
    store: EAStore,
    principal_id: UUID,
    settings: Settings | None = None,
    cipher: TokenCipher | None = None,
    http_client: httpx.Client | None = None,
) -> str:
    """Return a valid decrypted Google access token, refreshing it if expired or expiring soon."""
    record = store.get_oauth_connection(principal_id, "google")
    if record is None:
        raise GoogleOAuthError(
            f"No Google OAuth connection found for principal {principal_id}"
        )

    token_cipher = cipher or TokenCipher(
        key=(settings.token_encryption_key if settings else None)
    )
    now = datetime.now(timezone.utc)
    if record.token_expires_at is None or record.token_expires_at > now + timedelta(seconds=60):
        return token_cipher.decrypt(record.encrypted_access_token)

    refresh_token = token_cipher.decrypt(record.encrypted_refresh_token)
    refreshed = refresh_google_access_token(
        refresh_token=refresh_token,
        settings=settings,
        http_client=http_client,
    )
    new_enc_access = token_cipher.encrypt(refreshed.access_token)
    new_enc_refresh = (
        token_cipher.encrypt(refreshed.refresh_token)
        if refreshed.refresh_token
        else None
    )
    store.update_oauth_tokens(
        principal_id=principal_id,
        provider="google",
        encrypted_access_token=new_enc_access,
        token_expires_at=refreshed.expires_at,
        encrypted_refresh_token=new_enc_refresh,
    )
    logger.info(
        "Refreshed Google OAuth access token",
        extra={"principal_id": str(principal_id)},
    )
    return refreshed.access_token
