"""Per-principal Assistant Rules & Settings service."""

from __future__ import annotations

import uuid
from uuid import UUID

from apps.utils.audit_service import record_audit_log
from apps.utils.db import EAStore
from apps.utils.logging import get_correlation_id
from apps.utils.schemas import AssistantRules, AssistantRulesUpdate


def get_rules(store: EAStore, principal_id: UUID) -> AssistantRules:
    """Retrieve (or initialize default) assistant_rules for principal_id."""
    return store.get_or_create_rules(principal_id)


def update_rules(
    store: EAStore,
    principal_id: UUID,
    update: AssistantRulesUpdate,
    correlation_id: UUID | None = None,
) -> AssistantRules:
    """Update principal sensitivity keywords, VIP senders, templates, and brief prefs."""
    updated = store.update_rules(principal_id, update)
    cid = correlation_id or uuid.UUID(get_correlation_id())
    record_audit_log(
        store=store,
        principal_id=principal_id,
        correlation_id=cid,
        action_type="rules_updated",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary={
            "sensitivity_keywords_count": len(updated.sensitivity_keywords),
            "vip_senders_count": len(updated.vip_senders),
            "daily_brief_time": updated.daily_brief_time,
            "timezone": updated.timezone,
        },
    )
    return updated
