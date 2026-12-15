"""Daily Brief summary router."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.deps import (
    get_app_settings,
    get_calendar_client_override,
    get_current_principal,
    get_store,
)
from apps.utils.brief_service import generate_daily_brief
from apps.utils.calendar_client import CalendarClientProtocol
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.schemas import DailyBrief, Principal

router = APIRouter(prefix="/api/v1/brief", tags=["brief"])


@router.get("/daily", response_model=DailyBrief)
def get_daily_brief(
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
) -> DailyBrief:
    """Return Daily Brief summary (Mail + Calendar & Prep Notes) for current principal."""
    return generate_daily_brief(
        store=store,
        principal_id=current_principal.id,
        calendar_client=calendar_client,
        settings=settings,
    )
