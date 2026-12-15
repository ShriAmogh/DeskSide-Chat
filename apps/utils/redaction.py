"""Sensitive text and mapping redaction utilities used across logging and guardrails."""

from __future__ import annotations

import re
from typing import Any

_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9\-._~+/]+=*")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*")
_GOOGLE_TOKEN_RE = re.compile(r"\b(?:ya29\.[A-Za-z0-9._\-]{10,}|1//[A-Za-z0-9._\-]{10,})")
_API_KEY_RE = re.compile(
    r"\b(?:AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,})\b"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b("
    r"access_token|refresh_token|encrypted_access_token|encrypted_refresh_token|"
    r"client_secret|app_session_secret|token_encryption_key|gemini_key|"
    r"database_url|password|passcode|api_key|authorization|ea_session|id_token"
    r")\s*([:=])\s*(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD_OR_ACCOUNT_RE = re.compile(r"\b(?:\d[ -]?){12,19}\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")
_OTP_RE = re.compile(
    r"(?i)\b(otp|pin|verification code|security code|passcode)\s*(?:is|:|=)?\s*(\d{4,8})\b"
)
_EMAIL_BODY_KV_RE = re.compile(
    r"(?i)\b(body|raw_body|email_body|text_body|html_body|draft_body)\s*([:=])\s*(?:\"[^\"]*\"|'[^']*'|.+)"
)

_SECRET_KEY_FRAGMENTS = (
    "token",
    "secret",
    "password",
    "passcode",
    "authorization",
    "cookie",
    "api_key",
    "gemini_key",
    "database_url",
    "dsn",
    "credential",
    "private_key",
    "ea_session",
)

_BODY_KEY_EXACT_OR_SUFFIX = (
    "body",
    "raw_body",
    "email_body",
    "text_body",
    "html_body",
    "draft_body",
    "raw_email",
    "raw_message",
    "full_body",
)

_PRESERVED_KEYS = frozenset({"correlation_id", "principal_id", "request_id"})


def redact_sensitive_text(text: str | None, max_length: int | None = 240) -> str:
    """Scrub tokens, secrets, card/bank numbers, OTPs, and truncate overly long body text."""
    if not text:
        return ""

    cleaned = _BEARER_RE.sub(r"\1 [REDACTED]", text)
    cleaned = _JWT_RE.sub("[REDACTED_JWT]", cleaned)
    cleaned = _GOOGLE_TOKEN_RE.sub("[REDACTED_TOKEN]", cleaned)
    cleaned = _API_KEY_RE.sub("[REDACTED_KEY]", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _EMAIL_BODY_KV_RE.sub(r"\1\2[REDACTED_BODY]", cleaned)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    cleaned = _CARD_OR_ACCOUNT_RE.sub("[REDACTED_NUMBER]", cleaned)
    cleaned = _IBAN_RE.sub("[REDACTED_IBAN]", cleaned)
    cleaned = _OTP_RE.sub(r"\1 [REDACTED_CODE]", cleaned)

    # Collapse newlines/excess whitespace so logs and summaries stay single-line and bounded.
    cleaned = " ".join(cleaned.split())
    if max_length is not None and max_length > 0 and len(cleaned) > max_length:
        suffix = "... [TRUNCATED]"
        keep = max(0, max_length - len(suffix))
        return cleaned[:keep].rstrip() + suffix
    return cleaned


def _is_secret_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in _PRESERVED_KEYS:
        return False
    return any(frag in lowered for frag in _SECRET_KEY_FRAGMENTS)


def _is_body_key(key: str) -> bool:
    lowered = key.lower()
    return any(lowered == suffix or lowered.endswith(f"_{suffix}") for suffix in _BODY_KEY_EXACT_OR_SUFFIX)


def redact_mapping(value: Any, *, _key: str | None = None) -> Any:
    """Recursively redact sensitive keys, raw email bodies, and token patterns in dicts/lists."""
    if _key is not None:
        if _key.lower() in _PRESERVED_KEYS:
            return str(value) if value is not None else None
        if _is_secret_key(_key):
            return "[REDACTED]"
        if _is_body_key(_key):
            return "[REDACTED_BODY]"

    if isinstance(value, dict):
        return {str(k): redact_mapping(v, _key=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_mapping(item) for item in value]
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value
