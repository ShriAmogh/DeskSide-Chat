"""Unit tests for CalendarClarifierAgent and EmailDraftingAgent."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from apps.utils.agents.calendar_clarifier import evaluate_calendar_request
from apps.utils.agents.email_drafter import draft_and_polish_email
from apps.utils.assistant_chat import _format_history_contents, render_templated_reply
from apps.utils.db import DEFAULT_REPLY_TEMPLATES, InMemoryStore
from apps.utils.schemas import AssistantRules, ChatMessage, Principal


def test_calendar_clarifier_asks_for_missing_title_and_duration() -> None:
    start = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)

    res = evaluate_calendar_request(
        user_message="schedule an event for today at 3 30 pm",
        summary="Meeting",
        start_dt=start,
        end_dt=end,
    )

    assert res.needs_clarification is True
    assert "title" in res.missing_fields
    assert "duration" in res.missing_fields
    assert "optional" in res.clarification_question.lower()


def test_calendar_clarifier_proceeds_when_user_skips() -> None:
    start = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=30)

    res = evaluate_calendar_request(
        user_message="just leave it and book",
        recent_user_messages=["schedule an event for today at 3 30 pm"],
        summary="Meeting",
        start_dt=start,
        end_dt=end,
    )

    assert res.needs_clarification is False
    assert res.user_opted_skip is True
    assert res.resolved_summary == "Meeting"
    assert res.resolved_duration_minutes == 30
    assert res.resolved_purpose is None


def test_calendar_clarifier_proceeds_with_explicit_title_and_duration() -> None:
    start = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=45)

    res = evaluate_calendar_request(
        user_message="Title: Product Sync, for 45 mins, leave purpose blank",
        summary="Product Sync",
        start_dt=start,
        end_dt=end,
    )

    assert res.needs_clarification is False
    assert res.resolved_summary == "Product Sync"
    assert res.resolved_duration_minutes == 45


def test_calendar_clarifier_handles_natural_language_an_hour() -> None:
    start = datetime(2026, 12, 15, 10, 30, tzinfo=timezone.utc)
    end = start + timedelta(minutes=60)

    res = evaluate_calendar_request(
        user_message="I want to schedule it for an hour, and the title as Test schedule, Testing my desk side application via Chat",
        recent_user_messages=["schedule an event for today at 4 pm"],
        summary="Test schedule",
        start_dt=start,
        end_dt=end,
        description="Testing my desk side application via Chat",
    )

    assert res.needs_clarification is False
    assert res.resolved_summary == "Test schedule"
    assert res.resolved_duration_minutes == 60


def test_email_drafter_applies_meeting_confirmation_template() -> None:
    rules = AssistantRules(
        principal_id=uuid4(),
        timezone="Asia/Kolkata",
        reply_templates=dict(DEFAULT_REPLY_TEMPLATES),
        updated_at=datetime.now(timezone.utc),
    )
    principal = Principal(
        id=rules.principal_id,
        email="amogh@example.com",
        display_name="Amogh Arora",
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )

    res = draft_and_polish_email(
        raw_body="regarding the confirmation of the meeting for 3 30pm today",
        subject="Meeting Confirmation",
        recipient_email="theunstoppable@gmail.com",
        rules=rules,
        gemini_client=None,
    )

    assert res.template_key == "meeting_confirmation"
    assert "3:30 PM today" in res.polished_body

    rendered = render_templated_reply(
        body_text=res.polished_body,
        rules=rules,
        sender_name=None,
        sender_email="theunstoppable@gmail.com",
        principal=principal,
        template_name=res.template_key,
    )
    assert rendered.startswith("Hi Theunstoppable,")
    assert "Best regards,\nAmogh Arora" in rendered


def test_format_history_contents_includes_live_approval_status() -> None:
    store = InMemoryStore()
    principal = store.upsert_principal(email="founder@example.com", display_name="Founder")
    approval = store.create_approval_item(
        principal_id=principal.id,
        triaged_email_id=None,
        action_type="calendar_create_event",
        sensitivity_level="ROUTINE",
        status="pending_approval",
        subject="Backend Dev meeting",
        draft_body="Start: 6:00 PM",
        correlation_id=uuid4(),
    )
    store.update_approval_item(principal.id, approval.id, status="executed")

    history = [
        ChatMessage(
            id=1,
            principal_id=principal.id,
            role="assistant",
            content="Status: Pending Approval. Please click Approve.",
            approval_id=approval.id,
            correlation_id=uuid4(),
            created_at=datetime.now(timezone.utc),
        )
    ]

    contents = _format_history_contents(
        history,
        "What's on my calendar today?",
        store=store,
        principal_id=principal.id,
    )
    rendered_history = contents[0].parts[0].text
    assert f"Live Approval #{approval.id}" in rendered_history
    assert "Current Status: executed" in rendered_history
    assert "Approved & Created in Google Calendar" in rendered_history
