"""Fernet symmetric encryption/decryption for OAuth access and refresh tokens."""

from __future__ import annotations

import base64
import binascii
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from apps.utils.config import get_settings


class CryptoConfigError(RuntimeError):
    """Raised when token encryption key configuration is missing or invalid."""


class TokenDecryptionError(RuntimeError):
    """Raised when an encrypted OAuth token cannot be decrypted or verified."""


def generate_fernet_key() -> str:
    """Generate a fresh URL-safe base64-encoded 32-byte Fernet key."""
    return Fernet.generate_key().decode("ascii")


def _normalize_fernet_key(raw_key: str | bytes) -> bytes:
    """Accept a standard 32-byte urlsafe base64 Fernet key or derive one deterministically."""
    key_bytes = raw_key.encode("utf-8") if isinstance(raw_key, str) else raw_key
    key_bytes = key_bytes.strip()
    if not key_bytes:
        raise CryptoConfigError("TOKEN_ENCRYPTION_KEY must not be empty")

    try:
        decoded = base64.urlsafe_b64decode(key_bytes)
        if len(decoded) == 32 and base64.urlsafe_b64encode(decoded) == key_bytes:
            return key_bytes
    except (binascii.Error, ValueError):
        pass

    # Deterministic derivation allows explicit test passphrases while staying valid Fernet.
    digest = hashlib.sha256(key_bytes).digest()
    return base64.urlsafe_b64encode(digest)


class TokenCipher:
    """Symmetric Fernet cipher for OAuth tokens."""

    def __init__(self, key: str | bytes | None = None) -> None:
        raw_key = key if key is not None else get_settings().token_encryption_key
        if not raw_key:
            raise CryptoConfigError(
                "TOKEN_ENCRYPTION_KEY is not configured; cannot initialize TokenCipher"
            )
        self._fernet = Fernet(_normalize_fernet_key(raw_key))

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext token into a URL-safe Fernet ciphertext string."""
        if not isinstance(plaintext, str) or not plaintext:
            raise ValueError("Plaintext token must be a non-empty string")
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt a Fernet ciphertext string back to plaintext token."""
        if not isinstance(ciphertext, str) or not ciphertext:
            raise TokenDecryptionError("Ciphertext token must be a non-empty string")
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise TokenDecryptionError("Failed to decrypt OAuth token") from exc


def encrypt_token(plaintext: str, key: str | bytes | None = None) -> str:
    """Encrypt a plaintext OAuth token using configured or injected key."""
    return TokenCipher(key=key).encrypt(plaintext)


def decrypt_token(ciphertext: str, key: str | bytes | None = None) -> str:
    """Decrypt a ciphertext OAuth token using configured or injected key."""
    return TokenCipher(key=key).decrypt(ciphertext)
