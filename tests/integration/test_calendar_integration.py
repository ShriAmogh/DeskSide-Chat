"""Integration tests for Phase 2 Google Calendar API routes, clash gating, chat tools, and Daily Brief."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from apps.utils.crypto import encrypt_token
from apps.utils.db import InMemoryStore
from apps.utils.schemas import AssistantRulesUpdate, BusyInterval, Principal
from tests.conftest import MockCalendarClient


@dataclass
class _FakeFunctionCall:
    name: str
    args: dict[str, Any]


@dataclass
class _FakeResponse:
    text: str | None = None
    function_calls: list[_FakeFunctionCall] | None = None


class _ToolScriptingGeminiClient:
    def __init__(self, handler) -> None:
        self._handler = handler
        self.models = self

    def generate_content(self, *, model: str, contents: Any, config: Any) -> _FakeResponse:
        return self._handler(contents, config)


def test_missing_calendar_scopes_returns_403_calendar_scope_missing(
    client_a,
    principal_a: Principal,
    store: InMemoryStore,
    fernet_key: str,
    fake_calendar: MockCalendarClient,
) -> None:
    # Downgrade principal_a's stored OAuth connection to Gmail-only scopes
    store.upsert_oauth_connection(
        principal_id=principal_a.id,
        provider="google",
        google_email=principal_a.email,
        scopes=["https://www.googleapis.com/auth/gmail.readonly", "openid", "email"],
        encrypted_access_token=encrypt_token("ya29.fake-access-token-a", key=fernet_key),
        encrypted_refresh_token=encrypt_token("1//fake-refresh-token-a", key=fernet_key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )

    me = client_a.get("/api/v1/auth/me").json()
    assert me["google_connected"] is True
    assert me["calendar_connected"] is False

    ev_resp = client_a.get("/api/v1/calendar/events")
    assert ev_resp.status_code == 403
    assert ev_resp.json()["code"] == "calendar_scope_missing"

    fb_resp = client_a.post(
        "/api/v1/calendar/freebusy",
        json={
            "start_time": "2026-12-16T09:00:00Z",
            "end_time": "2026-12-16T09:30:00Z",
        },
    )
    assert fb_resp.status_code == 403
    assert fb_resp.json()["code"] == "calendar_scope_missing"

    stage_resp = client_a.post(
        "/api/v1/calendar/stage",
        json={
            "summary": "Demo Call",
            "start_time": "2026-12-16T09:00:00Z",
            "end_time": "2026-12-16T09:30:00Z",
        },
    )
    assert stage_resp.status_code == 403
    assert stage_resp.json()["code"] == "calendar_scope_missing"
    assert fake_calendar.inserted_events == []


def test_calendar_stage_blocks_clash_with_409_and_suggested_slots(
    client_a,
    fake_calendar: MockCalendarClient,
) -> None:
    start = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc)
    fake_calendar.add_event(
        event_id="existing-1",
        summary="Quarterly OKR Review",
        start_time=start,
        end_time=start + timedelta(hours=1),
    )

    fb_resp = client_a.post(
        "/api/v1/calendar/freebusy",
        json={"start_time": start.isoformat(), "end_time": end.isoformat()},
    )
    assert fb_resp.status_code == 200
    fb_data = fb_resp.json()
    assert fb_data["is_free"] is False
    assert len(fb_data["conflicting_events"]) == 1
    assert len(fb_data["suggested_slots"]) >= 1

    stage_resp = client_a.post(
        "/api/v1/calendar/stage",
        json={
            "summary": "Candidate Interview",
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "attendees": ["candidate@example.com"],
            "add_google_meet": True,
        },
    )
    assert stage_resp.status_code == 409
    clash_data = stage_resp.json()
    assert clash_data["conflicting_events"][0]["summary"] == "Quarterly OKR Review"
    assert len(clash_data["suggested_slots"]) >= 1
    assert fake_calendar.inserted_events == []
    assert client_a.get("/api/v1/approvals").json() == []


def test_calendar_approval_gate_403_and_happy_path_approve_then_execute(
    client_a,
    principal_a: Principal,
    fake_calendar: MockCalendarClient,
) -> None:
    start = datetime(2026, 12, 16, 11, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 16, 11, 30, tzinfo=timezone.utc)

    stage_resp = client_a.post(
        "/api/v1/calendar/stage",
        json={
            "summary": "Customer Discovery Call",
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
            "timezone": "Asia/Kolkata",
            "description": "Walk through product onboarding.",
            "attendees": ["alex@customer.com"],
            "add_google_meet": True,
        },
    )
    assert stage_resp.status_code == 200
    staged_payload = stage_resp.json()
    approval_id = staged_payload["approval_item"]["id"]
    assert staged_payload["approval_item"]["action_type"] == "calendar_create_event"
    assert staged_payload["approval_item"]["status"] == "pending_approval"
    assert staged_payload["staged_event"]["add_google_meet"] is True
    assert fake_calendar.inserted_events == []

    # Enriched GET /api/v1/approvals exposes staged_event
    approvals = client_a.get("/api/v1/approvals").json()
    assert len(approvals) == 1
    assert approvals[0]["staged_event"]["summary"] == "Customer Discovery Call"

    # Attempting to execute before approval MUST return 403 and NEVER call insert_event
    blocked = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert blocked.status_code == 403
    assert fake_calendar.inserted_events == []

    # Approve -> still not inserted until execute
    approve_resp = client_a.post(f"/api/v1/approvals/{approval_id}/approve", json={})
    assert approve_resp.status_code == 200
    assert approve_resp.json()["status"] == "approved"
    assert approve_resp.json()["approved_by"] == str(principal_a.id)
    assert fake_calendar.inserted_events == []

    # Execute -> calls insert_event once with Google Meet & sendUpdates='all'
    exec_resp = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert exec_resp.status_code == 200
    exec_data = exec_resp.json()
    assert exec_data["status"] == "executed"
    assert exec_data["staged_event"]["google_event_id"] == "gcal-ev-1"
    assert exec_data["staged_event"]["meet_link"] is not None
    assert exec_data["staged_event"]["html_link"] is not None
    assert len(fake_calendar.inserted_events) == 1
    assert fake_calendar.inserted_events[0]["add_google_meet"] is True
    assert fake_calendar.inserted_events[0]["send_updates"] == "all"

    # Re-executing is blocked with 403 and never double-creates
    re_exec = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert re_exec.status_code == 403
    assert len(fake_calendar.inserted_events) == 1

    logs = client_a.get("/api/v1/audit-logs").json()
    action_types = {entry["action_type"] for entry in logs}
    assert {
        "calendar_event_staged",
        "approval_gate_blocked",
        "approval_approved",
        "calendar_event_committed",
    } <= action_types


def test_calendar_execute_rechecks_clash_and_returns_409_if_slot_became_busy(
    client_a,
    fake_calendar: MockCalendarClient,
) -> None:
    start = datetime(2026, 12, 16, 15, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc)

    stage_resp = client_a.post(
        "/api/v1/calendar/stage",
        json={
            "summary": "Design Sync",
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
        },
    )
    assert stage_resp.status_code == 200
    approval_id = stage_resp.json()["approval_item"]["id"]

    assert client_a.post(f"/api/v1/approvals/{approval_id}/approve", json={}).status_code == 200

    # Schedule becomes busy before principal executes
    fake_calendar.extra_busy_intervals.append(BusyInterval(start=start, end=end))
    exec_resp = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert exec_resp.status_code == 409
    assert fake_calendar.inserted_events == []


def test_calendar_permission_toggles_via_rules_endpoint(
    client_a,
    fake_calendar: MockCalendarClient,
) -> None:
    assert (
        client_a.put(
            "/api/v1/rules",
            json=AssistantRulesUpdate(
                access_permissions={"calendar_read": True, "calendar_write": False}
            ).model_dump(exclude_none=True),
        ).status_code
        == 200
    )

    assert client_a.get("/api/v1/calendar/events").status_code == 200
    stage_blocked = client_a.post(
        "/api/v1/calendar/stage",
        json={
            "summary": "Blocked Event",
            "start_time": "2026-12-16T16:00:00Z",
            "end_time": "2026-12-16T16:30:00Z",
        },
    )
    assert stage_blocked.status_code == 403
    assert stage_blocked.json()["code"] == "calendar_permission_disabled"
    assert fake_calendar.inserted_events == []

    assert (
        client_a.put(
            "/api/v1/rules",
            json=AssistantRulesUpdate(
                access_permissions={"calendar_read": False, "calendar_write": False}
            ).model_dump(exclude_none=True),
        ).status_code
        == 200
    )
    read_blocked = client_a.get("/api/v1/calendar/events")
    assert read_blocked.status_code == 403
    assert read_blocked.json()["code"] == "calendar_permission_disabled"


def test_calendar_tenant_isolation_and_prep_notes_crud(
    client_a,
    client_b,
    fake_calendar: MockCalendarClient,
) -> None:
    start = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 16, 12, 30, tzinfo=timezone.utc)
    staged = client_a.post(
        "/api/v1/calendar/stage",
        json={
            "summary": "Private Board Prep",
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
        },
    ).json()
    a_approval_id = staged["approval_item"]["id"]

    note_resp = client_a.post(
        "/api/v1/calendar/prep-notes",
        json={
            "event_summary": "Private Board Prep",
            "prep_notes": "Review ARR bridge before call.",
            "event_start": start.isoformat(),
        },
    )
    assert note_resp.status_code == 200
    a_note_id = note_resp.json()["id"]

    # principal_b sees none of principal_a's staged events or prep notes
    assert client_b.get("/api/v1/calendar/staged").json() == []
    assert client_b.get("/api/v1/calendar/prep-notes").json() == []

    # principal_b cannot approve, reject, execute, or patch principal_a's resources
    assert client_b.post(f"/api/v1/approvals/{a_approval_id}/approve", json={}).status_code == 404
    assert client_b.post(f"/api/v1/approvals/{a_approval_id}/execute").status_code == 404
    assert (
        client_b.patch(
            f"/api/v1/calendar/prep-notes/{a_note_id}",
            json={"status": "completed"},
        ).status_code
        == 404
    )
    assert fake_calendar.inserted_events == []

    # principal_a can update their own prep note
    patched = client_a.patch(
        f"/api/v1/calendar/prep-notes/{a_note_id}",
        json={"status": "completed"},
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "completed"


def test_chat_calendar_tool_loop_checks_schedule_stages_and_saves_prep_note(
    client_a,
    app,
    fake_calendar: MockCalendarClient,
) -> None:
    step = {"n": 0}

    def calendar_chat_script(contents: Any, _config: Any) -> _FakeResponse:
        step["n"] += 1
        if step["n"] == 1:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="list_calendar_events",
                        args={"days_ahead": 3},
                    )
                ]
            )
        if step["n"] == 2:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="check_calendar_availability",
                        args={
                            "start_time": "2026-12-17T10:00:00Z",
                            "end_time": "2026-12-17T10:30:00Z",
                        },
                    )
                ]
            )
        if step["n"] == 3:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="stage_calendar_event",
                        args={
                            "summary": "Investor Intro",
                            "start_time": "2026-12-17T10:00:00Z",
                            "end_time": "2026-12-17T10:30:00Z",
                            "attendees": ["vc@fund.com"],
                            "add_google_meet": True,
                        },
                    ),
                    _FakeFunctionCall(
                        name="save_meeting_prep_note",
                        args={
                            "event_summary": "Investor Intro",
                            "prep_notes": "Prepare deck link and Q4 retention numbers.",
                        },
                    ),
                ]
            )
        return _FakeResponse(
            text="I checked your schedule, staged 'Investor Intro' with Google Meet for your approval, and saved a prep note."
        )

    app.state.gemini_client = _ToolScriptingGeminiClient(calendar_chat_script)

    resp = client_a.post(
        "/api/v1/chat/message",
        json={"message": "Check my schedule and book Investor Intro tomorrow 10:00-10:30 UTC with vc@fund.com on Meet, plus add a prep note."},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["approval_item"] is not None
    assert payload["approval_item"]["action_type"] == "calendar_create_event"
    assert payload["approval_item"]["status"] == "pending_approval"
    assert payload["approval_item"]["staged_event"]["summary"] == "Investor Intro"
    assert payload["approval_item"]["staged_event"]["add_google_meet"] is True
    assert fake_calendar.inserted_events == []
    assert len(fake_calendar.list_events_calls) >= 2
    assert len(fake_calendar.query_freebusy_calls) >= 1

    notes = client_a.get("/api/v1/calendar/prep-notes").json()
    assert len(notes) == 1
    assert notes[0]["event_summary"] == "Investor Intro"


def test_daily_brief_includes_todays_events_and_prep_notes(
    client_a,
    principal_a: Principal,
    store: InMemoryStore,
    fernet_key: str,
    fake_calendar: MockCalendarClient,
) -> None:
    now_utc = datetime.now(timezone.utc)
    fake_calendar.add_event(
        event_id="today-ev-1",
        summary="Leadership Standup",
        start_time=now_utc,
        end_time=now_utc + timedelta(minutes=30),
        meet_link="https://meet.google.com/standup",
    )
    client_a.post(
        "/api/v1/calendar/prep-notes",
        json={
            "event_summary": "Leadership Standup",
            "prep_notes": "Share hiring updates.",
        },
    )

    brief = client_a.get("/api/v1/brief/daily")
    assert brief.status_code == 200
    bdata = brief.json()
    assert bdata["calendar_connected"] is True
    assert bdata["calendar_phase_2_notice"] is None
    assert len(bdata["todays_events"]) >= 1
    assert bdata["todays_events"][0]["summary"] == "Leadership Standup"
    assert len(bdata["upcoming_prep_notes"]) == 1
    assert bdata["counts"]["todays_events"] >= 1
    assert bdata["counts"]["active_prep_notes"] == 1

    # When Calendar scopes are absent, Daily Brief still succeeds safely without breaking
    store.upsert_oauth_connection(
        principal_id=principal_a.id,
        provider="google",
        google_email=principal_a.email,
        scopes=["https://www.googleapis.com/auth/gmail.readonly", "openid", "email"],
        encrypted_access_token=encrypt_token("ya29.fake-access-token-a", key=fernet_key),
        encrypted_refresh_token=encrypt_token("1//fake-refresh-token-a", key=fernet_key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )
    # Remove injected override so brief checks stored scopes safely
    client_a.app.state.calendar_client = None
    brief_no_cal = client_a.get("/api/v1/brief/daily")
    assert brief_no_cal.status_code == 200
    assert brief_no_cal.json()["calendar_connected"] is False
    assert brief_no_cal.json()["todays_events"] == []
    assert brief_no_cal.json()["calendar_phase_2_notice"] is not None
