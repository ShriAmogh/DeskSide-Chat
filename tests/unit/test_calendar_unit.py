"""Unit tests for Phase 2 Google Calendar scopes, clash-free staging, guardrails, permissions, and REST client."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from apps.utils.approvals_service import approve_item, execute_approved_item
from apps.utils.calendar_client import CalendarClient
from apps.utils.calendar_service import (
    CalendarClashError,
    CalendarPermissionError,
    PrepNoteNotFoundError,
    check_availability_and_slots,
    create_prep_note,
    list_upcoming_events,
    stage_calendar_event,
    update_prep_note_status,
)
from apps.utils.crypto import encrypt_token, generate_fernet_key
from apps.utils.db import InMemoryStore
from apps.utils.google_oauth import (
    CALENDAR_EVENTS_SCOPE,
    CALENDAR_READONLY_SCOPE,
    CalendarScopeError,
    GOOGLE_OAUTH_SCOPES,
    has_calendar_scopes,
    require_calendar_scopes,
)
from apps.utils.guardrails import ApprovalGateError, GuardrailError
from apps.utils.schemas import (
    AssistantRulesUpdate,
    BusyInterval,
    CalendarStageRequest,
    MeetingPrepNoteCreate,
)
from tests.conftest import MockCalendarClient


def _seed_principal(
    store: InMemoryStore,
    email: str = "founder@example.com",
    *,
    scopes: list[str] | None = None,
):
    key = generate_fernet_key()
    principal = store.upsert_principal(email, "Founder")
    store.get_or_create_rules(principal.id)
    store.upsert_oauth_connection(
        principal_id=principal.id,
        provider="google",
        google_email=email,
        scopes=scopes if scopes is not None else list(GOOGLE_OAUTH_SCOPES),
        encrypted_access_token=encrypt_token("ya29.unit-access", key=key),
        encrypted_refresh_token=encrypt_token("1//unit-refresh", key=key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )
    return principal


def test_calendar_scopes_detection_and_missing_scope_error() -> None:
    assert has_calendar_scopes(["openid", "email"]) == (False, False)
    assert has_calendar_scopes([CALENDAR_READONLY_SCOPE]) == (True, False)
    assert has_calendar_scopes([CALENDAR_EVENTS_SCOPE]) == (True, True)

    store = InMemoryStore()
    gmail_only_principal = _seed_principal(
        store,
        "gmailonly@example.com",
        scopes=["https://www.googleapis.com/auth/gmail.readonly", "openid", "email"],
    )

    with pytest.raises(CalendarScopeError):
        require_calendar_scopes(store, gmail_only_principal.id, write=False)

    cal = MockCalendarClient()
    with pytest.raises(CalendarScopeError):
        list_upcoming_events(store, gmail_only_principal.id, calendar_client=cal)

    readonly_principal = _seed_principal(
        store,
        "calreadonly@example.com",
        scopes=["https://www.googleapis.com/auth/gmail.readonly", CALENDAR_READONLY_SCOPE],
    )
    require_calendar_scopes(store, readonly_principal.id, write=False)
    with pytest.raises(CalendarScopeError):
        require_calendar_scopes(store, readonly_principal.id, write=True)


def test_check_availability_always_calls_events_list_and_freebusy_and_suggests_slots() -> None:
    store = InMemoryStore()
    principal = _seed_principal(store)
    cal = MockCalendarClient()

    # 10:00 - 11:00 UTC (15:30 - 16:30 IST, within working hours) is busy
    slot_start = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    slot_end = datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc)
    cal.add_event(
        event_id="ev-busy",
        summary="Board Sync",
        start_time=slot_start,
        end_time=slot_start + timedelta(hours=1),
    )
    # Transparent all-day holiday event should NOT block
    cal.add_event(
        event_id="ev-holiday",
        summary="Optional Holiday",
        start_time=datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 12, 17, 0, 0, tzinfo=timezone.utc),
        is_all_day=True,
        transparency="transparent",
    )

    avail = check_availability_and_slots(
        store,
        principal.id,
        start_time=slot_start,
        end_time=slot_end,
        calendar_client=cal,
    )
    assert len(cal.list_events_calls) >= 1
    assert len(cal.query_freebusy_calls) >= 1
    assert avail.is_free is False
    assert [e.id for e in avail.conflicting_events] == ["ev-busy"]
    assert len(avail.suggested_slots) >= 1
    for suggestion in avail.suggested_slots:
        assert suggestion.start_time >= slot_start + timedelta(minutes=30)


def test_stage_calendar_event_blocks_clash_and_never_auto_inserts() -> None:
    store = InMemoryStore()
    principal = _seed_principal(store)
    cal = MockCalendarClient()

    slot_start = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
    slot_end = datetime(2026, 12, 16, 9, 30, tzinfo=timezone.utc)
    cal.extra_busy_intervals.append(BusyInterval(start=slot_start, end=slot_end))

    with pytest.raises(CalendarClashError) as exc_info:
        stage_calendar_event(
            store,
            principal.id,
            CalendarStageRequest(
                summary="Investor Catchup",
                start_time=slot_start,
                end_time=slot_end,
                attendees=["investor@vc.example.com"],
                add_google_meet=True,
            ),
            calendar_client=cal,
        )

    assert len(exc_info.value.busy_intervals) == 1
    assert len(exc_info.value.suggested_slots) >= 1
    assert cal.inserted_events == []
    assert store.list_approval_items(principal.id) == []
    assert store.list_staged_calendar_events(principal.id) == []
    assert any(
        log.action_type == "calendar_clash_blocked"
        for log in store.list_audit_logs(principal.id)
    )


def test_confidential_email_isolation_blocks_external_calendar_description() -> None:
    store = InMemoryStore()
    principal = _seed_principal(store)
    cal = MockCalendarClient()

    sensitive_email = store.create_triaged_email(
        principal_id=principal.id,
        gmail_message_id="sens-1",
        gmail_thread_id="t-sens-1",
        sender_email="cfo@company.com",
        sender_name="CFO",
        subject="Q4 Payroll & Wire Instructions",
        redacted_summary="Sensitive payroll discussion",
        received_at=datetime.now(timezone.utc),
        classification="SENSITIVE",
        sensitivity_reasons=["financial_payment"],
        triage_status="escalated",
        correlation_id=uuid.uuid4(),
    )

    slot_start = datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc)
    slot_end = datetime(2026, 12, 16, 11, 30, tzinfo=timezone.utc)

    with pytest.raises(GuardrailError):
        stage_calendar_event(
            store,
            principal.id,
            CalendarStageRequest(
                summary="Follow-up Sync",
                start_time=slot_start,
                end_time=slot_end,
                description="Discuss wire transfer details from CFO email",
                attendees=["external@vendor.com"],
                triaged_email_id=sensitive_email.id,
            ),
            calendar_client=cal,
        )

    # Sensitive keywords in description with external attendees also blocked
    with pytest.raises(GuardrailError):
        stage_calendar_event(
            store,
            principal.id,
            CalendarStageRequest(
                summary="Vendor Call",
                start_time=slot_start,
                end_time=slot_end,
                description="Review NDA and invoice #991",
                attendees=["external@vendor.com"],
            ),
            calendar_client=cal,
        )

    assert cal.inserted_events == []


def test_calendar_read_and_write_permission_toggles() -> None:
    store = InMemoryStore()
    principal = _seed_principal(store)
    cal = MockCalendarClient()
    slot_start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    slot_end = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)

    # Missing keys default to True -> stage succeeds
    outcome = stage_calendar_event(
        store,
        principal.id,
        CalendarStageRequest(summary="Team Standup", start_time=slot_start, end_time=slot_end),
        calendar_client=cal,
    )
    assert outcome.approval_item.status == "pending_approval"

    # Disable calendar_write -> reading works, staging & executing blocked
    store.update_rules(
        principal.id,
        AssistantRulesUpdate(
            access_permissions={"calendar_read": True, "calendar_write": False}
        ),
    )
    assert list_upcoming_events(store, principal.id, calendar_client=cal) == []
    with pytest.raises(CalendarPermissionError):
        stage_calendar_event(
            store,
            principal.id,
            CalendarStageRequest(
                summary="Blocked Write",
                start_time=slot_start + timedelta(hours=1),
                end_time=slot_end + timedelta(hours=1),
            ),
            calendar_client=cal,
        )

    approve_item(store, principal.id, outcome.approval_item.id)
    with pytest.raises(CalendarPermissionError):
        execute_approved_item(
            store, principal.id, outcome.approval_item.id, calendar_client=cal
        )
    assert cal.inserted_events == []

    # Disable calendar_read -> list_upcoming_events & check_availability blocked
    store.update_rules(
        principal.id,
        AssistantRulesUpdate(
            access_permissions={"calendar_read": False, "calendar_write": False}
        ),
    )
    with pytest.raises(CalendarPermissionError):
        list_upcoming_events(store, principal.id, calendar_client=cal)
    with pytest.raises(CalendarPermissionError):
        check_availability_and_slots(
            store, principal.id, start_time=slot_start, end_time=slot_end, calendar_client=cal
        )


def test_approval_gate_and_execute_recheck_clash_for_calendar_event() -> None:
    store = InMemoryStore()
    principal = _seed_principal(store)
    cal = MockCalendarClient()
    slot_start = datetime(2026, 12, 16, 13, 0, tzinfo=timezone.utc)
    slot_end = datetime(2026, 12, 16, 13, 30, tzinfo=timezone.utc)

    outcome = stage_calendar_event(
        store,
        principal.id,
        CalendarStageRequest(
            summary="Product Design Review",
            start_time=slot_start,
            end_time=slot_end,
            attendees=["designer@example.com"],
            add_google_meet=True,
        ),
        calendar_client=cal,
    )
    approval_id = outcome.approval_item.id
    assert cal.inserted_events == []

    # Unapproved execute MUST raise ApprovalGateError (403)
    with pytest.raises(ApprovalGateError):
        execute_approved_item(store, principal.id, approval_id, calendar_client=cal)
    assert cal.inserted_events == []

    # Approve while free
    approved = approve_item(store, principal.id, approval_id)
    assert approved.status == "approved"
    assert approved.approved_by == principal.id

    # Simulate another meeting appearing before execute -> execute MUST block with CalendarClashError
    cal.add_event(
        event_id="sudden-clash",
        summary="Urgent Exec Sync",
        start_time=slot_start,
        end_time=slot_end,
    )
    with pytest.raises(CalendarClashError):
        execute_approved_item(store, principal.id, approval_id, calendar_client=cal)
    assert cal.inserted_events == []
    failed_item = store.get_approval_item(principal.id, approval_id)
    assert failed_item is not None and failed_item.status == "failed"

    # Stage & approve a new free slot -> execute succeeds & inserts once with Meet + sendUpdates
    free_start = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
    free_end = datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc)
    outcome2 = stage_calendar_event(
        store,
        principal.id,
        CalendarStageRequest(
            summary="Architecture Sync",
            start_time=free_start,
            end_time=free_end,
            attendees=["lead@example.com"],
            add_google_meet=True,
        ),
        calendar_client=cal,
    )
    approve_item(store, principal.id, outcome2.approval_item.id)
    executed = execute_approved_item(
        store, principal.id, outcome2.approval_item.id, calendar_client=cal
    )
    assert executed.status == "executed"
    assert len(cal.inserted_events) == 1
    assert cal.inserted_events[0]["add_google_meet"] is True
    assert cal.inserted_events[0]["send_updates"] == "all"
    staged_row = store.get_staged_calendar_event_by_approval(
        principal.id, outcome2.approval_item.id
    )
    assert staged_row is not None
    assert staged_row.google_event_id == "gcal-ev-1"
    assert staged_row.meet_link is not None
    assert staged_row.html_link is not None


def test_prep_notes_tenant_isolation_unit() -> None:
    store = InMemoryStore()
    principal_a = _seed_principal(store, "a@example.com")
    principal_b = _seed_principal(store, "b@example.com")

    note = create_prep_note(
        store,
        principal_a.id,
        MeetingPrepNoteCreate(
            event_summary="Board Prep",
            prep_notes="Bring Q4 metrics slide",
        ),
    )
    assert note.status == "active"

    with pytest.raises(PrepNoteNotFoundError):
        update_prep_note_status(store, principal_b.id, note.id, "completed")

    completed = update_prep_note_status(store, principal_a.id, note.id, "completed")
    assert completed.status == "completed"


def test_calendar_client_http_payload_serialization() -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.url.path.endswith("/freeBusy"):
            return httpx.Response(
                200,
                json={
                    "calendars": {
                        "primary": {
                            "busy": [
                                {
                                    "start": "2026-12-16T09:00:00Z",
                                    "end": "2026-12-16T09:30:00Z",
                                }
                            ]
                        }
                    }
                },
            )
        if request.method == "POST" and "/calendars/primary/events" in request.url.path:
            payload = json.loads(request.content.decode("utf-8"))
            assert request.url.params.get("conferenceDataVersion") == "1"
            assert request.url.params.get("sendUpdates") == "all"
            assert payload["conferenceData"]["createRequest"]["conferenceSolutionKey"]["type"] == "hangoutsMeet"
            return httpx.Response(
                200,
                json={
                    "id": "real-shape-ev-1",
                    "summary": payload["summary"],
                    "start": payload["start"],
                    "end": payload["end"],
                    "status": "confirmed",
                    "htmlLink": "https://calendar.google.com/event?eid=123",
                    "hangoutLink": "https://meet.google.com/xyz-abcd-efg",
                    "attendees": payload["attendees"],
                },
            )
        return httpx.Response(200, json={"items": []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = CalendarClient(access_token="ya29.mock", http_client=http_client)

    fb = client.query_freebusy(
        datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
    )
    assert len(fb.busy_intervals) == 1

    created = client.insert_event(
        summary="Partner Sync",
        start_time=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
        end_time=datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc),
        timezone="Asia/Kolkata",
        attendees=["partner@example.com"],
        add_google_meet=True,
    )
    assert created.id == "real-shape-ev-1"
    assert created.meet_link == "https://meet.google.com/xyz-abcd-efg"
    assert created.html_link == "https://calendar.google.com/event?eid=123"
    assert len(captured_requests) == 2
