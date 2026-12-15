"""Approval Inbox workflow and Gated Commit execution service."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from uuid import UUID

from apps.utils.audit_service import record_audit_log
from apps.utils.calendar_client import CalendarClientProtocol
from apps.utils.calendar_service import (
    CalendarClashError,
    CalendarPermissionError,
    _resolve_calendar_client,
    can_read_calendar,
    can_write_calendar,
    check_availability_and_slots,
)
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClient, GmailClientProtocol
from apps.utils.google_oauth import get_valid_access_token
from apps.utils.guardrails import (
    ApprovalNotFoundError,
    GuardrailError,
    assert_approval_gate,
)
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.schemas import ApprovalItem, ApprovalStatus

logger = get_logger(__name__)


def list_approvals(
    store: EAStore,
    principal_id: UUID,
    status: ApprovalStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[ApprovalItem]:
    """List approval_queue items scoped strictly to principal_id."""
    return store.list_approval_items(
        principal_id=principal_id, status=status, limit=limit, offset=offset
    )


def get_approval(
    store: EAStore, principal_id: UUID, approval_id: int
) -> ApprovalItem:
    """Get a single approval item or raise ApprovalNotFoundError (404)."""
    item = store.get_approval_item(principal_id, approval_id)
    if item is None:
        raise ApprovalNotFoundError(f"Approval item {approval_id} not found")
    return item


def approve_item(
    store: EAStore,
    principal_id: UUID,
    approval_id: int,
    *,
    subject: str | None = None,
    draft_body: str | None = None,
    escalation_note: str | None = None,
    correlation_id: UUID | None = None,
) -> ApprovalItem:
    """Mark an approval_queue item as explicitly approved by principal_id."""
    existing = get_approval(store, principal_id, approval_id)
    if existing.status == "executed":
        raise GuardrailError(f"Approval item {approval_id} has already been executed")

    now = datetime.now(timezone.utc)
    updated = store.update_approval_item(
        principal_id,
        approval_id,
        status="approved",
        subject=subject,
        draft_body=draft_body,
        escalation_note=escalation_note,
        approved_by=principal_id,
        approved_at=now,
    )
    if updated is None:
        raise ApprovalNotFoundError(f"Approval item {approval_id} not found")

    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="approval_approved",
        sensitivity_level=updated.sensitivity_level,
        approval_status="approved",
        payload_summary={
            "approval_id": approval_id,
            "action_type": updated.action_type,
            "edited_subject": subject is not None,
            "edited_body": draft_body is not None,
        },
    )
    return updated


def reject_item(
    store: EAStore,
    principal_id: UUID,
    approval_id: int,
    *,
    rejection_reason: str = "",
    correlation_id: UUID | None = None,
) -> ApprovalItem:
    """Reject/dismiss an approval_queue item and log the decision."""
    existing = get_approval(store, principal_id, approval_id)
    if existing.status == "executed":
        raise GuardrailError(f"Approval item {approval_id} has already been executed")

    updated = store.update_approval_item(
        principal_id,
        approval_id,
        status="rejected",
        rejection_reason=rejection_reason,
    )
    if updated is None:
        raise ApprovalNotFoundError(f"Approval item {approval_id} not found")

    if updated.triaged_email_id is not None:
        store.update_triaged_email_status(
            principal_id, updated.triaged_email_id, "ignored"
        )

    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="approval_rejected",
        sensitivity_level=updated.sensitivity_level,
        approval_status="rejected",
        payload_summary={
            "approval_id": approval_id,
            "action_type": updated.action_type,
            "rejection_reason": rejection_reason,
        },
    )
    return updated


def execute_approved_item(
    store: EAStore,
    principal_id: UUID,
    approval_id: int,
    *,
    gmail_client: GmailClientProtocol | None = None,
    calendar_client: CalendarClientProtocol | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
) -> ApprovalItem:
    """Gated Commit execution: verifies assert_approval_gate before sending any Gmail draft."""
    cid = correlation_id or uuid.UUID(get_correlation_id())
    item = assert_approval_gate(store, principal_id, approval_id, correlation_id=cid)

    now = datetime.now(timezone.utc)
    if item.action_type == "gmail_send_draft":
        if not item.gmail_draft_id:
            store.update_approval_item(principal_id, approval_id, status="failed")
            raise GuardrailError(
                f"Approval item {approval_id} has no gmail_draft_id to send"
            )

        client = gmail_client
        if client is None:
            access_token = get_valid_access_token(
                store=store, principal_id=principal_id, settings=settings
            )
            client = GmailClient(access_token=access_token)

        update_fn = getattr(client, "update_draft", None)
        if callable(update_fn) and item.recipient_email and item.draft_body is not None:
            update_fn(
                item.gmail_draft_id,
                to_email=item.recipient_email,
                subject=item.subject or "",
                body=item.draft_body,
                thread_id=item.gmail_thread_id,
            )

        send_result = client.send_draft(item.gmail_draft_id)
        updated = store.update_approval_item(
            principal_id,
            approval_id,
            status="executed",
            executed_at=now,
        )
        if item.triaged_email_id is not None:
            store.update_triaged_email_status(
                principal_id, item.triaged_email_id, "resolved"
            )
        record_audit_log(
            store=store,
            principal_id=principal_id,
            correlation_id=cid,
            action_type="gmail_draft_sent",
            sensitivity_level=item.sensitivity_level,
            approval_status="executed",
            payload_summary={
                "approval_id": approval_id,
                "gmail_draft_id": item.gmail_draft_id,
                "sent_message_id": send_result.message_id,
                "recipient_email": item.recipient_email,
            },
        )
        logger.info(
            "Executed approved Gmail draft send",
            extra={"principal_id": str(principal_id), "approval_id": approval_id},
        )
        assert updated is not None
        return updated

    if item.action_type == "gmail_escalated_review":
        updated = store.update_approval_item(
            principal_id,
            approval_id,
            status="executed",
            executed_at=now,
        )
        if item.triaged_email_id is not None:
            store.update_triaged_email_status(
                principal_id, item.triaged_email_id, "resolved"
            )
        record_audit_log(
            store=store,
            principal_id=principal_id,
            correlation_id=cid,
            action_type="escalation_resolved",
            sensitivity_level="SENSITIVE",
            approval_status="executed",
            payload_summary={
                "approval_id": approval_id,
                "triaged_email_id": item.triaged_email_id,
            },
        )
        assert updated is not None
        return updated

    if item.action_type == "calendar_create_event":
        staged = store.get_staged_calendar_event_by_approval(principal_id, approval_id)
        if staged is None:
            store.update_approval_item(principal_id, approval_id, status="failed")
            raise GuardrailError(
                f"Approval item {approval_id} has no staged_calendar_events record"
            )

        rules = store.get_or_create_rules(principal_id)
        if not can_write_calendar(rules):
            raise CalendarPermissionError(
                "Calendar write access is disabled in Rules & Settings."
            )

        cal_client = _resolve_calendar_client(
            store, principal_id, calendar_client, settings, write=True
        )

        # Re-verify clash-free window immediately prior to committing the Google Calendar event.
        if (
            can_read_calendar(rules)
            and callable(getattr(cal_client, "list_events", None))
            and callable(getattr(cal_client, "query_freebusy", None))
        ):
            availability = check_availability_and_slots(
                store,
                principal_id,
                start_time=staged.start_time,
                end_time=staged.end_time,
                calendar_id=staged.calendar_id,
                timezone_name=staged.timezone,
                calendar_client=cal_client,
                settings=settings,
                correlation_id=cid,
            )
            if not availability.is_free:
                store.update_approval_item(principal_id, approval_id, status="failed")
                raise CalendarClashError(
                    "Slot is no longer free before commit; event was not created.",
                    conflicting_events=availability.conflicting_events,
                    busy_intervals=availability.busy_intervals,
                    suggested_slots=availability.suggested_slots,
                )

        created_event = cal_client.insert_event(
            summary=staged.summary,
            start_time=staged.start_time,
            end_time=staged.end_time,
            timezone=staged.timezone,
            calendar_id=staged.calendar_id,
            description=staged.description,
            location=staged.location,
            attendees=staged.attendees,
            add_google_meet=staged.add_google_meet,
        )
        store.update_staged_calendar_event_committed(
            principal_id,
            approval_id,
            google_event_id=created_event.id,
            html_link=created_event.html_link,
            meet_link=created_event.meet_link,
        )
        updated = store.update_approval_item(
            principal_id,
            approval_id,
            status="executed",
            executed_at=now,
        )
        if item.triaged_email_id is not None:
            store.update_triaged_email_status(
                principal_id, item.triaged_email_id, "resolved"
            )
        record_audit_log(
            store=store,
            principal_id=principal_id,
            correlation_id=cid,
            action_type="calendar_event_committed",
            sensitivity_level=item.sensitivity_level,
            approval_status="executed",
            payload_summary={
                "approval_id": approval_id,
                "staged_event_id": staged.id,
                "google_event_id": created_event.id,
                "html_link": created_event.html_link,
                "meet_link": created_event.meet_link,
            },
        )
        logger.info(
            "Executed approved Google Calendar event creation",
            extra={
                "principal_id": str(principal_id),
                "approval_id": approval_id,
                "google_event_id": created_event.id,
            },
        )
        assert updated is not None
        return updated

    raise GuardrailError(f"Unsupported action_type for execution: {item.action_type}")
