"""Programmatic enforcement of Executive Assistant Guardrails (ea-guardrails)."""

from __future__ import annotations

import re
import uuid
from typing import Sequence
from uuid import UUID

from apps.utils.db import EAStore
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.redaction import redact_sensitive_text
from apps.utils.schemas import ApprovalItem

logger = get_logger(__name__)

__all__ = [
    "ApprovalGateError",
    "ApprovalNotFoundError",
    "GuardrailError",
    "assert_approval_gate",
    "classify_deterministic_sensitivity",
    "redact_sensitive_text",
]


class GuardrailError(Exception):
    """Base exception for guardrail violations."""


class ApprovalNotFoundError(GuardrailError):
    """Raised when an approval item does not exist or belongs to another principal (HTTP 404)."""


class ApprovalGateError(PermissionError):
    """Raised when execution is attempted without explicit principal approval (HTTP 403)."""


_PAYMENT_FINANCIAL_RE = re.compile(
    r"(?i)\b("
    r"invoice|invoices|payment|payments|wire\s+transfer|wire|bank\s+account|"
    r"bank\s+details|iban|swift|routing\s+number|ach|credit\s+card|debit\s+card|"
    r"remittance|billing|purchase\s+order|reimbursement|expense\s+report|"
    r"payroll|salary|refund|venmo|zelle|paypal|stripe|upi|tax\s+form|w-?9|escrow"
    r")\b"
)
_CURRENCY_AMOUNT_RE = re.compile(
    r"(?i)(?:[\$€£₹]\s*\d[\d,]*(?:\.\d{1,2})?|\b(?:USD|INR|EUR|GBP)\s*\d[\d,]*(?:\.\d{1,2})?)"
)
_TRAVEL_ITINERARY_RE = re.compile(
    r"(?i)\b("
    r"flight|flights|airline|boarding\s+pass|pnr|itinerary|hotel|hotels|"
    r"reservation|booking\s+confirmation|check-in|check-out|airbnb|"
    r"rental\s+car|train\s+ticket|visa\s+application|passport|airport|"
    r"departure\s+time|arrival\s+time|layover"
    r")\b"
)
_LEGAL_CONTRACT_HR_RE = re.compile(
    r"(?i)\b("
    r"nda|non-disclosure|contract|agreement|msa|sow|legal|attorney|counsel|"
    r"lawsuit|subpoena|compliance|termination|severance|offer\s+letter|"
    r"disciplinary|human\s+resources|hr\s+review|confidentiality|"
    r"equity\s+grant|board\s+resolution|signature\s+required|docusign|term\s+sheet"
    r")\b"
)
_CREDENTIALS_OTP_RE = re.compile(
    r"(?i)\b("
    r"password|passcode|otp|one-time\s+(?:code|password|pin)|2fa|mfa|"
    r"verification\s+code|security\s+code|api\s+key|secret\s+key|"
    r"access\s+token|refresh\s+token|private\s+key|ssh\s+key|"
    r"credentials|reset\s+your\s+password|magic\s+link|login\s+code"
    r")\b"
)


def classify_deterministic_sensitivity(
    subject: str,
    body_or_snippet: str,
    sender_email: str,
    custom_keywords: Sequence[str] | None = None,
) -> list[str]:
    """Deterministically detect sensitive email categories before any LLM or draft step.

    Any non-empty return list MUST force classification='SENSITIVE', status='escalated',
    and block automated drafting or third-party summarization.
    """
    combined = f"{subject or ''}\n{body_or_snippet or ''}"
    sender_lower = (sender_email or "").strip().lower()
    reasons: list[str] = []

    if _PAYMENT_FINANCIAL_RE.search(combined) or _CURRENCY_AMOUNT_RE.search(combined):
        reasons.append("financial_payment")

    if _TRAVEL_ITINERARY_RE.search(combined):
        reasons.append("travel_itinerary")

    if _LEGAL_CONTRACT_HR_RE.search(combined):
        reasons.append("legal_contract_hr")

    if _CREDENTIALS_OTP_RE.search(combined):
        reasons.append("credentials_otp")

    if custom_keywords:
        haystack = f"{combined}\n{sender_lower}".lower()
        for kw in custom_keywords:
            normalized_kw = (kw or "").strip().lower()
            if normalized_kw and normalized_kw in haystack:
                reasons.append(f"custom_keyword:{normalized_kw}")

    # Preserve insertion order while deduplicating.
    return list(dict.fromkeys(reasons))


def assert_approval_gate(
    store: EAStore,
    principal_id: UUID,
    approval_id: int,
    correlation_id: UUID | None = None,
) -> ApprovalItem:
    """Verify server-side approval row exists for principal_id and is explicitly approved.

    Raises:
        ApprovalNotFoundError: if the row does not exist or belongs to another principal (404).
        ApprovalGateError: if status != 'approved' or approved_by != principal_id (403).
    """
    item = store.get_approval_item(principal_id, approval_id)
    if item is None:
        raise ApprovalNotFoundError(f"Approval item {approval_id} not found")

    if item.status != "approved" or item.approved_by != principal_id:
        cid = correlation_id or uuid.UUID(get_correlation_id())
        store.create_audit_log(
            principal_id=principal_id,
            correlation_id=cid,
            action_type="approval_gate_blocked",
            sensitivity_level=item.sensitivity_level,
            approval_status=item.status,
            payload_summary={
                "approval_id": approval_id,
                "action_type": item.action_type,
                "current_status": item.status,
                "reason": "explicit_principal_approval_required",
            },
        )
        logger.warning(
            "Blocked unapproved execution attempt",
            extra={
                "principal_id": str(principal_id),
                "approval_id": approval_id,
                "status": item.status,
            },
        )
        raise ApprovalGateError(
            f"Approval item {approval_id} has status '{item.status}' and cannot be executed without principal approval"
        )

    return item
