"""Unit tests for Fernet crypto, signed session/OAuth cookies, incremental history sync, and single-flight polling."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from apps.utils.auth import (
    AuthError,
    generate_oauth_state_nonce,
    generate_pkce_pair,
    sign_oauth_state,
    sign_session_token,
    verify_oauth_state,
    verify_session_token,
)
from apps.utils.crypto import (
    CryptoConfigError,
    TokenCipher,
    TokenDecryptionError,
    decrypt_token,
    encrypt_token,
    generate_fernet_key,
)
from apps.utils.db import InMemoryStore
from apps.utils.schemas import AssistantRulesUpdate
from apps.utils.gmail_client import (
    GmailAPIError,
    GmailDraftResult,
    GmailHistoryExpiredError,
    GmailHistoryPage,
    GmailMessageList,
    GmailMessageRef,
    GmailParsedMessage,
    GmailProfile,
    GmailSendResult,
)
from apps.utils.sync_poller import GmailSyncPoller
from apps.utils.sync_service import (
    get_principal_sync_lock,
    reset_sync_locks,
    sync_principal,
)
from apps.utils.triage import GeminiTriageOutput


def test_fernet_encrypt_decrypt_roundtrip_and_failure_cases() -> None:
    key = generate_fernet_key()
    cipher = TokenCipher(key=key)
    token = "1//0gRefreshToken-with-unicode-✓-and-symbols!@#"
    encrypted = cipher.encrypt(token)

    assert encrypted != token
    assert cipher.decrypt(encrypted) == token
    assert decrypt_token(encrypt_token("ya29.access", key=key), key=key) == "ya29.access"

    # Deterministic passphrase key derivation works consistently
    pass_cipher = TokenCipher(key="deterministic-test-passphrase")
    ct = pass_cipher.encrypt("ya29.passphrase")
    assert pass_cipher.decrypt(ct) == "ya29.passphrase"

    # Wrong key or tampered ciphertext fails cleanly
    wrong_cipher = TokenCipher(key=generate_fernet_key())
    with pytest.raises(TokenDecryptionError):
        wrong_cipher.decrypt(encrypted)

    tampered = encrypted[:-4] + ("AAAA" if encrypted[-4:] != "AAAA" else "BBBB")
    with pytest.raises(TokenDecryptionError):
        cipher.decrypt(tampered)

    with pytest.raises(CryptoConfigError):
        TokenCipher(key="")


def test_session_cookie_sign_verify_and_tampered_rejection() -> None:
    principal_id = uuid.uuid4()
    secret = "unit-test-session-secret-key-32bytes"

    token = sign_session_token(principal_id, "Founder@Example.com", secret=secret, ttl_seconds=300)
    payload = verify_session_token(token, secret=secret)
    assert payload.principal_id == principal_id
    assert payload.email == "founder@example.com"
    assert payload.exp > 0

    # Wrong secret
    with pytest.raises(AuthError):
        verify_session_token(token, secret="wrong-secret")

    # Tampered payload or signature
    payload_b64, sig_b64 = token.split(".")
    tampered_sig = sig_b64[:-1] + ("A" if sig_b64[-1] != "A" else "B")
    with pytest.raises(AuthError):
        verify_session_token(f"{payload_b64}.{tampered_sig}", secret=secret)

    tampered_payload = ("A" if payload_b64[0] != "A" else "B") + payload_b64[1:]
    with pytest.raises(AuthError):
        verify_session_token(f"{tampered_payload}.{sig_b64}", secret=secret)

    # Malformed token
    with pytest.raises(AuthError):
        verify_session_token("not-a-valid-token", secret=secret)

    # Expired token
    expired = sign_session_token(principal_id, "founder@example.com", secret=secret, ttl_seconds=-10)
    with pytest.raises(AuthError):
        verify_session_token(expired, secret=secret)

    # OAuth PKCE & CSRF state validation
    verifier, challenge = generate_pkce_pair()
    assert verifier != challenge
    nonce = generate_oauth_state_nonce()
    signed_state = sign_oauth_state(nonce, verifier, secret=secret)
    assert verify_oauth_state(signed_state, nonce, secret=secret) == verifier

    with pytest.raises(AuthError):
        verify_oauth_state(signed_state, "wrong-nonce", secret=secret)


class FakeSyncGmailClient:
    """Fake Gmail client supporting incremental history.list, 404 fallback, and draft tracking."""

    def __init__(self, principal_email: str = "founder@example.com") -> None:
        self.principal_email = principal_email
        self.profile_history_id = "200"
        self.messages: dict[str, GmailParsedMessage] = {}
        self.history_pages: dict[str, GmailHistoryPage] = {}
        self.expire_history_ids: set[str] = set()
        self.list_history_calls: list[str] = []
        self.list_messages_calls: int = 0
        self.created_drafts: list[dict[str, str]] = []
        self.sent_drafts: list[str] = []

    def get_profile(self, user_id: str = "me", access_token: str | None = None) -> GmailProfile:
        return GmailProfile(
            email_address=self.principal_email,
            messages_total=len(self.messages),
            threads_total=len(self.messages),
            history_id=self.profile_history_id,
        )

    def list_messages(
        self,
        max_results: int = 20,
        query: str | None = None,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailMessageList:
        self.list_messages_calls += 1
        refs = [
            GmailMessageRef(id=m.message_id, thread_id=m.thread_id)
            for m in list(self.messages.values())[:max_results]
        ]
        return GmailMessageList(messages=refs, result_size_estimate=len(refs))

    def list_history(
        self,
        start_history_id: str,
        max_results: int = 100,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailHistoryPage:
        self.list_history_calls.append(start_history_id)
        if start_history_id in self.expire_history_ids:
            raise GmailHistoryExpiredError(
                f"History {start_history_id} expired", status_code=404
            )
        return self.history_pages.get(
            start_history_id,
            GmailHistoryPage(history_id=start_history_id, added_message_ids=[]),
        )

    def get_message_parsed(
        self, message_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailParsedMessage:
        if message_id not in self.messages:
            raise GmailAPIError(
                f"Gmail resource not found (GET /users/{user_id}/messages/{message_id})",
                status_code=404,
            )
        return self.messages[message_id]

    def create_draft(
        self,
        to_email: str,
        subject: str,
        body: str,
        thread_id: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailDraftResult:
        draft_id = f"draft-{len(self.created_drafts) + 1}"
        self.created_drafts.append(
            {"draft_id": draft_id, "to_email": to_email, "subject": subject}
        )
        return GmailDraftResult(draft_id=draft_id, message_id=f"dm-{draft_id}", thread_id=thread_id)

    def send_draft(
        self, draft_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailSendResult:
        self.sent_drafts.append(draft_id)
        return GmailSendResult(message_id="sent-msg", thread_id="thread-1")


class FakeRoutineGeminiClient:
    """Fake Gemini client classifying non-deterministic messages as ROUTINE."""

    def __init__(self) -> None:
        self.calls = 0
        self.models = SimpleNamespace(generate_content=self._generate_content)

    def _generate_content(self, *, model: str, contents: str, config: object):
        self.calls += 1
        out = GeminiTriageOutput(
            classification="ROUTINE",
            reason="Standard meeting request",
            reply_subject="Re: Weekly sync",
            reply_body="Happy to meet Thursday afternoon.",
            brief_bullet="Weekly sync request",
        )
        return SimpleNamespace(parsed=out, text=out.model_dump_json())


def _routine_msg(msg_id: str) -> GmailParsedMessage:
    return GmailParsedMessage(
        message_id=msg_id,
        thread_id=f"thread-{msg_id}",
        history_id="105",
        sender_email="colleague@example.com",
        sender_name="Colleague",
        recipient_email="founder@example.com",
        subject="Weekly sync",
        received_at=datetime.now(timezone.utc),
        snippet="Can we meet Thursday afternoon?",
        body_text="Can we meet Thursday afternoon for our weekly sync?",
        label_ids=["INBOX"],
    )


async def test_incremental_history_sync_and_404_fallback() -> None:
    reset_sync_locks()
    store = InMemoryStore()
    principal = store.upsert_principal("founder@example.com", "Founder")
    key = generate_fernet_key()
    store.upsert_oauth_connection(
        principal_id=principal.id,
        provider="google",
        google_email="founder@example.com",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        encrypted_access_token=encrypt_token("ya29.fake", key=key),
        encrypted_refresh_token=encrypt_token("1//fake", key=key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )

    store.update_rules(
        principal.id,
        AssistantRulesUpdate(
            access_permissions={"gmail_read": True, "gmail_draft": True, "auto_draft_routine": True}
        ),
    )
    gmail = FakeSyncGmailClient()
    gmail.messages["m1"] = _routine_msg("m1")
    gmail.history_pages["100"] = GmailHistoryPage(
        history_id="105", added_message_ids=["m1"]
    )
    gemini = FakeRoutineGeminiClient()

    # 1. Incremental history.list sync
    res1 = await sync_principal(
        store=store,
        principal_id=principal.id,
        gmail_client=gmail,
        gemini_client=gemini,
    )
    assert res1.used_fallback is False
    assert res1.synced_messages == 1
    assert res1.routine_staged == 1
    assert res1.history_id == "105"
    assert gmail.list_history_calls == ["100"]
    assert gmail.list_messages_calls == 0
    assert len(gmail.created_drafts) == 1
    assert gmail.sent_drafts == []

    conn = store.get_oauth_connection(principal.id, "google")
    assert conn is not None and conn.gmail_history_id == "105"

    # 2. Expired historyId (404) falls back to messages.list and skips already-triaged m1
    gmail.expire_history_ids.add("105")
    gmail.messages["m2"] = _routine_msg("m2")
    gmail.profile_history_id = "250"

    res2 = await sync_principal(
        store=store,
        principal_id=principal.id,
        gmail_client=gmail,
        gemini_client=gemini,
    )
    assert res2.used_fallback is True
    assert res2.skipped_existing == 1
    assert res2.synced_messages == 1
    assert res2.history_id == "250"
    assert gmail.list_messages_calls == 1
    assert len(gmail.created_drafts) == 2

    conn_after = store.get_oauth_connection(principal.id, "google")
    assert conn_after is not None and conn_after.gmail_history_id == "250"


async def test_single_flight_lock_prevents_overlapping_triage_and_duplicate_drafts() -> None:
    reset_sync_locks()
    store = InMemoryStore()
    principal_a = store.upsert_principal("a@example.com", "A")
    principal_b = store.upsert_principal("b@example.com", "B")
    key = generate_fernet_key()
    store.upsert_oauth_connection(
        principal_id=principal_a.id,
        provider="google",
        google_email="a@example.com",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        encrypted_access_token=encrypt_token("ya29.a", key=key),
        encrypted_refresh_token=encrypt_token("1//a", key=key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )

    assert get_principal_sync_lock(principal_a.id) is get_principal_sync_lock(principal_a.id)
    assert get_principal_sync_lock(principal_a.id) is not get_principal_sync_lock(principal_b.id)

    store.update_rules(
        principal_a.id,
        AssistantRulesUpdate(
            access_permissions={"gmail_read": True, "gmail_draft": True, "auto_draft_routine": True}
        ),
    )
    gmail = FakeSyncGmailClient("a@example.com")
    gmail.messages["m1"] = _routine_msg("m1")
    gmail.history_pages["100"] = GmailHistoryPage(
        history_id="101", added_message_ids=["m1"]
    )
    gemini = FakeRoutineGeminiClient()

    # Hold the per-principal lock to prove sync_principal waits instead of running concurrently
    lock = get_principal_sync_lock(principal_a.id)
    await lock.acquire()
    task = asyncio.create_task(
        sync_principal(
            store=store,
            principal_id=principal_a.id,
            gmail_client=gmail,
            gemini_client=gemini,
        )
    )
    await asyncio.sleep(0.01)
    assert not task.done()
    assert gmail.created_drafts == []
    lock.release()

    first_res = await task
    assert first_res.synced_messages == 1
    assert len(gmail.created_drafts) == 1

    # Concurrent syncs + background poller pass never create duplicate drafts
    gmail.history_pages["101"] = GmailHistoryPage(
        history_id="102", added_message_ids=["m1"]
    )
    poller = GmailSyncPoller(
        store=store,
        interval_seconds=30,
        gmail_client_factory=lambda _pid: gmail,
        gemini_client=gemini,
    )

    results = await asyncio.gather(
        sync_principal(store=store, principal_id=principal_a.id, gmail_client=gmail, gemini_client=gemini),
        sync_principal(store=store, principal_id=principal_a.id, gmail_client=gmail, gemini_client=gemini),
        poller.poll_once(),
    )
    assert results[0].synced_messages == 0
    assert results[1].synced_messages == 0
    assert len(gmail.created_drafts) == 1
    assert gemini.calls == 1
    assert poller.last_run_at is not None

    # Verify poller start/stop lifecycle
    poller_bg = GmailSyncPoller(
        store=InMemoryStore(),
        interval_seconds=60,
        gmail_client_factory=lambda _pid: gmail,
        gemini_client=gemini,
    )
    poller_bg.start()
    assert poller_bg.is_running is True
    await asyncio.sleep(0.01)
    await poller_bg.stop()
    assert poller_bg.is_running is False


async def test_history_sync_skips_deleted_404_messages_and_advances_cursor() -> None:
    reset_sync_locks()
    store = InMemoryStore()
    principal = store.upsert_principal("founder@example.com", "Founder")
    key = generate_fernet_key()
    store.upsert_oauth_connection(
        principal_id=principal.id,
        provider="google",
        google_email="founder@example.com",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        encrypted_access_token=encrypt_token("ya29.fake", key=key),
        encrypted_refresh_token=encrypt_token("1//fake", key=key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="500",
    )

    gmail = FakeSyncGmailClient("founder@example.com")
    gmail.messages["live-1"] = _routine_msg("live-1")
    gmail.history_pages["500"] = GmailHistoryPage(
        history_id="510",
        added_message_ids=["discarded-draft-404", "live-1"],
    )
    gemini = FakeRoutineGeminiClient()

    res = await sync_principal(
        store=store,
        principal_id=principal.id,
        gmail_client=gmail,
        gemini_client=gemini,
    )
    assert res.synced_messages == 1
    assert res.history_id == "510"
    conn = store.get_oauth_connection(principal.id, "google")
    assert conn is not None and conn.gmail_history_id == "510"
