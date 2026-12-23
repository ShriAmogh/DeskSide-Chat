"""Integration tests for the conversational DeskSide Chat tool loop."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from apps.utils.db import InMemoryStore
from apps.utils.gmail_client import GmailParsedMessage
from apps.utils.schemas import AssistantRulesUpdate, Principal
from tests.conftest import MockGmailClient


@dataclass
class _FakeFunctionCall:
    name: str
    args: dict[str, Any]


@dataclass
class _FakeResponse:
    text: str | None = None
    function_calls: list[_FakeFunctionCall] | None = None


class _ToolScriptingGeminiClient:
    """Mocked google-genai client that simulates tool-calling turns deterministically."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self.models = self

    def generate_content(self, *, model: str, contents: Any, config: Any) -> _FakeResponse:
        return self._handler(contents, config)


def _seed_today_and_old_emails(fake_gmail: MockGmailClient, recipient: str) -> None:
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=2)

    fake_gmail.add_message(
        GmailParsedMessage(
            message_id="today-1",
            thread_id="thread-today-1",
            history_id="201",
            sender_email="alex@partner.com",
            sender_name="Alex Rivera",
            recipient_email=recipient,
            subject="Schedule for Q4 Board Review",
            received_at=now,
            snippet="Can you confirm when the Q4 Board Review is scheduled?",
            body_text="Hi, can you confirm when the Q4 Board Review is scheduled?",
            label_ids=["INBOX"],
        ),
        history_id="201",
    )
    fake_gmail.add_message(
        GmailParsedMessage(
            message_id="today-2",
            thread_id="thread-today-2",
            history_id="202",
            sender_email="billing@vendor.com",
            sender_name="Vendor Billing",
            recipient_email=recipient,
            subject="Invoice #8842 Payment Due",
            received_at=now,
            snippet="Please wire $2,000 for Invoice #8842.",
            body_text="Please pay Invoice #8842 via wire transfer.",
            label_ids=["INBOX"],
        ),
        history_id="202",
    )
    fake_gmail.add_message(
        GmailParsedMessage(
            message_id="old-1",
            thread_id="thread-old-1",
            history_id="199",
            sender_email="old@example.com",
            sender_name="Old Sender",
            recipient_email=recipient,
            subject="Last Week Summary",
            received_at=yesterday,
            snippet="Notes from earlier.",
            body_text="Notes from earlier.",
            label_ids=["INBOX"],
        ),
        history_id="199",
    )


def test_chat_lists_todays_emails_and_stages_templated_reply_until_approved(
    client_a,
    app,
    principal_a: Principal,
    store: InMemoryStore,
    fake_gmail: MockGmailClient,
) -> None:
    _seed_today_and_old_emails(fake_gmail, principal_a.email)

    # Configure custom salutation & signature template for principal_a
    client_a.put(
        "/api/v1/rules",
        json=AssistantRulesUpdate(
            reply_templates={
                "salutation": "Dear {recipient_name},",
                "signature": "Warm regards,\n{principal_name}",
            }
        ).model_dump(exclude_none=True),
    )

    turn_step = {"count": 0}

    def gemini_script(contents: Any, _config: Any) -> _FakeResponse:
        turn_step["count"] += 1
        # Turn 1: user asks "list top 5 todays email"
        if turn_step["count"] == 1:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="list_emails",
                        args={"limit": 5, "today_only": True, "subjects_only": True},
                    )
                ]
            )
        if turn_step["count"] == 2:
            # Extract subjects returned by tool response
            last_parts = contents[-1].parts
            resp_data = last_parts[0].function_response.response
            subjects = "\n".join(
                f"{e['index']}. {e['subject']}" for e in resp_data["emails"]
            )
            return _FakeResponse(text=subjects)

        # Turn 2: user asks to reply to #1
        if turn_step["count"] == 3:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="stage_reply_draft",
                        args={
                            "email_selector": "#1",
                            "reply_message": "The schedule for this is set for tomorrow.",
                        },
                    )
                ]
            )
        last_parts = contents[-1].parts
        resp_data = last_parts[0].function_response.response
        return _FakeResponse(
            text=(
                f"Here is the draft prepared for your approval:\n\n"
                f"To: {resp_data['to']}\n"
                f"Subject: {resp_data['subject']}\n\n"
                f"{resp_data['final_email_preview']}"
            )
        )

    app.state.gemini_client = _ToolScriptingGeminiClient(gemini_script)

    # 1. List top 5 today's emails (subjects only, excludes yesterday's email)
    resp1 = client_a.post(
        "/api/v1/chat/message",
        json={"message": "list top 5 todays email"},
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert "Schedule for Q4 Board Review" in data1["assistant_message"]["content"]
    assert "Invoice #8842 Payment Due" in data1["assistant_message"]["content"]
    assert "Last Week Summary" not in data1["assistant_message"]["content"]
    assert len(data1["assistant_message"]["email_refs"]) == 2

    # 2. Reply to #1 -> stages draft with salutation + body + signature, NEVER sends yet
    resp2 = client_a.post(
        "/api/v1/chat/message",
        json={"message": "reply to #1, that the schedule for this is set for tomorrow"},
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    approval = data2["approval_item"]
    assert approval is not None
    assert approval["status"] == "pending_approval"
    assert approval["recipient_email"] == "alex@partner.com"
    assert "Dear Alex," in approval["draft_body"]
    assert "The schedule for this is set for tomorrow." in approval["draft_body"]
    assert "Warm regards," in approval["draft_body"]
    assert len(fake_gmail.created_drafts) == 1
    assert fake_gmail.sent_drafts == []

    # Attempting to execute before approval MUST fail with 403
    blocked = client_a.post(f"/api/v1/approvals/{approval['id']}/execute")
    assert blocked.status_code == 403
    assert fake_gmail.sent_drafts == []

    # 3. Principal approves and sends -> Gmail draft is sent!
    assert client_a.post(f"/api/v1/approvals/{approval['id']}/approve", json={}).status_code == 200
    sent_resp = client_a.post(f"/api/v1/approvals/{approval['id']}/execute")
    assert sent_resp.status_code == 200
    assert sent_resp.json()["status"] == "executed"
    assert fake_gmail.sent_drafts == [approval["gmail_draft_id"]]

    # History endpoint reflects executed status on linked approval
    hist = client_a.get("/api/v1/chat/messages").json()
    assert len(hist["messages"]) == 4
    assert hist["approvals"][str(approval["id"])]["status"] == "executed"


def test_chat_blocks_auto_draft_for_sensitive_payment_email(
    client_a,
    app,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
) -> None:
    _seed_today_and_old_emails(fake_gmail, principal_a.email)

    step = {"n": 0}

    def sensitive_script(_contents: Any, _config: Any) -> _FakeResponse:
        step["n"] += 1
        if step["n"] == 1:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="stage_reply_draft",
                        args={
                            "email_selector": "Invoice #8842",
                            "reply_message": "Approved, paying now.",
                        },
                    )
                ]
            )
        return _FakeResponse(
            text="Blocked and escalated to Human Checkpoints because this email involves an invoice/payment."
        )

    app.state.gemini_client = _ToolScriptingGeminiClient(sensitive_script)

    resp = client_a.post(
        "/api/v1/chat/message",
        json={"message": "reply to Invoice #8842 saying approved"},
    )
    assert resp.status_code == 200
    approval = resp.json()["approval_item"]
    assert approval is not None
    assert approval["status"] == "escalated"
    assert approval["sensitivity_level"] == "SENSITIVE"
    assert fake_gmail.created_drafts == []
    assert fake_gmail.sent_drafts == []


def test_chat_composes_new_email_without_hijacking_unrelated_inbox_thread(
    client_a,
    app,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
) -> None:
    fake_gmail.add_message(
        GmailParsedMessage(
            message_id="naukri-1",
            thread_id="thread-naukri-1",
            history_id="300",
            sender_email="recommendationnc@naukri.com",
            sender_name="Naukri",
            recipient_email=principal_a.email,
            subject="Amogh Arora, Urgent Requirement for Research Intern",
            received_at=datetime.now(timezone.utc),
            snippet="Job alert",
            body_text="Job alert",
            label_ids=["INBOX"],
        ),
        history_id="300",
    )

    step = {"n": 0}

    def compose_script(contents: Any, _config: Any) -> _FakeResponse:
        step["n"] += 1
        if step["n"] == 1:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="stage_new_email_draft",
                        args={
                            "to_email": "theunstoppablecuber@gmail.com",
                            "subject": "Confirmation of Presence for Award Testing",
                            "message_body": "I am writing to confirm my presence in the upcoming award testing.",
                        },
                    )
                ]
            )
        resp_data = contents[-1].parts[0].function_response.response
        return _FakeResponse(
            text=f"Prepared new draft to {resp_data['to']}:\n{resp_data['final_email_preview']}"
        )

    app.state.gemini_client = _ToolScriptingGeminiClient(compose_script)

    resp = client_a.post(
        "/api/v1/chat/message",
        json={
            "message": 'Create a new email to "theunstoppablecuber@gmail.com" for the presence in award testing.'
        },
    )
    assert resp.status_code == 200
    approval = resp.json()["approval_item"]
    assert approval is not None
    assert approval["status"] == "pending_approval"
    assert approval["recipient_email"] == "theunstoppablecuber@gmail.com"
    assert approval["gmail_thread_id"] is None
    assert "confirm my presence in the upcoming award testing" in approval["draft_body"]
    assert "Best regards," in approval["draft_body"]
    assert fake_gmail.created_drafts[0]["to_email"] == "theunstoppablecuber@gmail.com"
    assert fake_gmail.sent_drafts == []


def test_reply_selector_with_email_address_never_matches_unrelated_com_domain(
    client_a,
    app,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
) -> None:
    fake_gmail.add_message(
        GmailParsedMessage(
            message_id="naukri-1",
            thread_id="thread-naukri-1",
            history_id="300",
            sender_email="recommendationnc@naukri.com",
            sender_name="Naukri",
            recipient_email=principal_a.email,
            subject="Amogh Arora, Urgent Requirement",
            received_at=datetime.now(timezone.utc),
            snippet="Job alert",
            body_text="Job alert",
            label_ids=["INBOX"],
        ),
        history_id="300",
    )

    step = {"n": 0}

    def reply_missing_script(contents: Any, _config: Any) -> _FakeResponse:
        step["n"] += 1
        if step["n"] == 1:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="stage_reply_draft",
                        args={
                            "email_selector": "theunstoppablecuber@gmail.com",
                            "reply_message": "Confirming presence.",
                        },
                    )
                ]
            )
        resp_data = contents[-1].parts[0].function_response.response
        assert resp_data["status"] == "not_found"
        return _FakeResponse(text="No matching email found in inbox.")

    app.state.gemini_client = _ToolScriptingGeminiClient(reply_missing_script)

    resp = client_a.post(
        "/api/v1/chat/message",
        json={"message": "reply to theunstoppablecuber@gmail.com"},
    )
    assert resp.status_code == 200
    assert resp.json()["approval_item"] is None
    assert fake_gmail.created_drafts == []


def test_chat_stream_emits_dynamic_tool_steps_and_done_event(
    client_a,
    app,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
) -> None:
    _seed_today_and_old_emails(fake_gmail, principal_a.email)
    step = {"n": 0}

    def stream_script(contents: Any, _config: Any) -> _FakeResponse:
        step["n"] += 1
        if step["n"] == 1:
            return _FakeResponse(
                function_calls=[
                    _FakeFunctionCall(
                        name="list_emails",
                        args={"limit": 5, "today_only": True, "subjects_only": True},
                    )
                ]
            )
        return _FakeResponse(text="1. Schedule for Q4 Board Review")

    app.state.gemini_client = _ToolScriptingGeminiClient(stream_script)

    resp = client_a.post(
        "/api/v1/chat/stream",
        json={"message": "list top 5 todays email"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")

    import json as _json

    events = []
    for line in resp.text.splitlines():
        if line.startswith("data:"):
            events.append(_json.loads(line[5:].strip()))

    types_seen = [e["type"] for e in events]
    assert "status" in types_seen
    assert "tool_start" in types_seen
    assert "tool_done" in types_seen
    assert types_seen[-1] == "done"
    assert any(
        e.get("tool") == "list_emails" and e.get("label") == "Checking your Gmail inbox..."
        for e in events
        if e["type"] == "tool_start"
    )
    assert "Schedule for Q4 Board Review" in events[-1]["data"]["assistant_message"]["content"]


def test_multi_session_chat_persists_and_isolates_history(
    client_a,
    client_b,
    app,
) -> None:
    app.state.gemini_client = _ToolScriptingGeminiClient(
        lambda contents, _cfg: _FakeResponse(
            text=f"Echo: {contents[-1].parts[0].text}"
        )
    )

    # Create Session 1 and send a message
    s1_resp = client_a.post("/api/v1/chat/sessions", json={})
    assert s1_resp.status_code == 201
    s1_id = s1_resp.json()["id"]

    t1 = client_a.post(
        "/api/v1/chat/message",
        json={"message": "First session hello", "session_id": s1_id},
    )
    assert t1.status_code == 200
    assert t1.json()["session_id"] == s1_id

    # Create Session 2 (Next Chat) and send a different message
    s2_resp = client_a.post("/api/v1/chat/sessions", json={})
    assert s2_resp.status_code == 201
    s2_id = s2_resp.json()["id"]
    assert s2_id != s1_id

    t2 = client_a.post(
        "/api/v1/chat/message",
        json={"message": "Second session hello", "session_id": s2_id},
    )
    assert t2.status_code == 200
    assert t2.json()["session_id"] == s2_id

    # Both sessions are listed for principal A with auto-updated titles
    sessions_resp = client_a.get("/api/v1/chat/sessions")
    assert sessions_resp.status_code == 200
    sessions = sessions_resp.json()
    titles = {s["id"]: s["title"] for s in sessions}
    assert titles[s1_id] == "First session hello"
    assert titles[s2_id] == "Second session hello"

    # Fetching messages for Session 1 only returns Session 1 messages
    h1 = client_a.get(f"/api/v1/chat/messages?session_id={s1_id}")
    assert h1.status_code == 200
    assert [m["content"] for m in h1.json()["messages"] if m["role"] == "user"] == [
        "First session hello"
    ]

    # Principal B cannot see Principal A's sessions
    b_sessions = client_b.get("/api/v1/chat/sessions")
    assert b_sessions.status_code == 200
    assert b_sessions.json() == []
