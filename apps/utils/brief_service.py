"""Daily Brief generator combining Mail triage & Phase 2 Google Calendar + Prep Notes."""

from __future__ import annotations

import uuid
from datetime import datetime, time, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from apps.utils.audit_service import record_audit_log
from apps.utils.calendar_client import CalendarClient, CalendarClientProtocol
from apps.utils.calendar_service import can_read_calendar
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.google_oauth import get_valid_access_token, has_calendar_scopes
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.redaction import redact_sensitive_text
from apps.utils.schemas import CalendarEventItem, DailyBrief

logger = get_logger(__name__)


def generate_daily_brief(
    store: EAStore,
    principal_id: UUID,
    correlation_id: UUID | None = None,
    *,
    calendar_client: CalendarClientProtocol | None = None,
    settings: Settings | None = None,
) -> DailyBrief:
    """Build a principal-only Daily Brief summary without exposing confidential body details."""
    rules = store.get_or_create_rules(principal_id)
    triaged = store.list_triaged_emails(principal_id, limit=200)
    approvals = store.list_approval_items(principal_id, limit=200)
    upcoming_prep_notes = store.list_prep_notes(principal_id, status="active", limit=20)

    triaged_by_id = {t.id: t for t in triaged}

    escalated_items: list[dict[str, object]] = []
    pending_drafts: list[dict[str, object]] = []
    follow_up_items: list[dict[str, object]] = []

    pending_count = 0
    escalated_count = 0
    executed_count = 0

    for item in approvals:
        if item.status == "pending_approval":
            pending_count += 1
            pending_drafts.append(
                {
                    "approval_id": item.id,
                    "action_type": item.action_type,
                    "subject": redact_sensitive_text(item.subject, max_length=120),
                    "recipient_email": item.recipient_email,
                    "gmail_thread_id": item.gmail_thread_id,
                    "created_at": item.created_at.isoformat(),
                }
            )
        elif item.status == "escalated":
            escalated_count += 1
            linked = triaged_by_id.get(item.triaged_email_id) if item.triaged_email_id else None
            escalated_items.append(
                {
                    "approval_id": item.id,
                    "subject": redact_sensitive_text(item.subject, max_length=120),
                    "sender_email": linked.sender_email if linked else item.recipient_email,
                    "sensitivity_reasons": linked.sensitivity_reasons if linked else [],
                    "escalation_note": redact_sensitive_text(
                        item.escalation_note, max_length=160
                    ),
                    "created_at": item.created_at.isoformat(),
                }
            )
        elif item.status == "approved":
            follow_up_items.append(
                {
                    "approval_id": item.id,
                    "subject": redact_sensitive_text(item.subject, max_length=120),
                    "status": "approved_awaiting_send",
                    "recipient_email": item.recipient_email,
                }
            )
        elif item.status == "executed":
            executed_count += 1

    routine_count = sum(1 for t in triaged if t.classification == "ROUTINE")
    sensitive_count = sum(1 for t in triaged if t.classification == "SENSITIVE")

    for t in triaged:
        if t.triage_status == "triaged":
            follow_up_items.append(
                {
                    "triaged_email_id": t.id,
                    "subject": redact_sensitive_text(t.subject, max_length=120),
                    "status": t.triage_status,
                    "sender_email": t.sender_email,
                }
            )

    # Phase 2 Calendar integration (fails safely if not connected or lacking scopes).
    todays_events: list[CalendarEventItem] = []
    calendar_connected = False
    calendar_notice: str | None = (
        "Sign out and sign back in with Google to grant Calendar permissions for live schedule integration."
    )

    conn = store.get_oauth_connection(principal_id, "google")
    can_read_scope = has_calendar_scopes(conn.scopes)[0] if conn is not None else False
    if not can_read_calendar(rules):
        calendar_notice = "Calendar read access is disabled in Rules & Settings."
    elif calendar_client is not None or (conn is not None and can_read_scope):
        try:
            cal_client = calendar_client
            if cal_client is None:
                access_token = get_valid_access_token(
                    store=store, principal_id=principal_id, settings=settings
                )
                cal_client = CalendarClient(access_token=access_token)

            try:
                tz = ZoneInfo(rules.timezone or "UTC")
            except Exception:
                tz = ZoneInfo("UTC")

            today_local = datetime.now(tz).date()
            day_start = datetime.combine(today_local, time.min, tzinfo=tz).astimezone(
                timezone.utc
            )
            day_end = (
                datetime.combine(today_local, time.min, tzinfo=tz) + timedelta(days=1)
            ).astimezone(timezone.utc)

            todays_events = cal_client.list_events(
                time_min=day_start,
                time_max=day_end,
                calendar_id="primary",
                max_results=25,
            )
            calendar_connected = True
            calendar_notice = None
        except Exception as exc:
            logger.warning(
                "Could not load Calendar events for Daily Brief; continuing with Mail brief",
                extra={"principal_id": str(principal_id), "error": redact_sensitive_text(str(exc), 160)},
            )
            calendar_connected = False

    counts = {
        "total_triaged": len(triaged),
        "routine_count": routine_count,
        "sensitive_count": sensitive_count,
        "pending_approvals": pending_count,
        "escalated_checkpoints": escalated_count,
        "drafts_sent": executed_count,
        "todays_events": len(todays_events),
        "active_prep_notes": len(upcoming_prep_notes),
    }

    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="daily_brief_generated",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary=counts,
    )

    return DailyBrief(
        principal_id=principal_id,
        generated_at=datetime.now(timezone.utc),
        timezone=rules.timezone,
        daily_brief_time=rules.daily_brief_time,
        counts=counts,
        escalated_items=escalated_items,
        pending_drafts=pending_drafts,
        follow_up_items=follow_up_items,
        calendar_connected=calendar_connected,
        todays_events=todays_events,
        upcoming_prep_notes=upcoming_prep_notes,
        calendar_phase_2_notice=calendar_notice,
    )
