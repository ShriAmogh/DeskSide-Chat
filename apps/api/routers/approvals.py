"""Principal Approval Inbox and Gated Commit execution router."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query

from apps.api.deps import (
    get_app_settings,
    get_calendar_client_override,
    get_current_principal,
    get_gmail_client_override,
    get_store,
)
from apps.api.schemas import ApprovalItemResponse, ApproveRequest, RejectRequest
from apps.utils.approvals_service import (
    approve_item,
    execute_approved_item,
    list_approvals,
    reject_item,
)
from apps.utils.calendar_client import CalendarClientProtocol
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClientProtocol
from apps.utils.schemas import ApprovalItem, ApprovalStatus, Principal

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])


def enrich_approval_item(
    store: EAStore, principal_id: UUID, item: ApprovalItem
) -> ApprovalItemResponse:
    """Attach linked staged_calendar_events metadata when action_type is calendar_create_event."""
    staged = (
        store.get_staged_calendar_event_by_approval(principal_id, item.id)
        if item.action_type == "calendar_create_event"
        else None
    )
    return ApprovalItemResponse(**item.model_dump(), staged_event=staged)


@router.get("", response_model=list[ApprovalItemResponse])
def get_approvals(
    status: ApprovalStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> list[ApprovalItemResponse]:
    """List approval_queue items strictly scoped to current principal."""
    items = list_approvals(
        store=store,
        principal_id=current_principal.id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return [enrich_approval_item(store, current_principal.id, item) for item in items]


@router.post("/{approval_id}/approve", response_model=ApprovalItemResponse)
def approve_approval_item(
    approval_id: int,
    payload: ApproveRequest = Body(default_factory=ApproveRequest),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> ApprovalItemResponse:
    """Explicitly approve a staged draft, escalation checkpoint, or calendar invite."""
    updated = approve_item(
        store=store,
        principal_id=current_principal.id,
        approval_id=approval_id,
        subject=payload.subject,
        draft_body=payload.draft_body,
        escalation_note=payload.escalation_note,
    )
    return enrich_approval_item(store, current_principal.id, updated)


@router.post("/{approval_id}/reject", response_model=ApprovalItemResponse)
def reject_approval_item(
    approval_id: int,
    payload: RejectRequest = Body(default_factory=RejectRequest),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> ApprovalItemResponse:
    """Reject or dismiss a staged approval item with an optional reason."""
    updated = reject_item(
        store=store,
        principal_id=current_principal.id,
        approval_id=approval_id,
        rejection_reason=payload.rejection_reason,
    )
    return enrich_approval_item(store, current_principal.id, updated)


@router.post("/{approval_id}/execute", response_model=ApprovalItemResponse)
def execute_approval_item(
    approval_id: int,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    gmail_client: GmailClientProtocol | None = Depends(get_gmail_client_override),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
) -> ApprovalItemResponse:
    """Gated Commit execution: requires server-side approved status for current principal."""
    updated = execute_approved_item(
        store=store,
        principal_id=current_principal.id,
        approval_id=approval_id,
        gmail_client=gmail_client,
        calendar_client=calendar_client,
        settings=settings,
    )
    return enrich_approval_item(store, current_principal.id, updated)
