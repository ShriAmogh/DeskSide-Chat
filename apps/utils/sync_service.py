"""Single-flight incremental Gmail history sync service per principal."""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any
from uuid import UUID

from apps.utils.audit_service import record_audit_log
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import (
    GmailAPIError,
    GmailClient,
    GmailClientProtocol,
    GmailHistoryExpiredError,
)
from apps.utils.google_oauth import GoogleOAuthError, get_valid_access_token
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.schemas import SyncResult
from apps.utils.triage import triage_message

logger = get_logger(__name__)

_REGISTRY_GUARD = threading.Lock()
_PRINCIPAL_LOCKS: dict[UUID, asyncio.Lock] = {}


def get_principal_sync_lock(principal_id: UUID) -> asyncio.Lock:
    """Return the per-principal asyncio.Lock for single-flight inbox synchronization."""
    with _REGISTRY_GUARD:
        lock = _PRINCIPAL_LOCKS.get(principal_id)
        if lock is None:
            lock = asyncio.Lock()
            _PRINCIPAL_LOCKS[principal_id] = lock
        return lock


def reset_sync_locks() -> None:
    """Clear per-principal sync locks (for isolated test suites)."""
    with _REGISTRY_GUARD:
        _PRINCIPAL_LOCKS.clear()


def _should_skip_message(label_ids: list[str], sender_email: str, principal_google_email: str) -> bool:
    labels_upper = {lbl.upper() for lbl in label_ids}
    if "DRAFT" in labels_upper:
        return True
    if "SENT" in labels_upper and "INBOX" not in labels_upper:
        return True
    if (
        principal_google_email
        and sender_email
        and sender_email.strip().lower() == principal_google_email.strip().lower()
        and "INBOX" not in labels_upper
    ):
        return True
    return False


async def sync_principal(
    store: EAStore,
    principal_id: UUID,
    *,
    gmail_client: GmailClientProtocol | None = None,
    gemini_client: Any | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
    max_fallback_messages: int = 20,
) -> SyncResult:
    """Synchronize new Gmail messages for principal_id under single-flight locking."""
    cid = correlation_id or uuid.UUID(get_correlation_id())
    lock = get_principal_sync_lock(principal_id)

    async with lock:
        conn_record = store.get_oauth_connection(principal_id, "google")
        if conn_record is None and gmail_client is None:
            raise GoogleOAuthError(
                f"Google Gmail is not connected for principal {principal_id}"
            )

        client = gmail_client
        if client is None:
            access_token = get_valid_access_token(
                store=store, principal_id=principal_id, settings=settings
            )
            client = GmailClient(access_token=access_token)

        rules = store.get_or_create_rules(principal_id)
        start_history_id = conn_record.gmail_history_id if conn_record else None
        principal_google_email = conn_record.google_email if conn_record else ""

        message_ids: list[str] = []
        new_history_id: str | None = None
        used_fallback = False

        if start_history_id:
            try:
                page_token: str | None = None
                seen_ids: set[str] = set()
                while True:
                    history_page = client.list_history(
                        start_history_id=start_history_id,
                        page_token=page_token,
                    )
                    if history_page.history_id:
                        new_history_id = history_page.history_id
                    for mid in history_page.added_message_ids:
                        if mid not in seen_ids:
                            seen_ids.add(mid)
                            message_ids.append(mid)
                    if not history_page.next_page_token:
                        break
                    page_token = history_page.next_page_token
            except GmailHistoryExpiredError:
                logger.info(
                    "Gmail historyId expired (404); falling back to messages.list",
                    extra={"principal_id": str(principal_id)},
                )
                used_fallback = True
                start_history_id = None

        if not start_history_id:
            used_fallback = True
            msg_list = client.list_messages(max_results=max_fallback_messages, query="in:inbox")
            message_ids = [ref.id for ref in msg_list.messages]
            profile = client.get_profile()
            if profile.history_id:
                new_history_id = profile.history_id
            if not principal_google_email and profile.email_address:
                principal_google_email = profile.email_address

        synced_count = 0
        routine_staged = 0
        sensitive_escalated = 0
        skipped_existing = 0

        with store.advisory_lock(principal_id):
            for msg_id in message_ids:
                if store.get_triaged_email_by_gmail_id(principal_id, msg_id) is not None:
                    skipped_existing += 1
                    continue

                try:
                    parsed = client.get_message_parsed(msg_id)
                except GmailAPIError as exc:
                    if exc.status_code == 404:
                        logger.info(
                            "Skipping deleted/missing Gmail message during sync",
                            extra={"principal_id": str(principal_id), "gmail_message_id": msg_id},
                        )
                        continue
                    raise
                if parsed.history_id and not new_history_id:
                    new_history_id = parsed.history_id

                if _should_skip_message(
                    parsed.label_ids, parsed.sender_email, principal_google_email
                ):
                    continue

                outcome = triage_message(
                    store=store,
                    principal_id=principal_id,
                    message=parsed,
                    gmail_client=client,
                    rules=rules,
                    gemini_client=gemini_client,
                    settings=settings,
                    correlation_id=cid,
                )
                if outcome.skipped_existing:
                    skipped_existing += 1
                    continue

                synced_count += 1
                if (
                    outcome.triaged_email.classification == "ROUTINE"
                    and outcome.approval_item is not None
                ):
                    routine_staged += 1
                elif outcome.triaged_email.classification == "SENSITIVE":
                    sensitive_escalated += 1

            if new_history_id and conn_record is not None:
                store.update_gmail_history_id(principal_id, new_history_id)

        record_audit_log(
            store=store,
            principal_id=principal_id,
            correlation_id=cid,
            action_type="gmail_sync_completed",
            sensitivity_level="SYSTEM",
            approval_status="completed",
            payload_summary={
                "synced_messages": synced_count,
                "routine_staged": routine_staged,
                "sensitive_escalated": sensitive_escalated,
                "skipped_existing": skipped_existing,
                "used_fallback": used_fallback,
                "history_id": new_history_id,
            },
        )
        return SyncResult(
            principal_id=principal_id,
            synced_messages=synced_count,
            routine_staged=routine_staged,
            sensitive_escalated=sensitive_escalated,
            skipped_existing=skipped_existing,
            history_id=new_history_id,
            used_fallback=used_fallback,
            correlation_id=cid,
        )

