"""Audit logging service with automatic redaction and correlation ID tracking."""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

from apps.utils.db import EAStore
from apps.utils.logging import get_correlation_id
from apps.utils.schemas import AuditLogEntry, AuditSensitivityLevel


def record_audit_log(
    store: EAStore,
    principal_id: UUID,
    action_type: str,
    sensitivity_level: AuditSensitivityLevel,
    approval_status: str,
    payload_summary: dict[str, Any] | None = None,
    correlation_id: UUID | None = None,
) -> AuditLogEntry:
    """Persist an immutable, redacted audit log entry for a principal."""
    cid = correlation_id or uuid.UUID(get_correlation_id())
    return store.create_audit_log(
        principal_id=principal_id,
        correlation_id=cid,
        action_type=action_type,
        sensitivity_level=sensitivity_level,
        approval_status=approval_status,
        payload_summary=payload_summary or {},
    )


def list_audit_logs(
    store: EAStore,
    principal_id: UUID,
    limit: int = 50,
    offset: int = 0,
) -> list[AuditLogEntry]:
    """List audit logs strictly scoped to principal_id."""
    return store.list_audit_logs(principal_id=principal_id, limit=limit, offset=offset)
