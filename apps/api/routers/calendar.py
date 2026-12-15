"""Google Calendar schedule reads, clash-free availability, staging, and prep notes router."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status

from apps.api.deps import (
    get_app_settings,
    get_calendar_client_override,
    get_current_principal,
    get_store,
)
from apps.api.schemas import CalendarFreeBusyRequest, PrepNoteStatusUpdate
from apps.utils.calendar_client import CalendarClientProtocol
from apps.utils.calendar_service import (
    check_availability_and_slots,
    create_prep_note,
    list_prep_notes,
    list_staged_calendar_events,
    list_upcoming_events,
    stage_calendar_event,
    update_prep_note_status,
)
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.schemas import (
    AvailabilityCheckResult,
    CalendarEventItem,
    CalendarStageOutcome,
    CalendarStageRequest,
    MeetingPrepNote,
    MeetingPrepNoteCreate,
    PrepNoteStatus,
    Principal,
    StagedCalendarEvent,
)

router = APIRouter(prefix="/api/v1/calendar", tags=["calendar"])


@router.get("/events", response_model=list[CalendarEventItem])
def get_calendar_events(
    time_min: datetime | None = Query(default=None),
    time_max: datetime | None = Query(default=None),
    days_ahead: int = Query(default=7, ge=1, le=90),
    calendar_id: str = Query(default="primary"),
    max_results: int = Query(default=50, ge=1, le=250),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
) -> list[CalendarEventItem]:
    """Read upcoming Google Calendar events scoped to the authenticated principal."""
    return list_upcoming_events(
        store=store,
        principal_id=current_principal.id,
        time_min=time_min,
        time_max=time_max,
        days_ahead=days_ahead,
        calendar_id=calendar_id,
        max_results=max_results,
        calendar_client=calendar_client,
        settings=settings,
    )


@router.post("/freebusy", response_model=AvailabilityCheckResult)
def check_calendar_freebusy(
    payload: CalendarFreeBusyRequest,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
) -> AvailabilityCheckResult:
    """Check schedule availability via events.list and freebusy.query and suggest free slots."""
    try:
        return check_availability_and_slots(
            store=store,
            principal_id=current_principal.id,
            start_time=payload.start_time,
            end_time=payload.end_time,
            calendar_id=payload.calendar_id,
            timezone_name=payload.timezone,
            calendar_client=calendar_client,
            settings=settings,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.post("/stage", response_model=CalendarStageOutcome)
def stage_calendar_invite(
    payload: CalendarStageRequest,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
) -> CalendarStageOutcome:
    """Stage a clash-free Google Calendar event into approval_queue (never auto-creates)."""
    try:
        return stage_calendar_event(
            store=store,
            principal_id=current_principal.id,
            request=payload,
            calendar_client=calendar_client,
            settings=settings,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@router.get("/staged", response_model=list[StagedCalendarEvent])
def get_staged_calendar_events(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> list[StagedCalendarEvent]:
    """List staged calendar events scoped to the authenticated principal."""
    return list_staged_calendar_events(
        store=store,
        principal_id=current_principal.id,
        limit=limit,
        offset=offset,
    )


@router.get("/prep-notes", response_model=list[MeetingPrepNote])
def get_meeting_prep_notes(
    status: PrepNoteStatus | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> list[MeetingPrepNote]:
    """List meeting prep notes and reminders for the authenticated principal."""
    return list_prep_notes(
        store=store,
        principal_id=current_principal.id,
        status=status,
        limit=limit,
        offset=offset,
    )


@router.post("/prep-notes", response_model=MeetingPrepNote)
def create_meeting_prep_note(
    payload: MeetingPrepNoteCreate,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> MeetingPrepNote:
    """Create a meeting prep note / reminder for the authenticated principal."""
    return create_prep_note(
        store=store,
        principal_id=current_principal.id,
        payload=payload,
    )


@router.patch("/prep-notes/{note_id}", response_model=MeetingPrepNote)
def patch_meeting_prep_note(
    note_id: int,
    payload: PrepNoteStatusUpdate,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> MeetingPrepNote:
    """Update status of a meeting prep note (active, completed, dismissed)."""
    return update_prep_note_status(
        store=store,
        principal_id=current_principal.id,
        note_id=note_id,
        status=payload.status,
    )
