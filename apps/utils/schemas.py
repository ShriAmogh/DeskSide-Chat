"""Shared Pydantic v2 domain schemas aligned with the Supabase Postgres schema."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

Classification = Literal["ROUTINE", "SENSITIVE"]
TriageStatus = Literal["triaged", "draft_staged", "escalated", "resolved", "ignored"]
ActionType = Literal[
    "gmail_send_draft", "gmail_escalated_review", "calendar_create_event"
]
ApprovalStatus = Literal[
    "pending_approval", "approved", "rejected", "escalated", "executed", "failed"
]
AuditSensitivityLevel = Literal["ROUTINE", "SENSITIVE", "SYSTEM"]


class Principal(BaseModel):
    """Authenticated principal record (founder/director)."""

    id: UUID
    email: str
    display_name: str | None = None
    created_at: datetime
    updated_at: datetime


class OAuthConnectionRecord(BaseModel):
    """Internal-only encrypted OAuth credential row from private.oauth_connections."""

    id: int | None = None
    principal_id: UUID
    provider: Literal["google"] = "google"
    google_email: str
    scopes: list[str] = Field(default_factory=list)
    encrypted_access_token: str = Field(repr=False)
    encrypted_refresh_token: str = Field(repr=False)
    token_expires_at: datetime | None = None
    gmail_history_id: str | None = None
    created_at: datetime
    updated_at: datetime

    def to_public(self) -> OAuthConnectionPublic:
        """Return safe projection without encrypted or raw OAuth tokens."""
        return OAuthConnectionPublic(
            provider=self.provider,
            google_email=self.google_email,
            scopes=list(self.scopes),
            token_expires_at=self.token_expires_at,
            gmail_history_id=self.gmail_history_id,
            connected=True,
        )


class OAuthConnectionPublic(BaseModel):
    """Browser-safe OAuth connection metadata (never includes tokens)."""

    provider: Literal["google"] = "google"
    google_email: str
    scopes: list[str] = Field(default_factory=list)
    token_expires_at: datetime | None = None
    gmail_history_id: str | None = None
    connected: bool = True


class AssistantRules(BaseModel):
    """Per-principal sensitivity rules, VIP senders, reply templates, and brief prefs."""

    principal_id: UUID
    access_permissions: dict[str, Any] = Field(
        default_factory=lambda: {
            "gmail_read": True,
            "gmail_draft": True,
            "gmail_send_requires_approval": True,
            "calendar_read": True,
            "calendar_write": True,
        }
    )
    sensitivity_keywords: list[str] = Field(default_factory=list)
    vip_senders: list[str] = Field(default_factory=list)
    reply_templates: dict[str, Any] = Field(default_factory=dict)
    daily_brief_time: str = "08:30"
    timezone: str = "Asia/Kolkata"
    updated_at: datetime


class AssistantRulesUpdate(BaseModel):
    """Partial update payload for assistant_rules."""

    access_permissions: dict[str, Any] | None = None
    sensitivity_keywords: list[str] | None = None
    vip_senders: list[str] | None = None
    reply_templates: dict[str, Any] | None = None
    daily_brief_time: str | None = None
    timezone: str | None = None


class TriagedEmail(BaseModel):
    """Triaged Gmail message metadata and classification (never stores raw email body)."""

    id: int
    principal_id: UUID
    gmail_message_id: str
    gmail_thread_id: str
    sender_email: str
    sender_name: str | None = None
    subject: str
    redacted_summary: str | None = None
    received_at: datetime
    classification: Classification
    sensitivity_reasons: list[str] = Field(default_factory=list)
    triage_status: TriageStatus
    correlation_id: UUID
    created_at: datetime


class ApprovalItem(BaseModel):
    """Staged action or human escalation checkpoint in public.approval_queue."""

    id: int
    principal_id: UUID
    triaged_email_id: int | None = None
    action_type: ActionType
    sensitivity_level: Classification
    status: ApprovalStatus
    gmail_draft_id: str | None = None
    gmail_thread_id: str | None = None
    recipient_email: str | None = None
    subject: str | None = None
    draft_body: str | None = None
    escalation_note: str | None = None
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    executed_at: datetime | None = None
    rejection_reason: str | None = None
    correlation_id: UUID
    created_at: datetime
    updated_at: datetime


class AuditLogEntry(BaseModel):
    """Immutable audit trail entry in public.audit_logs."""

    id: int
    principal_id: UUID
    correlation_id: UUID
    action_type: str
    sensitivity_level: AuditSensitivityLevel
    approval_status: str
    payload_summary: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DailyBrief(BaseModel):
    """Daily Brief summary for the principal (Mail + Phase 2 Calendar & Prep Notes)."""

    principal_id: UUID
    generated_at: datetime
    timezone: str
    daily_brief_time: str
    counts: dict[str, int]
    escalated_items: list[dict[str, Any]] = Field(default_factory=list)
    pending_drafts: list[dict[str, Any]] = Field(default_factory=list)
    follow_up_items: list[dict[str, Any]] = Field(default_factory=list)
    calendar_connected: bool = False
    todays_events: list[CalendarEventItem] = Field(default_factory=list)
    upcoming_prep_notes: list[MeetingPrepNote] = Field(default_factory=list)
    calendar_phase_2_notice: str | None = (
        "Calendar integration (clash-free freebusy & invite staging) is scheduled for Phase 2."
    )


class SyncResult(BaseModel):
    """Result summary for a single-flight Gmail inbox sync."""

    principal_id: UUID
    synced_messages: int = 0
    routine_staged: int = 0
    sensitive_escalated: int = 0
    skipped_existing: int = 0
    history_id: str | None = None
    used_fallback: bool = False
    correlation_id: UUID


class SessionPayload(BaseModel):
    """Signed HTTP-only session cookie payload."""

    principal_id: UUID
    email: str
    exp: int


class ChatEmailRef(BaseModel):
    """Safe reference to an email surfaced in chat for follow-up commands."""

    index: int
    gmail_message_id: str
    gmail_thread_id: str
    subject: str
    sender_email: str
    sender_name: str | None = None
    received_at: datetime | None = None


class ChatSession(BaseModel):
    """Persisted chat session in public.chat_sessions."""

    id: UUID
    principal_id: UUID
    title: str = "New Chat"
    created_at: datetime
    updated_at: datetime


class ChatMessage(BaseModel):
    """Persisted conversational message in public.chat_messages."""

    id: int
    principal_id: UUID
    session_id: UUID | None = None
    role: Literal["user", "assistant"]
    content: str
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    email_refs: list[ChatEmailRef] = Field(default_factory=list)
    approval_id: int | None = None
    correlation_id: UUID
    created_at: datetime


class ChatTurnResponse(BaseModel):
    """API response after submitting a user query to the chat assistant."""

    session_id: UUID | None = None
    user_message: ChatMessage
    assistant_message: ChatMessage
    approval_item: ApprovalItem | None = None


PrepNoteStatus = Literal["active", "completed", "dismissed"]


class CalendarSummaryItem(BaseModel):
    """Google Calendar entry from calendarList.list."""

    id: str
    summary: str
    primary: bool = False
    time_zone: str | None = None
    access_role: str | None = None


class CalendarEventItem(BaseModel):
    """Google Calendar event projection."""

    id: str
    calendar_id: str = "primary"
    summary: str
    description: str | None = None
    location: str | None = None
    start_time: datetime
    end_time: datetime
    is_all_day: bool = False
    transparency: str = "opaque"
    status: str = "confirmed"
    html_link: str | None = None
    meet_link: str | None = None
    attendees: list[str] = Field(default_factory=list)


class BusyInterval(BaseModel):
    """Busy window returned by freebusy.query."""

    start: datetime
    end: datetime


class FreeBusyResult(BaseModel):
    """Result from Google Calendar freebusy.query."""

    calendar_id: str = "primary"
    time_min: datetime
    time_max: datetime
    busy_intervals: list[BusyInterval] = Field(default_factory=list)


class SuggestedSlot(BaseModel):
    """Conflict-free alternative meeting window."""

    start_time: datetime
    end_time: datetime


class AvailabilityCheckResult(BaseModel):
    """Combined events.list + freebusy.query availability report."""

    calendar_id: str = "primary"
    time_min: datetime
    time_max: datetime
    is_free: bool
    conflicting_events: list[CalendarEventItem] = Field(default_factory=list)
    busy_intervals: list[BusyInterval] = Field(default_factory=list)
    suggested_slots: list[SuggestedSlot] = Field(default_factory=list)
    checked_at: datetime


class CalendarStageRequest(BaseModel):
    """Input payload for staging a clash-free Google Calendar event for approval."""

    summary: str
    start_time: datetime
    end_time: datetime
    timezone: str | None = None
    calendar_id: str = "primary"
    description: str | None = None
    location: str | None = None
    attendees: list[str] = Field(default_factory=list)
    add_google_meet: bool = False
    triaged_email_id: int | None = None


class StagedCalendarEvent(BaseModel):
    """Persisted row in public.staged_calendar_events."""

    id: int
    principal_id: UUID
    approval_id: int
    triaged_email_id: int | None = None
    calendar_id: str = "primary"
    summary: str
    description: str | None = None
    location: str | None = None
    start_time: datetime
    end_time: datetime
    timezone: str
    attendees: list[str] = Field(default_factory=list)
    add_google_meet: bool = False
    freebusy_checked_at: datetime
    google_event_id: str | None = None
    html_link: str | None = None
    meet_link: str | None = None
    created_at: datetime
    updated_at: datetime


class CalendarStageOutcome(BaseModel):
    """Combined output of staging a calendar event."""

    approval_item: ApprovalItem
    staged_event: StagedCalendarEvent
    availability: AvailabilityCheckResult


class MeetingPrepNote(BaseModel):
    """Persisted row in public.meeting_prep_notes."""

    id: int
    principal_id: UUID
    google_event_id: str | None = None
    event_summary: str
    event_start: datetime | None = None
    prep_notes: str
    reminder_at: datetime | None = None
    status: PrepNoteStatus = "active"
    correlation_id: UUID
    created_at: datetime
    updated_at: datetime


class MeetingPrepNoteCreate(BaseModel):
    """Input payload for creating a meeting prep note / reminder."""

    google_event_id: str | None = None
    event_summary: str
    event_start: datetime | None = None
    prep_notes: str
    reminder_at: datetime | None = None


DailyBrief.model_rebuild()

