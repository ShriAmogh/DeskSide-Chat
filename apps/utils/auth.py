"""Authentication, HMAC-SHA256 HTTP-only session cookies, and OAuth PKCE/state helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from uuid import UUID

from fastapi import Response
from pydantic import ValidationError

from apps.utils.config import Settings, get_settings
from apps.utils.schemas import SessionPayload


class AuthError(Exception):
    """Raised when session or OAuth CSRF state validation fails."""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _hmac_sign(payload_b64: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256
    ).digest()
    return _b64url_encode(digest)


def sign_session_token(
    principal_id: UUID | str,
    email: str,
    secret: str | None = None,
    ttl_seconds: int | None = None,
) -> str:
    """Create an HMAC-SHA256 signed session token containing principal_id, email, exp."""
    settings = get_settings()
    signing_secret = secret if secret is not None else settings.app_session_secret
    if not signing_secret:
        raise AuthError("APP_SESSION_SECRET is not configured")

    ttl = ttl_seconds if ttl_seconds is not None else settings.session_ttl_seconds
    payload = {
        "principal_id": str(principal_id),
        "email": email.strip().lower(),
        "exp": int(time.time()) + ttl,
    }
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature_b64 = _hmac_sign(payload_b64, signing_secret)
    return f"{payload_b64}.{signature_b64}"


def verify_session_token(token: str, secret: str | None = None) -> SessionPayload:
    """Verify an HMAC-SHA256 signed session token and return its SessionPayload."""
    if not token or "." not in token:
        raise AuthError("Missing or malformed session token")

    parts = token.split(".")
    if len(parts) != 2:
        raise AuthError("Malformed session token structure")

    payload_b64, sig_b64 = parts
    settings = get_settings()
    signing_secret = secret if secret is not None else settings.app_session_secret
    if not signing_secret:
        raise AuthError("APP_SESSION_SECRET is not configured")

    expected_sig = _hmac_sign(payload_b64, signing_secret)
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise AuthError("Invalid session token signature")

    try:
        raw_json = _b64url_decode(payload_b64).decode("utf-8")
        data = json.loads(raw_json)
        session = SessionPayload.model_validate(data)
    except (ValueError, UnicodeDecodeError, ValidationError) as exc:
        raise AuthError("Corrupt session token payload") from exc

    if session.exp < int(time.time()):
        raise AuthError("Session token has expired")

    return session


def set_session_cookie(
    response: Response, token: str, settings: Settings | None = None
) -> None:
    """Attach HTTP-only signed session cookie to FastAPI response."""
    cfg = settings or get_settings()
    response.set_cookie(
        key=cfg.session_cookie_name,
        value=token,
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
        max_age=cfg.session_ttl_seconds,
        path="/",
    )


def clear_session_cookie(
    response: Response, settings: Settings | None = None
) -> None:
    """Remove HTTP-only session cookie from browser."""
    cfg = settings or get_settings()
    response.delete_cookie(
        key=cfg.session_cookie_name,
        path="/",
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
    )


def generate_pkce_pair() -> tuple[str, str]:
    """Generate (code_verifier, S256 code_challenge) for OAuth 2.0 PKCE."""
    verifier = _b64url_encode(secrets.token_bytes(48))
    challenge_digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = _b64url_encode(challenge_digest)
    return verifier, challenge


def generate_oauth_state_nonce() -> str:
    """Generate a cryptographically random CSRF state value."""
    return secrets.token_urlsafe(32)


def sign_oauth_state(
    state_nonce: str,
    code_verifier: str,
    secret: str | None = None,
    ttl_seconds: int = 600,
) -> str:
    """Sign transient OAuth CSRF state and PKCE verifier for HTTP-only cookie storage."""
    cfg = get_settings()
    signing_secret = secret if secret is not None else cfg.app_session_secret
    payload = {
        "state": state_nonce,
        "code_verifier": code_verifier,
        "exp": int(time.time()) + ttl_seconds,
    }
    payload_b64 = _b64url_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    sig_b64 = _hmac_sign(payload_b64, signing_secret)
    return f"{payload_b64}.{sig_b64}"


def verify_oauth_state(
    state_cookie_value: str, returned_state: str, secret: str | None = None
) -> str:
    """Verify signed OAuth state cookie against callback state parameter, returning code_verifier."""
    if not state_cookie_value or "." not in state_cookie_value or not returned_state:
        raise AuthError("Missing OAuth state")

    parts = state_cookie_value.split(".")
    if len(parts) != 2:
        raise AuthError("Malformed OAuth state cookie")

    payload_b64, sig_b64 = parts
    cfg = get_settings()
    signing_secret = secret if secret is not None else cfg.app_session_secret
    expected_sig = _hmac_sign(payload_b64, signing_secret)
    if not hmac.compare_digest(sig_b64, expected_sig):
        raise AuthError("Invalid OAuth state signature")

    try:
        data = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AuthError("Corrupt OAuth state payload") from exc

    if int(data.get("exp", 0)) < int(time.time()):
        raise AuthError("OAuth state has expired")

    stored_state = str(data.get("state", ""))
    if not stored_state or not hmac.compare_digest(stored_state, returned_state):
        raise AuthError("OAuth CSRF state mismatch")

    verifier = str(data.get("code_verifier", ""))
    if not verifier:
        raise AuthError("Missing PKCE code_verifier in OAuth state")
    return verifier


def set_oauth_state_cookie(
    response: Response, signed_state: str, settings: Settings | None = None
) -> None:
    """Store signed OAuth CSRF state + PKCE verifier in an HTTP-only cookie."""
    cfg = settings or get_settings()
    response.set_cookie(
        key=cfg.oauth_state_cookie_name,
        value=signed_state,
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
        max_age=600,
        path="/",
    )


def clear_oauth_state_cookie(
    response: Response, settings: Settings | None = None
) -> None:
    """Clear the transient OAuth state cookie after callback processing."""
    cfg = settings or get_settings()
    response.delete_cookie(
        key=cfg.oauth_state_cookie_name,
        path="/",
        httponly=True,
        secure=cfg.cookie_secure,
        samesite="lax",
    )
