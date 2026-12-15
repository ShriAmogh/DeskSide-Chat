"""Unified email triage and safe draft-staging pipeline enforcing ea-guardrails."""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal
from uuid import UUID

from google import genai
from google.genai import types
from pydantic import BaseModel

from apps.utils.audit_service import record_audit_log
from apps.utils.config import Settings, get_settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClientProtocol, GmailParsedMessage
from apps.utils.guardrails import (
    classify_deterministic_sensitivity,
    redact_sensitive_text,
)
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.schemas import ApprovalItem, AssistantRules, TriagedEmail

logger = get_logger(__name__)


class GeminiTriageOutput(BaseModel):
    """Structured JSON schema returned by Gemini for non-deterministic emails."""

    classification: Literal["ROUTINE", "SENSITIVE"]
    reason: str
    reply_subject: str
    reply_body: str
    brief_bullet: str


class TriageOutcome(BaseModel):
    """Result of triaging a single Gmail message."""

    triaged_email: TriagedEmail
    approval_item: ApprovalItem | None = None
    skipped_existing: bool = False


def _build_triage_prompt(message: GmailParsedMessage, rules: AssistantRules) -> str:
    sender_lower = message.sender_email.lower()
    is_vip = any(v.strip().lower() == sender_lower for v in rules.vip_senders)
    body_preview = (message.body_text or message.snippet or "")[:4000]
    templates_json = json.dumps(rules.reply_templates or {}, ensure_ascii=True)

    return (
        "You are an Executive Assistant AI triaging a founder/director's email.\n"
        "Classify the email as either ROUTINE or SENSITIVE.\n"
        "Rules:\n"
        "- Classify as SENSITIVE if it involves payments, invoices, banking, travel, legal/contracts/HR, "
        "credentials/security, executive/board matters, unknown senders requesting binding commitments, "
        "or if intent is ambiguous.\n"
        "- Classify as ROUTINE only for standard scheduling queries, generic FAQs, meeting requests, or "
        "low-risk administrative correspondence.\n"
        "- For ROUTINE emails, draft a polite, concise reply using the principal's reply_templates if relevant. "
        "Never make binding financial, legal, or contractual commitments.\n"
        "- For SENSITIVE emails, leave reply_subject and reply_body empty strings and provide a concise redacted reason.\n\n"
        f"Sender Email: {message.sender_email}\n"
        f"Sender Name: {message.sender_name or ''}\n"
        f"VIP Sender: {is_vip}\n"
        f"Subject: {message.subject}\n"
        f"Standard Reply Templates (JSON): {templates_json}\n"
        f"Email Content:\n{body_preview}\n"
    )


def _call_gemini_triage(
    message: GmailParsedMessage,
    rules: AssistantRules,
    *,
    gemini_client: Any | None = None,
    settings: Settings | None = None,
) -> GeminiTriageOutput:
    cfg = settings or get_settings()
    client = gemini_client
    if client is None:
        if not cfg.gemini_key:
            raise RuntimeError("GEMINI_KEY is not configured")
        client = genai.Client(api_key=cfg.gemini_key)

    prompt = _build_triage_prompt(message, rules)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=GeminiTriageOutput,
        temperature=0.2,
    )
    response = client.models.generate_content(
        model=cfg.gemini_model,
        contents=prompt,
        config=config,
    )

    parsed = getattr(response, "parsed", None)
    if parsed is not None:
        if isinstance(parsed, GeminiTriageOutput):
            return parsed
        return GeminiTriageOutput.model_validate(parsed)

    text = getattr(response, "text", None)
    if not text:
        raise RuntimeError("Gemini returned empty triage response")
    return GeminiTriageOutput.model_validate_json(text)


def _persist_escalation(
    store: EAStore,
    principal_id: UUID,
    message: GmailParsedMessage,
    reasons: list[str],
    escalation_note: str,
    redacted_summary: str,
    correlation_id: UUID,
) -> TriageOutcome:
    triaged = store.create_triaged_email(
        principal_id=principal_id,
        gmail_message_id=message.message_id,
        gmail_thread_id=message.thread_id,
        sender_email=message.sender_email,
        sender_name=message.sender_name,
        subject=message.subject,
        redacted_summary=redacted_summary,
        received_at=message.received_at,
        classification="SENSITIVE",
        sensitivity_reasons=reasons,
        triage_status="escalated",
        correlation_id=correlation_id,
    )
    approval = store.create_approval_item(
        principal_id=principal_id,
        triaged_email_id=triaged.id,
        action_type="gmail_escalated_review",
        sensitivity_level="SENSITIVE",
        status="escalated",
        gmail_thread_id=message.thread_id,
        recipient_email=message.sender_email,
        subject=message.subject,
        escalation_note=redact_sensitive_text(escalation_note, max_length=240),
        correlation_id=correlation_id,
    )
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=correlation_id,
        action_type="gmail_escalated",
        sensitivity_level="SENSITIVE",
        approval_status="escalated",
        payload_summary={
            "triaged_email_id": triaged.id,
            "approval_id": approval.id,
            "gmail_message_id": message.message_id,
            "reasons": reasons,
        },
    )
    logger.info(
        "Escalated sensitive email without drafting",
        extra={
            "principal_id": str(principal_id),
            "triaged_email_id": triaged.id,
            "reasons": reasons,
        },
    )
    return TriageOutcome(triaged_email=triaged, approval_item=approval)


def triage_message(
    store: EAStore,
    principal_id: UUID,
    message: GmailParsedMessage,
    gmail_client: GmailClientProtocol,
    *,
    rules: AssistantRules | None = None,
    gemini_client: Any | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
) -> TriageOutcome:
    """Run deterministic guardrails, then Gemini triage for non-sensitive mail, and stage drafts or escalate."""
    existing = store.get_triaged_email_by_gmail_id(principal_id, message.message_id)
    if existing is not None:
        return TriageOutcome(triaged_email=existing, approval_item=None, skipped_existing=True)

    cid = correlation_id or uuid.UUID(get_correlation_id())
    active_rules = rules or store.get_or_create_rules(principal_id)

    # 1. Deterministic sensitivity guardrails ALWAYS run before AI or drafting.
    det_reasons = classify_deterministic_sensitivity(
        subject=message.subject,
        body_or_snippet=message.body_text or message.snippet,
        sender_email=message.sender_email,
        custom_keywords=active_rules.sensitivity_keywords,
    )
    if det_reasons:
        return _persist_escalation(
            store=store,
            principal_id=principal_id,
            message=message,
            reasons=det_reasons,
            escalation_note=f"Deterministic guardrail triggered: {', '.join(det_reasons)}",
            redacted_summary=redact_sensitive_text(
                message.snippet or message.subject, max_length=200
            ),
            correlation_id=cid,
        )

    # 2. AI triage via Gemini structured JSON schema for messages that passed deterministic checks.
    try:
        ai_output = _call_gemini_triage(
            message=message,
            rules=active_rules,
            gemini_client=gemini_client,
            settings=settings,
        )
    except Exception as exc:
        logger.warning(
            "Gemini triage unavailable; failing safe to SENSITIVE escalation",
            extra={"principal_id": str(principal_id), "error": str(exc)},
        )
        return _persist_escalation(
            store=store,
            principal_id=principal_id,
            message=message,
            reasons=["ai_triage_unavailable"],
            escalation_note="Automated triage unavailable; escalated for principal review.",
            redacted_summary=redact_sensitive_text(
                message.snippet or message.subject, max_length=200
            ),
            correlation_id=cid,
        )

    if ai_output.classification == "SENSITIVE":
        return _persist_escalation(
            store=store,
            principal_id=principal_id,
            message=message,
            reasons=["ai_classified_sensitive"],
            escalation_note=ai_output.reason or "Classified as SENSITIVE by AI triage.",
            redacted_summary=redact_sensitive_text(
                ai_output.brief_bullet or ai_output.reason or message.subject,
                max_length=200,
            ),
            correlation_id=cid,
        )

    # 3. ROUTINE -> Only auto-create Gmail drafts if explicitly enabled via auto_draft_routine.
    auto_draft = bool((active_rules.access_permissions or {}).get("auto_draft_routine", False))
    if not auto_draft:
        triaged = store.create_triaged_email(
            principal_id=principal_id,
            gmail_message_id=message.message_id,
            gmail_thread_id=message.thread_id,
            sender_email=message.sender_email,
            sender_name=message.sender_name,
            subject=message.subject,
            redacted_summary=redact_sensitive_text(
                ai_output.brief_bullet or ai_output.reason or message.subject,
                max_length=200,
            ),
            received_at=message.received_at,
            classification="ROUTINE",
            sensitivity_reasons=[],
            triage_status="triaged",
            correlation_id=cid,
        )
        record_audit_log(
            store=store,
            principal_id=principal_id,
            correlation_id=cid,
            action_type="gmail_triaged",
            sensitivity_level="ROUTINE",
            approval_status="completed",
            payload_summary={
                "triaged_email_id": triaged.id,
                "gmail_message_id": message.message_id,
                "auto_draft": False,
            },
        )
        return TriageOutcome(triaged_email=triaged, approval_item=None)

    reply_subject = (ai_output.reply_subject or "").strip() or (
        message.subject
        if message.subject.lower().startswith("re:")
        else f"Re: {message.subject}"
    )
    reply_body = (ai_output.reply_body or "").strip() or (
        "Thank you for reaching out. We have received your message and will follow up shortly."
    )

    draft = gmail_client.create_draft(
        to_email=message.sender_email,
        subject=reply_subject,
        body=reply_body,
        thread_id=message.thread_id,
        in_reply_to=message.message_id_header,
        references=message.references_header,
    )

    triaged = store.create_triaged_email(
        principal_id=principal_id,
        gmail_message_id=message.message_id,
        gmail_thread_id=message.thread_id,
        sender_email=message.sender_email,
        sender_name=message.sender_name,
        subject=message.subject,
        redacted_summary=redact_sensitive_text(
            ai_output.brief_bullet or ai_output.reason or message.subject,
            max_length=200,
        ),
        received_at=message.received_at,
        classification="ROUTINE",
        sensitivity_reasons=[],
        triage_status="draft_staged",
        correlation_id=cid,
    )
    approval = store.create_approval_item(
        principal_id=principal_id,
        triaged_email_id=triaged.id,
        action_type="gmail_send_draft",
        sensitivity_level="ROUTINE",
        status="pending_approval",
        gmail_draft_id=draft.draft_id,
        gmail_thread_id=message.thread_id,
        recipient_email=message.sender_email,
        subject=reply_subject,
        draft_body=reply_body,
        correlation_id=cid,
    )
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="gmail_draft_staged",
        sensitivity_level="ROUTINE",
        approval_status="pending_approval",
        payload_summary={
            "triaged_email_id": triaged.id,
            "approval_id": approval.id,
            "gmail_message_id": message.message_id,
            "gmail_draft_id": draft.draft_id,
        },
    )
    logger.info(
        "Staged ROUTINE Gmail draft for principal approval",
        extra={
            "principal_id": str(principal_id),
            "triaged_email_id": triaged.id,
            "approval_id": approval.id,
        },
    )
    return TriageOutcome(triaged_email=triaged, approval_item=approval)
