"""API-layer request and response Pydantic models (strictly secret-free)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from apps.utils.schemas import (
    ApprovalItem,
    ChatMessage,
    PrepNoteStatus,
    StagedCalendarEvent,
)


class HealthResponse(BaseModel):
    """Safe health and background poller status payload."""

    status: str = "ok"
    poller_enabled: bool
    poller_running: bool
    poll_interval_seconds: int
    last_poll_at: datetime | None = None
    last_error: str | None = None


class GoogleAuthStartResponse(BaseModel):
    """Response returned when /api/v1/auth/google/start is called without redirect=1."""

    auth_url: str


class AuthMeResponse(BaseModel):
    """Browser-safe authenticated principal profile (never includes OAuth tokens)."""

    principal_id: UUID
    email: str
    display_name: str | None = None
    google_connected: bool
    calendar_connected: bool = False
    scopes: list[str] = Field(default_factory=list)


class LogoutResponse(BaseModel):
    """Response confirming HTTP-only session cookie removal."""

    status: str = "logged_out"


class GoogleDisconnectResponse(BaseModel):
    """Response confirming Gmail OAuth disconnection."""

    status: str = "disconnected"
    google_connected: bool = False


class ApprovalItemResponse(ApprovalItem):
    """Approval item enriched with linked staged calendar event details when applicable."""

    staged_event: StagedCalendarEvent | None = None


class ApproveRequest(BaseModel):
    """Optional edits applied by the principal when approving a staged item."""

    subject: str | None = None
    draft_body: str | None = None
    escalation_note: str | None = None


class RejectRequest(BaseModel):
    """Rejection payload for declining a staged draft or escalation item."""

    rejection_reason: str = ""


class ChatMessageRequest(BaseModel):
    """User message submitted to the conversational Executive Assistant."""

    message: str = Field(min_length=1, max_length=4000)
    session_id: UUID | None = None


class ChatSessionCreateRequest(BaseModel):
    """Optional title when starting a new chat session."""

    title: str | None = Field(default=None, max_length=80)


class ChatHistoryResponse(BaseModel):
    """Persisted chat history plus current status of any linked approval cards."""

    session_id: UUID | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    approvals: dict[int, ApprovalItemResponse] = Field(default_factory=dict)


class ChatTurnApiResponse(BaseModel):
    """API response after submitting a user query, with enriched staged_event if staged."""

    session_id: UUID | None = None
    user_message: ChatMessage
    assistant_message: ChatMessage
    approval_item: ApprovalItemResponse | None = None


class ChatClearResponse(BaseModel):
    """Response after clearing principal chat history."""

    deleted: int = 0


class CalendarFreeBusyRequest(BaseModel):
    """Request payload for checking Google Calendar schedule & free/busy availability."""

    start_time: datetime
    end_time: datetime
    calendar_id: str = "primary"
    timezone: str | None = None


class PrepNoteStatusUpdate(BaseModel):
    """Request payload for updating a meeting prep note status."""

    status: PrepNoteStatus
