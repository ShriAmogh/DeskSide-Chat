"""Health and background poller status router."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from apps.api.deps import get_app_settings
from apps.api.schemas import HealthResponse
from apps.utils.config import Settings

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health_check(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> HealthResponse:
    """Return service health and background poller status without exposing secrets."""
    poller = getattr(request.app.state, "poller", None)
    poller_enabled = bool(getattr(request.app.state, "poller_enabled", False))
    poller_running = bool(poller.is_running) if poller is not None else False
    interval = (
        poller.interval_seconds
        if poller is not None
        else settings.gmail_poll_interval_seconds
    )
    last_poll_at = poller.last_run_at if poller is not None else None
    last_error = poller.last_error if poller is not None else None
    return HealthResponse(
        status="ok",
        poller_enabled=poller_enabled,
        poller_running=poller_running,
        poll_interval_seconds=interval,
        last_poll_at=last_poll_at,
        last_error=last_error,
    )
