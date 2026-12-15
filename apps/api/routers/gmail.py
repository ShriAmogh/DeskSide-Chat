"""Gmail incremental sync and triaged message listing router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from apps.api.deps import (
    get_app_settings,
    get_current_principal,
    get_gemini_client_override,
    get_gmail_client_override,
    get_store,
)
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClientProtocol
from apps.utils.schemas import Principal, SyncResult, TriagedEmail
from apps.utils.sync_service import sync_principal

router = APIRouter(prefix="/api/v1/gmail", tags=["gmail"])


@router.post("/sync", response_model=SyncResult)
async def sync_gmail_inbox(
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    gmail_client: GmailClientProtocol | None = Depends(get_gmail_client_override),
    gemini_client: Any | None = Depends(get_gemini_client_override),
) -> SyncResult:
    """Trigger single-flight incremental Gmail history sync and triage for current principal."""
    return await sync_principal(
        store=store,
        principal_id=current_principal.id,
        gmail_client=gmail_client,
        gemini_client=gemini_client,
        settings=settings,
    )


@router.get("/messages", response_model=list[TriagedEmail])
def list_gmail_messages(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> list[TriagedEmail]:
    """List triaged Gmail message metadata strictly scoped to current principal."""
    return store.list_triaged_emails(
        principal_id=current_principal.id,
        limit=limit,
        offset=offset,
    )
