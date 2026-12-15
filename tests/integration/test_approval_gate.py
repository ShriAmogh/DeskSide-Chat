"""Integration tests for the human-in-the-loop approval gate, triage staging, and tenant isolation."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from apps.utils.db import InMemoryStore
from apps.utils.gmail_client import GmailParsedMessage
from apps.utils.schemas import AssistantRulesUpdate, Principal
from tests.conftest import MockGeminiClient, MockGmailClient


def _make_gmail_message(
    *,
    message_id: str,
    subject: str,
    body_text: str,
    sender_email: str = "partner@example.com",
    recipient_email: str = "principal_a@example.com",
) -> GmailParsedMessage:
    return GmailParsedMessage(
        message_id=message_id,
        thread_id=f"thread-{message_id}",
        history_id="105",
        sender_email=sender_email,
        sender_name="External Partner",
        recipient_email=recipient_email,
        subject=subject,
        received_at=datetime.now(timezone.utc),
        snippet=body_text[:100],
        body_text=body_text,
        label_ids=["INBOX"],
    )


@pytest.mark.parametrize("blocked_status", ["pending_approval", "escalated", "rejected"])
def test_execute_without_approved_status_returns_403_writes_audit_and_never_sends(
    client_a,
    principal_a: Principal,
    store: InMemoryStore,
    fake_gmail: MockGmailClient,
    blocked_status: str,
) -> None:
    item = store.create_approval_item(
        principal_id=principal_a.id,
        triaged_email_id=None,
        action_type="gmail_send_draft",
        sensitivity_level="ROUTINE" if blocked_status != "escalated" else "SENSITIVE",
        status=blocked_status,
        gmail_draft_id="draft-unapproved-1",
        gmail_thread_id="thread-1",
        recipient_email="partner@example.com",
        subject="Re: Follow up",
        draft_body="Draft body",
        correlation_id=uuid.uuid4(),
    )

    resp = client_a.post(f"/api/v1/approvals/{item.id}/execute")
    assert resp.status_code == 403
    assert fake_gmail.sent_drafts == []

    logs = client_a.get("/api/v1/audit-logs").json()
    assert any(
        entry["action_type"] == "approval_gate_blocked"
        and entry["approval_status"] == blocked_status
        for entry in logs
    )


def test_routine_email_sync_does_not_auto_draft_by_default(
    client_a,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
    fake_gemini: MockGeminiClient,
) -> None:
    msg = _make_gmail_message(
        message_id="routine-no-autodraft-1",
        subject="Newsletter digest",
        body_text="Weekly digest from partner.",
    )
    fake_gmail.add_message(msg, history_id="109")

    sync_resp = client_a.post("/api/v1/gmail/sync")
    assert sync_resp.status_code == 200
    sync_data = sync_resp.json()
    assert sync_data["synced_messages"] == 1
    assert sync_data["routine_staged"] == 0
    assert fake_gmail.created_drafts == []
    assert fake_gmail.sent_drafts == []
    assert client_a.get("/api/v1/approvals").json() == []


def test_routine_email_sync_stages_draft_when_auto_draft_enabled(
    client_a,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
    fake_gemini: MockGeminiClient,
) -> None:
    client_a.put(
        "/api/v1/rules",
        json=AssistantRulesUpdate(
            access_permissions={"gmail_read": True, "gmail_draft": True, "auto_draft_routine": True}
        ).model_dump(exclude_none=True),
    )
    msg = _make_gmail_message(
        message_id="routine-sync-1",
        subject="Coffee chat next week?",
        body_text="Hi, would Tuesday at 2 PM work for a quick coffee chat?",
    )
    fake_gmail.add_message(msg, history_id="110")

    sync_resp = client_a.post("/api/v1/gmail/sync")
    assert sync_resp.status_code == 200
    sync_data = sync_resp.json()
    assert sync_data["synced_messages"] == 1
    assert sync_data["routine_staged"] == 1
    assert sync_data["sensitive_escalated"] == 0

    # Safe Prepare Tool called (create_draft), Gated Commit NEVER called (send_draft)
    assert len(fake_gmail.created_drafts) == 1
    assert fake_gmail.sent_drafts == []
    assert len(fake_gemini.calls) == 1

    approvals = client_a.get("/api/v1/approvals").json()
    assert len(approvals) == 1
    assert approvals[0]["status"] == "pending_approval"
    assert approvals[0]["action_type"] == "gmail_send_draft"
    assert approvals[0]["gmail_draft_id"] == fake_gmail.created_drafts[0]["draft_id"]

    logs = client_a.get("/api/v1/audit-logs").json()
    action_types = {entry["action_type"] for entry in logs}
    assert "gmail_draft_staged" in action_types
    assert "gmail_sync_completed" in action_types


def test_sensitive_email_sync_sets_escalated_and_blocks_create_draft(
    client_a,
    fake_gmail: MockGmailClient,
    fake_gemini: MockGeminiClient,
) -> None:
    msg = _make_gmail_message(
        message_id="sensitive-sync-1",
        subject="Invoice #9021 & Wire Transfer Details",
        body_text="Please pay $4,500.00 via wire transfer to our updated bank account.",
    )
    fake_gmail.add_message(msg, history_id="111")

    sync_resp = client_a.post("/api/v1/gmail/sync")
    assert sync_resp.status_code == 200
    sync_data = sync_resp.json()
    assert sync_data["synced_messages"] == 1
    assert sync_data["sensitive_escalated"] == 1
    assert sync_data["routine_staged"] == 0

    # Deterministic sensitivity blocks create_draft, send_draft, AND external Gemini call
    assert fake_gmail.created_drafts == []
    assert fake_gmail.sent_drafts == []
    assert fake_gemini.calls == []

    approvals = client_a.get("/api/v1/approvals").json()
    assert len(approvals) == 1
    assert approvals[0]["status"] == "escalated"
    assert approvals[0]["sensitivity_level"] == "SENSITIVE"
    assert approvals[0]["action_type"] == "gmail_escalated_review"

    logs = client_a.get("/api/v1/audit-logs").json()
    assert any(
        entry["action_type"] == "gmail_escalated"
        and entry["sensitivity_level"] == "SENSITIVE"
        and entry["approval_status"] == "escalated"
        for entry in logs
    )


def test_full_approval_happy_path_approve_then_execute(
    client_a,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
) -> None:
    client_a.put(
        "/api/v1/rules",
        json=AssistantRulesUpdate(
            access_permissions={"gmail_read": True, "gmail_draft": True, "auto_draft_routine": True}
        ).model_dump(exclude_none=True),
    )
    msg = _make_gmail_message(
        message_id="happy-path-1",
        subject="Quarterly planning sync",
        body_text="Let me know if Wednesday morning works for the quarterly planning call.",
    )
    fake_gmail.add_message(msg, history_id="112")

    assert client_a.post("/api/v1/gmail/sync").status_code == 200
    approvals = client_a.get("/api/v1/approvals?status=pending_approval").json()
    assert len(approvals) == 1
    approval_id = approvals[0]["id"]

    # Executing before approval fails with 403
    pre_exec = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert pre_exec.status_code == 403
    assert fake_gmail.sent_drafts == []

    # Principal approves (with edited draft_body)
    approve_resp = client_a.post(
        f"/api/v1/approvals/{approval_id}/approve",
        json={"draft_body": "Wednesday at 10 AM works great. Looking forward to it."},
    )
    assert approve_resp.status_code == 200
    approved = approve_resp.json()
    assert approved["status"] == "approved"
    assert approved["approved_by"] == str(principal_a.id)
    assert approved["approved_at"] is not None
    assert approved["draft_body"] == "Wednesday at 10 AM works great. Looking forward to it."
    assert fake_gmail.sent_drafts == []

    # Principal executes approved draft -> send_draft called once & marked executed
    exec_resp = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert exec_resp.status_code == 200
    executed = exec_resp.json()
    assert executed["status"] == "executed"
    assert executed["executed_at"] is not None
    assert fake_gmail.sent_drafts == [approvals[0]["gmail_draft_id"]]

    # Re-executing an already-executed item is blocked with 403 and never double-sends
    re_exec = client_a.post(f"/api/v1/approvals/{approval_id}/execute")
    assert re_exec.status_code == 403
    assert len(fake_gmail.sent_drafts) == 1

    logs = client_a.get("/api/v1/audit-logs").json()
    action_types = {entry["action_type"] for entry in logs}
    assert {"gmail_draft_staged", "approval_approved", "gmail_draft_sent"} <= action_types


def test_tenant_isolation_between_principal_a_and_principal_b(
    client_a,
    client_b,
    principal_a: Principal,
    principal_b: Principal,
    store: InMemoryStore,
    fake_gmail: MockGmailClient,
) -> None:
    # Seed principal_a's email, approval, custom rule, and audit log
    store.update_rules(
        principal_a.id,
        AssistantRulesUpdate(
            sensitivity_keywords=["secret-project-alpha"],
            access_permissions={"gmail_read": True, "gmail_draft": True, "auto_draft_routine": True},
        ),
    )
    msg = _make_gmail_message(
        message_id="tenant-a-msg-1",
        subject="Intro call",
        body_text="Would love to schedule an intro call.",
    )
    fake_gmail.add_message(msg, history_id="113")
    assert client_a.post("/api/v1/gmail/sync").status_code == 200

    a_messages = client_a.get("/api/v1/gmail/messages").json()
    a_approvals = client_a.get("/api/v1/approvals").json()
    a_logs = client_a.get("/api/v1/audit-logs").json()
    assert len(a_messages) == 1
    assert len(a_approvals) == 1
    assert len(a_logs) >= 1
    a_approval_id = a_approvals[0]["id"]

    # principal_b sees none of principal_a's messages, approvals, rules, or audit logs
    assert client_b.get("/api/v1/gmail/messages").json() == []
    assert client_b.get("/api/v1/approvals").json() == []
    assert client_b.get("/api/v1/audit-logs").json() == []

    b_rules = client_b.get("/api/v1/rules").json()
    assert b_rules["principal_id"] == str(principal_b.id)
    assert "secret-project-alpha" not in b_rules["sensitivity_keywords"]

    # principal_b cannot approve, reject, or execute principal_a's approval item (404)
    assert client_b.post(f"/api/v1/approvals/{a_approval_id}/approve").status_code in (403, 404)
    assert (
        client_b.post(
            f"/api/v1/approvals/{a_approval_id}/reject",
            json={"rejection_reason": "cross-tenant attempt"},
        ).status_code
        in (403, 404)
    )
    assert client_b.post(f"/api/v1/approvals/{a_approval_id}/execute").status_code in (403, 404)
    assert fake_gmail.sent_drafts == []

    # Even after principal_a approves, principal_b still cannot execute it
    assert client_a.post(f"/api/v1/approvals/{a_approval_id}/approve").status_code == 200
    assert client_b.post(f"/api/v1/approvals/{a_approval_id}/execute").status_code in (403, 404)
    assert fake_gmail.sent_drafts == []
