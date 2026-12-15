"""Unit tests for deterministic guardrails, triage blocking, approval gate, and redaction/logging."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from apps.utils.db import InMemoryStore
from apps.utils.gmail_client import GmailDraftResult, GmailParsedMessage, GmailSendResult
from apps.utils.guardrails import (
    ApprovalGateError,
    ApprovalNotFoundError,
    assert_approval_gate,
    classify_deterministic_sensitivity,
)
from apps.utils.logging import (
    JsonLogFormatter,
    ReadableLogFormatter,
    reset_correlation_id,
    set_correlation_id,
)
from apps.utils.redaction import redact_mapping, redact_sensitive_text
from apps.utils.schemas import AssistantRulesUpdate
from apps.utils.triage import GeminiTriageOutput, triage_message


class SpyGmailClient:
    """In-memory Gmail test double recording all prepare/send calls without network I/O."""

    def __init__(self) -> None:
        self.created_drafts: list[dict[str, object]] = []
        self.sent_drafts: list[str] = []

    def get_profile(self, user_id: str = "me", access_token: str | None = None):
        raise NotImplementedError

    def list_messages(self, **kwargs):
        raise NotImplementedError

    def list_history(self, **kwargs):
        raise NotImplementedError

    def get_message_parsed(self, message_id: str, **kwargs):
        raise NotImplementedError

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
            {
                "draft_id": draft_id,
                "to_email": to_email,
                "subject": subject,
                "body": body,
                "thread_id": thread_id,
            }
        )
        return GmailDraftResult(
            draft_id=draft_id,
            message_id=f"msg-draft-{len(self.created_drafts)}",
            thread_id=thread_id,
        )

    def send_draft(
        self, draft_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailSendResult:
        self.sent_drafts.append(draft_id)
        return GmailSendResult(message_id="sent-1", thread_id="thread-1")


class SpyGeminiClient:
    """Mock Gemini client implementing `client.models.generate_content(...)`."""

    def __init__(self, output: GeminiTriageOutput | None = None) -> None:
        self.calls: int = 0
        self._output = output or GeminiTriageOutput(
            classification="ROUTINE",
            reason="Standard scheduling inquiry",
            reply_subject="Re: Coffee chat",
            reply_body="Thanks for reaching out. Let's connect next Tuesday.",
            brief_bullet="Coffee chat scheduling inquiry",
        )
        self.models = SimpleNamespace(generate_content=self._generate_content)

    def _generate_content(self, *, model: str, contents: str, config: object):
        self.calls += 1
        return SimpleNamespace(parsed=self._output, text=self._output.model_dump_json())


def _make_message(
    *,
    message_id: str = "msg-1",
    subject: str = "Hello",
    body_text: str = "Checking in",
    sender_email: str = "sender@example.com",
) -> GmailParsedMessage:
    return GmailParsedMessage(
        message_id=message_id,
        thread_id=f"thread-{message_id}",
        sender_email=sender_email,
        sender_name="Sender",
        recipient_email="founder@example.com",
        subject=subject,
        received_at=datetime.now(timezone.utc),
        snippet=body_text[:80],
        body_text=body_text,
        label_ids=["INBOX"],
    )


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("Invoice #4419 due Friday", "Please remit payment by ACH."),
        ("Wire transfer instructions", "Updated bank account and routing number attached."),
        ("Payment confirmation", "We charged $2,450.00 to your corporate card."),
        ("Vendor billing inquiry", "Please confirm IBAN and SWIFT details for USD 1500."),
    ],
)
def test_payment_invoice_wire_banking_triggers_sensitive_and_blocks_drafting(
    subject: str, body: str
) -> None:
    reasons = classify_deterministic_sensitivity(
        subject=subject,
        body_or_snippet=body,
        sender_email="vendor@example.com",
    )
    assert "financial_payment" in reasons

    store = InMemoryStore()
    principal = store.upsert_principal("founder@example.com", "Founder")
    gmail = SpyGmailClient()
    gemini = SpyGeminiClient()
    msg = _make_message(message_id=f"pay-{uuid.uuid4().hex[:6]}", subject=subject, body_text=body)

    outcome = triage_message(
        store=store,
        principal_id=principal.id,
        message=msg,
        gmail_client=gmail,
        gemini_client=gemini,
    )

    assert outcome.triaged_email.classification == "SENSITIVE"
    assert outcome.triaged_email.triage_status == "escalated"
    assert outcome.approval_item is not None
    assert outcome.approval_item.status == "escalated"
    assert outcome.approval_item.action_type == "gmail_escalated_review"
    assert gmail.created_drafts == []
    assert gmail.sent_drafts == []
    assert gemini.calls == 0

    logs = store.list_audit_logs(principal.id)
    assert any(
        log.action_type == "gmail_escalated" and log.sensitivity_level == "SENSITIVE"
        for log in logs
    )


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        ("Flight confirmation for SFO", "Airline PNR ABC123, boarding pass attached."),
        ("Hotel reservation in NYC", "Check-in tomorrow at 3 PM, check-out Friday."),
        ("Updated travel itinerary", "Your departure time and airport terminal changed."),
    ],
)
def test_flight_hotel_travel_triggers_sensitive_and_blocks_drafting(
    subject: str, body: str
) -> None:
    reasons = classify_deterministic_sensitivity(
        subject=subject,
        body_or_snippet=body,
        sender_email="travel@airline.example.com",
    )
    assert "travel_itinerary" in reasons

    store = InMemoryStore()
    principal = store.upsert_principal("founder@example.com", "Founder")
    gmail = SpyGmailClient()
    gemini = SpyGeminiClient()
    msg = _make_message(message_id=f"trv-{uuid.uuid4().hex[:6]}", subject=subject, body_text=body)

    outcome = triage_message(
        store=store,
        principal_id=principal.id,
        message=msg,
        gmail_client=gmail,
        gemini_client=gemini,
    )

    assert outcome.triaged_email.classification == "SENSITIVE"
    assert outcome.triaged_email.triage_status == "escalated"
    assert outcome.approval_item is not None
    assert outcome.approval_item.status == "escalated"
    assert gmail.created_drafts == []
    assert gmail.sent_drafts == []
    assert gemini.calls == 0


@pytest.mark.parametrize(
    ("subject", "body", "expected_reason"),
    [
        ("Mutual NDA for review", "Please sign the non-disclosure agreement via DocuSign.", "legal_contract_hr"),
        ("HR Review & Offer Letter", "Confidential severance and termination terms attached.", "legal_contract_hr"),
        ("Your login verification code", "Your one-time password OTP is 482910.", "credentials_otp"),
        ("Reset your password", "Use this magic link or API key to authenticate.", "credentials_otp"),
    ],
)
def test_legal_nda_hr_credential_otp_triggers_sensitive(
    subject: str, body: str, expected_reason: str
) -> None:
    reasons = classify_deterministic_sensitivity(
        subject=subject,
        body_or_snippet=body,
        sender_email="ops@partner.example.com",
    )
    assert expected_reason in reasons

    store = InMemoryStore()
    principal = store.upsert_principal("founder@example.com", "Founder")
    gmail = SpyGmailClient()
    gemini = SpyGeminiClient()
    msg = _make_message(message_id=f"sec-{uuid.uuid4().hex[:6]}", subject=subject, body_text=body)

    outcome = triage_message(
        store=store,
        principal_id=principal.id,
        message=msg,
        gmail_client=gmail,
        gemini_client=gemini,
    )
    assert outcome.triaged_email.classification == "SENSITIVE"
    assert outcome.triaged_email.triage_status == "escalated"
    assert gmail.created_drafts == []
    assert gemini.calls == 0


def test_custom_sensitivity_keywords_from_assistant_rules_trigger_sensitive() -> None:
    store = InMemoryStore()
    principal = store.upsert_principal("founder@example.com", "Founder")
    store.update_rules(
        principal.id,
        AssistantRulesUpdate(sensitivity_keywords=["Project Falcon", "acquirer@bigco.com"]),
    )

    reasons = classify_deterministic_sensitivity(
        subject="Quick update on Project Falcon",
        body_or_snippet="Sharing timeline notes.",
        sender_email="colleague@example.com",
        custom_keywords=["Project Falcon"],
    )
    assert "custom_keyword:project falcon" in reasons

    gmail = SpyGmailClient()
    gemini = SpyGeminiClient()
    msg = _make_message(
        message_id="custom-kw-1",
        subject="Syncing next week",
        body_text="Checking availability",
        sender_email="acquirer@bigco.com",
    )

    outcome = triage_message(
        store=store,
        principal_id=principal.id,
        message=msg,
        gmail_client=gmail,
        gemini_client=gemini,
    )
    assert outcome.triaged_email.classification == "SENSITIVE"
    assert "custom_keyword:acquirer@bigco.com" in outcome.triaged_email.sensitivity_reasons
    assert outcome.approval_item is not None
    assert outcome.approval_item.status == "escalated"
    assert gmail.created_drafts == []
    assert gemini.calls == 0


def test_redact_sensitive_text_and_json_logger_strip_tokens_and_bodies_keep_correlation_id() -> None:
    raw = (
        "Authorization: Bearer ya29.a0AfH6SMBxSecretToken12345 "
        "refresh_token=1//0gSecretRefreshTokenXYZ "
        "access_token=ya29.AnotherSecretToken999 "
        "OTP is 928374 "
        "body=\"This full private email body must never appear in logs\""
    )
    redacted = redact_sensitive_text(raw, max_length=500)
    assert "ya29.a0AfH6SMBxSecretToken12345" not in redacted
    assert "1//0gSecretRefreshTokenXYZ" not in redacted
    assert "ya29.AnotherSecretToken999" not in redacted
    assert "928374" not in redacted
    assert "This full private email body must never appear in logs" not in redacted
    assert "[REDACTED" in redacted

    mapped = redact_mapping(
        {
            "correlation_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "access_token": "ya29.secret_access",
            "encrypted_refresh_token": "gAAAAABsecret",
            "email_body": "Full email body content",
            "raw_body": "Raw body content",
            "nested": {"refresh_token": "1//0secret", "safe": "ok"},
        }
    )
    assert mapped["correlation_id"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    assert mapped["access_token"] == "[REDACTED]"
    assert mapped["encrypted_refresh_token"] == "[REDACTED]"
    assert mapped["email_body"] == "[REDACTED_BODY]"
    assert mapped["raw_body"] == "[REDACTED_BODY]"
    assert mapped["nested"]["refresh_token"] == "[REDACTED]"
    assert mapped["nested"]["safe"] == "ok"

    cid = "12345678-1234-5678-1234-567812345678"
    token = set_correlation_id(cid)
    try:
        formatter = JsonLogFormatter()
        record = logging.LogRecord(
            name="ea.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Sync error with Bearer ya29.secret_bearer_token and refresh_token=1//0gSecretRefresh",
            args=(),
            exc_info=None,
        )
        record.access_token = "ya29.raw_access_secret"
        record.refresh_token = "1//0gRawRefreshSecret"
        record.email_body = "Confidential full email body text"
        record.raw_body = "Another raw body"

        formatted = formatter.format(record)
        parsed = json.loads(formatted)

        assert parsed["correlation_id"] == cid
        assert "ya29.secret_bearer_token" not in formatted
        assert "1//0gSecretRefresh" not in formatted
        assert "ya29.raw_access_secret" not in formatted
        assert "1//0gRawRefreshSecret" not in formatted
        assert "Confidential full email body text" not in formatted
        assert "Another raw body" not in formatted
        assert parsed["extra"]["access_token"] == "[REDACTED]"
        assert parsed["extra"]["refresh_token"] == "[REDACTED]"
        assert parsed["extra"]["email_body"] == "[REDACTED_BODY]"
        assert parsed["extra"]["raw_body"] == "[REDACTED_BODY]"

        readable_fmt = ReadableLogFormatter()
        readable = readable_fmt.format(record)
        assert cid[:8] in readable
        assert "Message :" in readable
        assert "Details :" in readable
        assert "─" * 10 in readable
        assert "ya29.raw_access_secret" not in readable
        assert "Confidential full email body text" not in readable
    finally:
        reset_correlation_id(token)


def test_assert_approval_gate_enforces_status_and_tenant() -> None:
    store = InMemoryStore()
    principal_a = store.upsert_principal("a@example.com")
    principal_b = store.upsert_principal("b@example.com")
    cid = uuid.uuid4()

    item = store.create_approval_item(
        principal_id=principal_a.id,
        triaged_email_id=None,
        action_type="gmail_send_draft",
        sensitivity_level="ROUTINE",
        status="pending_approval",
        gmail_draft_id="draft-1",
        correlation_id=cid,
    )

    with pytest.raises(ApprovalNotFoundError):
        assert_approval_gate(store, principal_b.id, item.id, correlation_id=cid)

    with pytest.raises(ApprovalGateError):
        assert_approval_gate(store, principal_a.id, item.id, correlation_id=cid)

    logs = store.list_audit_logs(principal_a.id)
    assert any(log.action_type == "approval_gate_blocked" for log in logs)
