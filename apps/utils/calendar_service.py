"""Clash-free Google Calendar service, gated event staging, and meeting prep notes."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from apps.utils.audit_service import record_audit_log
from apps.utils.calendar_client import CalendarClient, CalendarClientProtocol
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.google_oauth import (
    GoogleOAuthError,
    get_valid_access_token,
    require_calendar_scopes,
)
from apps.utils.guardrails import (
    GuardrailError,
    classify_deterministic_sensitivity,
)
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.schemas import (
    AssistantRules,
    AvailabilityCheckResult,
    BusyInterval,
    CalendarEventItem,
    CalendarStageOutcome,
    CalendarStageRequest,
    MeetingPrepNote,
    MeetingPrepNoteCreate,
    PrepNoteStatus,
    StagedCalendarEvent,
    SuggestedSlot,
)

logger = get_logger(__name__)


class CalendarPermissionError(PermissionError):
    """Raised when assistant_rules disables calendar_read or calendar_write."""


class PrepNoteNotFoundError(GuardrailError):
    """Raised when a meeting prep note does not exist or belongs to another principal."""


class CalendarClashError(GuardrailError):
    """Raised when a requested calendar slot overlaps existing events or busy windows."""

    def __init__(
        self,
        message: str,
        *,
        conflicting_events: list[CalendarEventItem] | None = None,
        busy_intervals: list[BusyInterval] | None = None,
        suggested_slots: list[SuggestedSlot] | None = None,
    ) -> None:
        super().__init__(message)
        self.conflicting_events = list(conflicting_events or [])
        self.busy_intervals = list(busy_intervals or [])
        self.suggested_slots = list(suggested_slots or [])

    def to_detail_dict(self) -> dict[str, Any]:
        return {
            "detail": str(self),
            "conflicting_events": [
                e.model_dump(mode="json") for e in self.conflicting_events
            ],
            "busy_intervals": [
                b.model_dump(mode="json") for b in self.busy_intervals
            ],
            "suggested_slots": [
                s.model_dump(mode="json") for s in self.suggested_slots
            ],
        }


def can_read_calendar(rules: AssistantRules) -> bool:
    """Treat missing calendar_read key as True by default; respect explicit False."""
    return bool((rules.access_permissions or {}).get("calendar_read", True))


def can_write_calendar(rules: AssistantRules) -> bool:
    """Treat missing calendar_write key as True by default; respect explicit False."""
    return bool((rules.access_permissions or {}).get("calendar_write", True))


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _resolve_calendar_client(
    store: EAStore,
    principal_id: UUID,
    calendar_client: CalendarClientProtocol | None,
    settings: Settings | None,
    *,
    write: bool = False,
) -> CalendarClientProtocol:
    conn = store.get_oauth_connection(principal_id, "google")
    if conn is not None:
        require_calendar_scopes(store, principal_id, write=write)
    elif calendar_client is None:
        raise GoogleOAuthError(
            f"No Google OAuth connection found for principal {principal_id}"
        )

    if calendar_client is not None:
        return calendar_client

    access_token = get_valid_access_token(
        store=store, principal_id=principal_id, settings=settings
    )
    return CalendarClient(access_token=access_token)


def _overlaps(
    a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime
) -> bool:
    return a_start < b_end and a_end > b_start


def _is_blocking_event(event: CalendarEventItem) -> bool:
    if event.status.lower() == "cancelled":
        return False
    if event.is_all_day and event.transparency.lower() == "transparent":
        return False
    return True


def _compute_suggested_slots(
    *,
    cal_client: CalendarClientProtocol,
    calendar_id: str,
    requested_start: datetime,
    duration: timedelta,
    timezone_name: str,
    initial_busy: list[tuple[datetime, datetime]],
    max_suggestions: int = 3,
) -> list[SuggestedSlot]:
    """Find up to `max_suggestions` conflict-free slots over the next 48 hours."""
    lookahead_start = requested_start
    lookahead_end = requested_start + timedelta(hours=48)
    busy_windows: list[tuple[datetime, datetime]] = list(initial_busy)

    try:
        future_events = cal_client.list_events(
            time_min=lookahead_start,
            time_max=lookahead_end,
            calendar_id=calendar_id,
            max_results=50,
        )
        for ev in future_events:
            if _is_blocking_event(ev):
                busy_windows.append((_ensure_utc(ev.start_time), _ensure_utc(ev.end_time)))

        future_fb = cal_client.query_freebusy(
            time_min=lookahead_start,
            time_max=lookahead_end,
            calendar_ids=[calendar_id],
        )
        for b in future_fb.busy_intervals:
            busy_windows.append((_ensure_utc(b.start), _ensure_utc(b.end)))
    except Exception:
        # Keep initial busy windows if lookahead fails; never fail clash response.
        pass

    try:
        tz = ZoneInfo(timezone_name)
    except Exception:
        tz = ZoneInfo("UTC")

    # Snap candidate start up to the next 30-minute boundary after requested_start.
    minute = requested_start.minute
    snap_minutes = 30 - (minute % 30) if minute % 30 != 0 else 30
    candidate = (requested_start + timedelta(minutes=snap_minutes)).replace(
        second=0, microsecond=0
    )

    suggestions: list[SuggestedSlot] = []
    step = timedelta(minutes=30)
    while candidate + duration <= lookahead_end and len(suggestions) < max_suggestions:
        local_start = candidate.astimezone(tz)
        local_end = (candidate + duration).astimezone(tz)
        # Prefer working hours 08:00-20:00 in the principal's timezone.
        if 8 <= local_start.hour and (
            local_end.hour < 20 or (local_end.hour == 20 and local_end.minute == 0)
        ):
            slot_end = candidate + duration
            if not any(_overlaps(candidate, slot_end, bs, be) for bs, be in busy_windows):
                suggestions.append(SuggestedSlot(start_time=candidate, end_time=slot_end))
                candidate = slot_end
                continue
        candidate += step
    return suggestions


def list_upcoming_events(
    store: EAStore,
    principal_id: UUID,
    *,
    time_min: datetime | None = None,
    time_max: datetime | None = None,
    days_ahead: int = 7,
    calendar_id: str = "primary",
    max_results: int = 50,
    calendar_client: CalendarClientProtocol | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
) -> list[CalendarEventItem]:
    """Read upcoming events from the principal's Google Calendar."""
    rules = store.get_or_create_rules(principal_id)
    if not can_read_calendar(rules):
        raise CalendarPermissionError(
            "Calendar read access is disabled in Rules & Settings."
        )

    client = _resolve_calendar_client(
        store, principal_id, calendar_client, settings, write=False
    )
    if time_min is not None:
        start_dt = _ensure_utc(time_min)
    else:
        try:
            tz = ZoneInfo(rules.timezone or "UTC")
        except Exception:
            tz = ZoneInfo("UTC")
        local_today_start = datetime.now(tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_dt = _ensure_utc(local_today_start)

    end_dt = (
        _ensure_utc(time_max)
        if time_max is not None
        else start_dt + timedelta(days=max(1, days_ahead))
    )
    events = client.list_events(
        time_min=start_dt,
        time_max=end_dt,
        calendar_id=calendar_id,
        max_results=max_results,
    )
    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="calendar_events_listed",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary={
            "calendar_id": calendar_id,
            "event_count": len(events),
        },
    )
    return events


def check_availability_and_slots(
    store: EAStore,
    principal_id: UUID,
    *,
    start_time: datetime,
    end_time: datetime,
    calendar_id: str = "primary",
    timezone_name: str | None = None,
    calendar_client: CalendarClientProtocol | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
) -> AvailabilityCheckResult:
    """ALWAYS reads schedule via events.list AND freebusy.query before any staging."""
    utc_start = _ensure_utc(start_time)
    utc_end = _ensure_utc(end_time)
    if utc_end <= utc_start:
        raise ValueError("end_time must be strictly after start_time")

    rules = store.get_or_create_rules(principal_id)
    if not can_read_calendar(rules):
        raise CalendarPermissionError(
            "Calendar read access is disabled in Rules & Settings."
        )

    client = _resolve_calendar_client(
        store, principal_id, calendar_client, settings, write=False
    )
    tz_name = timezone_name or rules.timezone or "UTC"

    events = client.list_events(
        time_min=utc_start,
        time_max=utc_end,
        calendar_id=calendar_id,
        max_results=50,
    )
    fb = client.query_freebusy(
        time_min=utc_start,
        time_max=utc_end,
        calendar_ids=[calendar_id],
    )

    conflicting_events = [
        ev
        for ev in events
        if _is_blocking_event(ev)
        and _overlaps(utc_start, utc_end, _ensure_utc(ev.start_time), _ensure_utc(ev.end_time))
    ]
    conflicting_busy = [
        b
        for b in fb.busy_intervals
        if _overlaps(utc_start, utc_end, _ensure_utc(b.start), _ensure_utc(b.end))
    ]
    is_free = len(conflicting_events) == 0 and len(conflicting_busy) == 0

    suggested_slots: list[SuggestedSlot] = []
    if not is_free:
        initial_busy = [
            (_ensure_utc(ev.start_time), _ensure_utc(ev.end_time))
            for ev in conflicting_events
        ] + [(_ensure_utc(b.start), _ensure_utc(b.end)) for b in conflicting_busy]
        suggested_slots = _compute_suggested_slots(
            cal_client=client,
            calendar_id=calendar_id,
            requested_start=utc_start,
            duration=utc_end - utc_start,
            timezone_name=tz_name,
            initial_busy=initial_busy,
        )

    checked_at = datetime.now(timezone.utc)
    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="calendar_availability_checked",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary={
            "calendar_id": calendar_id,
            "is_free": is_free,
            "conflict_count": len(conflicting_events) + len(conflicting_busy),
        },
    )

    return AvailabilityCheckResult(
        calendar_id=calendar_id,
        time_min=utc_start,
        time_max=utc_end,
        is_free=is_free,
        conflicting_events=conflicting_events,
        busy_intervals=conflicting_busy,
        suggested_slots=suggested_slots,
        checked_at=checked_at,
    )


def stage_calendar_event(
    store: EAStore,
    principal_id: UUID,
    request: CalendarStageRequest,
    *,
    calendar_client: CalendarClientProtocol | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
) -> CalendarStageOutcome:
    """Check schedule + freebusy first, block confidential leaks, and stage for approval."""
    utc_start = _ensure_utc(request.start_time)
    utc_end = _ensure_utc(request.end_time)
    if utc_end <= utc_start:
        raise ValueError("end_time must be strictly after start_time")

    rules = store.get_or_create_rules(principal_id)
    if not can_read_calendar(rules) or not can_write_calendar(rules):
        raise CalendarPermissionError(
            "Calendar read/write access is disabled in Rules & Settings."
        )

    client = _resolve_calendar_client(
        store, principal_id, calendar_client, settings, write=True
    )
    cid = correlation_id or uuid.UUID(get_correlation_id())

    cleaned_attendees = list(
        dict.fromkeys(a.strip().lower() for a in request.attendees if a and a.strip())
    )

    # Confidentiality & third-party isolation (ea-guardrails #4):
    if request.triaged_email_id is not None:
        linked_email = store.get_triaged_email(principal_id, request.triaged_email_id)
        if linked_email is None:
            raise GuardrailError(
                f"Linked triaged email {request.triaged_email_id} not found"
            )
        if (
            linked_email.classification == "SENSITIVE"
            and cleaned_attendees
            and (request.description or "").strip()
        ):
            raise GuardrailError(
                "Confidential or sensitive email details cannot be included in calendar invites with external attendees."
            )

    det_reasons = classify_deterministic_sensitivity(
        subject=request.summary,
        body_or_snippet=request.description or "",
        sender_email="",
        custom_keywords=rules.sensitivity_keywords,
    )
    if det_reasons and cleaned_attendees and (request.description or "").strip():
        raise GuardrailError(
            f"Sensitive details ({', '.join(det_reasons)}) cannot be included in calendar invite descriptions sent to external attendees."
        )

    tz_name = request.timezone or rules.timezone or "UTC"
    availability = check_availability_and_slots(
        store,
        principal_id,
        start_time=utc_start,
        end_time=utc_end,
        calendar_id=request.calendar_id,
        timezone_name=tz_name,
        calendar_client=client,
        settings=settings,
        correlation_id=cid,
    )

    if not availability.is_free:
        record_audit_log(
            store=store,
            principal_id=principal_id,
            correlation_id=cid,
            action_type="calendar_clash_blocked",
            sensitivity_level="SYSTEM",
            approval_status="blocked",
            payload_summary={
                "summary": request.summary,
                "conflict_count": len(availability.conflicting_events)
                + len(availability.busy_intervals),
            },
        )
        conflict_names = [e.summary for e in availability.conflicting_events]
        detail_suffix = (
            f" Conflicting events: {', '.join(conflict_names)}."
            if conflict_names
            else ""
        )
        raise CalendarClashError(
            f"Requested time slot overlaps existing schedule commitments.{detail_suffix}",
            conflicting_events=availability.conflicting_events,
            busy_intervals=availability.busy_intervals,
            suggested_slots=availability.suggested_slots,
        )

    sensitivity_level = "SENSITIVE" if det_reasons else "ROUTINE"
    try:
        local_tz = ZoneInfo(tz_name)
    except Exception:
        local_tz = ZoneInfo("UTC")
        tz_name = "UTC"

    local_start_str = utc_start.astimezone(local_tz).strftime("%Y-%m-%d %H:%M %Z")
    local_end_str = utc_end.astimezone(local_tz).strftime("%Y-%m-%d %H:%M %Z")
    preview_lines = [
        f"Event: {request.summary}",
        f"When: {local_start_str} -> {local_end_str}",
        f"Calendar: {request.calendar_id}",
        f"Google Meet: {'Yes' if request.add_google_meet else 'No'}",
    ]
    if cleaned_attendees:
        preview_lines.append(f"Attendees: {', '.join(cleaned_attendees)}")
    if request.location:
        preview_lines.append(f"Location: {request.location}")
    if request.description:
        preview_lines.append(f"Agenda: {request.description}")

    approval = store.create_approval_item(
        principal_id=principal_id,
        triaged_email_id=request.triaged_email_id,
        action_type="calendar_create_event",
        sensitivity_level=sensitivity_level,
        status="pending_approval",
        recipient_email=", ".join(cleaned_attendees) if cleaned_attendees else None,
        subject=request.summary,
        draft_body="\n".join(preview_lines),
        escalation_note=(
            f"Sensitive category detected: {', '.join(det_reasons)}"
            if det_reasons
            else None
        ),
        correlation_id=cid,
    )
    staged_event = store.create_staged_calendar_event(
        principal_id=principal_id,
        approval_id=approval.id,
        triaged_email_id=request.triaged_email_id,
        calendar_id=request.calendar_id,
        summary=request.summary,
        description=request.description,
        location=request.location,
        start_time=utc_start,
        end_time=utc_end,
        timezone=tz_name,
        attendees=cleaned_attendees,
        add_google_meet=request.add_google_meet,
        freebusy_checked_at=availability.checked_at,
    )
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="calendar_event_staged",
        sensitivity_level=sensitivity_level,
        approval_status="pending_approval",
        payload_summary={
            "approval_id": approval.id,
            "staged_event_id": staged_event.id,
            "summary": request.summary,
            "attendees_count": len(cleaned_attendees),
            "add_google_meet": request.add_google_meet,
        },
    )
    logger.info(
        "Staged clash-free calendar event for principal approval",
        extra={
            "principal_id": str(principal_id),
            "approval_id": approval.id,
            "staged_event_id": staged_event.id,
        },
    )
    return CalendarStageOutcome(
        approval_item=approval,
        staged_event=staged_event,
        availability=availability,
    )


def list_staged_calendar_events(
    store: EAStore,
    principal_id: UUID,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[StagedCalendarEvent]:
    """List staged calendar events scoped to principal_id."""
    return store.list_staged_calendar_events(principal_id, limit=limit, offset=offset)


def create_prep_note(
    store: EAStore,
    principal_id: UUID,
    payload: MeetingPrepNoteCreate,
    *,
    correlation_id: UUID | None = None,
) -> MeetingPrepNote:
    """Create a meeting prep note / reminder for the principal."""
    cid = correlation_id or uuid.UUID(get_correlation_id())
    note = store.create_prep_note(
        principal_id,
        google_event_id=payload.google_event_id,
        event_summary=payload.event_summary.strip(),
        event_start=payload.event_start,
        prep_notes=payload.prep_notes.strip(),
        reminder_at=payload.reminder_at,
        correlation_id=cid,
    )
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="prep_note_created",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary={
            "prep_note_id": note.id,
            "event_summary": note.event_summary,
        },
    )
    return note


def list_prep_notes(
    store: EAStore,
    principal_id: UUID,
    *,
    status: PrepNoteStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[MeetingPrepNote]:
    """List meeting prep notes scoped to principal_id."""
    return store.list_prep_notes(
        principal_id, status=status, limit=limit, offset=offset
    )


def update_prep_note_status(
    store: EAStore,
    principal_id: UUID,
    note_id: int,
    status: PrepNoteStatus,
    *,
    correlation_id: UUID | None = None,
) -> MeetingPrepNote:
    """Update status of a principal's meeting prep note or raise PrepNoteNotFoundError."""
    updated = store.update_prep_note_status(principal_id, note_id, status)
    if updated is None:
        raise PrepNoteNotFoundError(f"Meeting prep note {note_id} not found")
    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="prep_note_updated",
        sensitivity_level="SYSTEM",
        approval_status=status,
        payload_summary={"prep_note_id": note_id, "status": status},
    )
    return updated
