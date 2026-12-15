"""Audit logs router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from apps.api.deps import get_current_principal, get_store
from apps.utils.audit_service import list_audit_logs
from apps.utils.db import EAStore
from apps.utils.schemas import AuditLogEntry, Principal

router = APIRouter(prefix="/api/v1/audit-logs", tags=["audit"])


@router.get("", response_model=list[AuditLogEntry])
def get_audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> list[AuditLogEntry]:
    """Return paginated audit logs strictly scoped to current principal."""
    return list_audit_logs(
        store=store,
        principal_id=current_principal.id,
        limit=limit,
        offset=offset,
    )
