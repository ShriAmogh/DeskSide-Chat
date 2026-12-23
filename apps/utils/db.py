"""Database pool, RLS transaction context, and repository store interfaces."""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator, Literal, Protocol, runtime_checkable
from urllib.parse import quote, unquote
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from apps.utils.config import get_settings
from apps.utils.logging import get_logger
from apps.utils.redaction import redact_mapping
from apps.utils.schemas import (
    ActionType,
    ApprovalItem,
    ApprovalStatus,
    AssistantRules,
    AssistantRulesUpdate,
    AuditLogEntry,
    AuditSensitivityLevel,
    ChatEmailRef,
    ChatMessage,
    ChatSession,
    Classification,
    MeetingPrepNote,
    OAuthConnectionRecord,
    PrepNoteStatus,
    Principal,
    StagedCalendarEvent,
    TriagedEmail,
    TriageStatus,
)

DEFAULT_REPLY_TEMPLATES: dict[str, str] = {
    "salutation": "Hi {recipient_name},",
    "signature": "Best regards,\n{principal_name}",
    "schedule_reply": "Thank you for your email. This is scheduled for tomorrow. Please let me know if you need any adjustments.",
    "meeting_confirmation": "I am writing to confirm our meeting scheduled for {meeting_time}.\n\nPlease let me know if this time still works on your end.",
    "follow_up": "I wanted to follow up on {topic}. Please let me know your thoughts when you have a moment.",
    "general": "{body}",
}

logger = get_logger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_database_url(database_url: str) -> str:
    """Percent-encode special characters (e.g. '@') in Postgres userinfo safely."""
    if not database_url or "://" not in database_url:
        return database_url
    scheme, rest = database_url.split("://", 1)
    if "@" not in rest:
        return database_url

    # Split authority/path/query at the last '@' before host so '@' in passwords works.
    at_idx = rest.rfind("@")
    userinfo = rest[:at_idx]
    host_and_rest = rest[at_idx + 1 :]
    if ":" in userinfo:
        username, password = userinfo.split(":", 1)
        enc_user = quote(unquote(username), safe="")
        enc_pass = quote(unquote(password), safe="")
        return f"{scheme}://{enc_user}:{enc_pass}@{host_and_rest}"
    enc_user = quote(unquote(userinfo), safe="")
    return f"{scheme}://{enc_user}@{host_and_rest}"


def deterministic_principal_uuid(email: str) -> UUID:
    """Derive a deterministic UUIDv5 for a principal email when no id is supplied."""
    normalized = email.strip().lower()
    return uuid.uuid5(uuid.NAMESPACE_URL, f"mailto:{normalized}")


@runtime_checkable
class EAStore(Protocol):
    """Repository interface implemented by both PostgresStore and InMemoryStore."""

    def open(self) -> None: ...
    def close(self) -> None: ...

    def transaction(self, principal_id: UUID | None = None) -> Iterator[Any]: ...
    def advisory_lock(self, principal_id: UUID) -> Iterator[None]: ...

    # Principals
    def upsert_principal(
        self,
        email: str,
        display_name: str | None = None,
        principal_id: UUID | None = None,
    ) -> Principal: ...
    def get_principal(self, principal_id: UUID) -> Principal | None: ...
    def get_principal_by_email(self, email: str) -> Principal | None: ...

    # OAuth Connections (private.oauth_connections)
    def upsert_oauth_connection(
        self,
        principal_id: UUID,
        provider: Literal["google"],
        google_email: str,
        scopes: list[str],
        encrypted_access_token: str,
        encrypted_refresh_token: str,
        token_expires_at: datetime | None,
        gmail_history_id: str | None = None,
    ) -> OAuthConnectionRecord: ...
    def get_oauth_connection(
        self, principal_id: UUID, provider: Literal["google"] = "google"
    ) -> OAuthConnectionRecord | None: ...
    def update_oauth_tokens(
        self,
        principal_id: UUID,
        provider: Literal["google"],
        encrypted_access_token: str,
        token_expires_at: datetime | None,
        encrypted_refresh_token: str | None = None,
    ) -> OAuthConnectionRecord | None: ...
    def update_gmail_history_id(
        self, principal_id: UUID, history_id: str
    ) -> None: ...
    def delete_oauth_connection(
        self, principal_id: UUID, provider: Literal["google"] = "google"
    ) -> bool: ...
    def list_connected_principal_ids(
        self, provider: Literal["google"] = "google"
    ) -> list[UUID]: ...

    # Assistant Rules
    def get_or_create_rules(self, principal_id: UUID) -> AssistantRules: ...
    def update_rules(
        self, principal_id: UUID, update: AssistantRulesUpdate
    ) -> AssistantRules: ...

    # Triaged Emails
    def get_triaged_email(
        self, principal_id: UUID, triaged_email_id: int
    ) -> TriagedEmail | None: ...
    def get_triaged_email_by_gmail_id(
        self, principal_id: UUID, gmail_message_id: str
    ) -> TriagedEmail | None: ...
    def create_triaged_email(
        self,
        principal_id: UUID,
        gmail_message_id: str,
        gmail_thread_id: str,
        sender_email: str,
        sender_name: str | None,
        subject: str,
        redacted_summary: str | None,
        received_at: datetime,
        classification: Classification,
        sensitivity_reasons: list[str],
        triage_status: TriageStatus,
        correlation_id: UUID,
    ) -> TriagedEmail: ...
    def update_triaged_email_status(
        self,
        principal_id: UUID,
        triaged_email_id: int,
        triage_status: TriageStatus,
    ) -> TriagedEmail | None: ...
    def list_triaged_emails(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[TriagedEmail]: ...

    # Approval Queue
    def create_approval_item(
        self,
        principal_id: UUID,
        triaged_email_id: int | None,
        action_type: ActionType,
        sensitivity_level: Classification,
        status: ApprovalStatus,
        correlation_id: UUID,
        gmail_draft_id: str | None = None,
        gmail_thread_id: str | None = None,
        recipient_email: str | None = None,
        subject: str | None = None,
        draft_body: str | None = None,
        escalation_note: str | None = None,
    ) -> ApprovalItem: ...
    def get_approval_item(
        self, principal_id: UUID, approval_id: int
    ) -> ApprovalItem | None: ...
    def list_approval_items(
        self,
        principal_id: UUID,
        status: ApprovalStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ApprovalItem]: ...
    def update_approval_item(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        status: ApprovalStatus | None = None,
        subject: str | None = None,
        draft_body: str | None = None,
        escalation_note: str | None = None,
        approved_by: UUID | None = None,
        approved_at: datetime | None = None,
        executed_at: datetime | None = None,
        rejection_reason: str | None = None,
    ) -> ApprovalItem | None: ...

    # Audit Logs
    def create_audit_log(
        self,
        principal_id: UUID,
        correlation_id: UUID,
        action_type: str,
        sensitivity_level: AuditSensitivityLevel,
        approval_status: str,
        payload_summary: dict[str, Any] | None = None,
    ) -> AuditLogEntry: ...
    def list_audit_logs(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[AuditLogEntry]: ...

    # Chat Sessions & Messages
    def create_chat_session(
        self, principal_id: UUID, title: str = "New Chat"
    ) -> ChatSession: ...
    def list_chat_sessions(
        self, principal_id: UUID, limit: int = 30
    ) -> list[ChatSession]: ...
    def get_chat_session(
        self, principal_id: UUID, session_id: UUID
    ) -> ChatSession | None: ...
    def touch_chat_session(
        self, principal_id: UUID, session_id: UUID, title: str | None = None
    ) -> ChatSession | None: ...
    def create_chat_message(
        self,
        principal_id: UUID,
        role: Literal["user", "assistant"],
        content: str,
        correlation_id: UUID,
        *,
        session_id: UUID | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        email_refs: list[ChatEmailRef] | None = None,
        approval_id: int | None = None,
    ) -> ChatMessage: ...
    def list_chat_messages(
        self, principal_id: UUID, limit: int = 50, session_id: UUID | None = None
    ) -> list[ChatMessage]: ...
    def clear_chat_messages(
        self, principal_id: UUID, session_id: UUID | None = None
    ) -> int: ...

    # Staged Calendar Events (Phase 2)
    def create_staged_calendar_event(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        triaged_email_id: int | None = None,
        calendar_id: str = "primary",
        summary: str,
        description: str | None = None,
        location: str | None = None,
        start_time: datetime,
        end_time: datetime,
        timezone: str,
        attendees: list[str] | None = None,
        add_google_meet: bool = False,
        freebusy_checked_at: datetime,
    ) -> StagedCalendarEvent: ...
    def get_staged_calendar_event_by_approval(
        self, principal_id: UUID, approval_id: int
    ) -> StagedCalendarEvent | None: ...
    def list_staged_calendar_events(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[StagedCalendarEvent]: ...
    def update_staged_calendar_event_committed(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        google_event_id: str,
        html_link: str | None = None,
        meet_link: str | None = None,
    ) -> StagedCalendarEvent | None: ...

    # Meeting Prep Notes (Phase 2)
    def create_prep_note(
        self,
        principal_id: UUID,
        *,
        google_event_id: str | None = None,
        event_summary: str,
        event_start: datetime | None = None,
        prep_notes: str,
        reminder_at: datetime | None = None,
        correlation_id: UUID,
    ) -> MeetingPrepNote: ...
    def list_prep_notes(
        self,
        principal_id: UUID,
        status: PrepNoteStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MeetingPrepNote]: ...
    def update_prep_note_status(
        self,
        principal_id: UUID,
        note_id: int,
        status: PrepNoteStatus,
    ) -> MeetingPrepNote | None: ...


class PostgresStore:
    """Direct Supabase Postgres repository via psycopg_pool (Supavisor compatible)."""

    def __init__(
        self,
        database_url: str | None = None,
        min_size: int = 1,
        max_size: int = 10,
    ) -> None:
        raw_url = database_url if database_url is not None else get_settings().database_url
        if not raw_url:
            raise ValueError("DATABASE_URL must be configured for PostgresStore")
        self._database_url = normalize_database_url(raw_url)
        self._pool = ConnectionPool(
            conninfo=self._database_url,
            min_size=min_size,
            max_size=max_size,
            timeout=5.0,
            open=False,
            kwargs={
                "prepare_threshold": None,
                "row_factory": dict_row,
                "connect_timeout": 5,
            },
        )
        self._opened = False
        self._lock = threading.Lock()

    def open(self) -> None:
        with self._lock:
            if not self._opened:
                self._pool.open(wait=False)
                self._opened = True
                logger.info("Postgres connection pool opened")

    def close(self) -> None:
        with self._lock:
            if self._opened:
                self._pool.close(timeout=2.0)
                self._opened = False
                logger.info("Postgres connection pool closed")

    def _ensure_open(self) -> None:
        if not self._opened:
            self.open()

    @contextmanager
    def transaction(self, principal_id: UUID | str | None = None) -> Iterator[Any]:
        """Yield a psycopg connection inside a transaction with RLS principal GUC set."""
        self._ensure_open()
        with self._pool.connection() as conn:
            with conn.transaction():
                if principal_id is not None:
                    conn.execute(
                        "SELECT set_config('app.current_principal_id', %s, true)",
                        (str(principal_id),),
                    )
                yield conn

    @contextmanager
    def advisory_lock(self, principal_id: UUID) -> Iterator[None]:
        """Acquire a transaction-scoped Postgres advisory lock for single-flight per principal."""
        with self.transaction(principal_id) as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (f"ea_sync:{principal_id}",),
            )
            yield

    # ------------------------------------------------------------------
    # Principals
    # ------------------------------------------------------------------
    def upsert_principal(
        self,
        email: str,
        display_name: str | None = None,
        principal_id: UUID | None = None,
    ) -> Principal:
        normalized_email = email.strip().lower()
        target_id = principal_id or deterministic_principal_uuid(normalized_email)
        with self.transaction(target_id) as conn:
            existing = conn.execute(
                "SELECT id, email, display_name, created_at, updated_at "
                "FROM public.principals WHERE email = %s",
                (normalized_email,),
            ).fetchone()
            if existing:
                row = conn.execute(
                    "UPDATE public.principals "
                    "SET display_name = COALESCE(%s, display_name), updated_at = now() "
                    "WHERE id = %s "
                    "RETURNING id, email, display_name, created_at, updated_at",
                    (display_name, existing["id"]),
                ).fetchone()
            else:
                row = conn.execute(
                    "INSERT INTO public.principals (id, email, display_name) "
                    "VALUES (%s, %s, %s) "
                    "ON CONFLICT (email) DO UPDATE SET "
                    "display_name = COALESCE(EXCLUDED.display_name, public.principals.display_name), "
                    "updated_at = now() "
                    "RETURNING id, email, display_name, created_at, updated_at",
                    (target_id, normalized_email, display_name),
                ).fetchone()
        return Principal.model_validate(row)

    def get_principal(self, principal_id: UUID) -> Principal | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                "SELECT id, email, display_name, created_at, updated_at "
                "FROM public.principals WHERE id = %s",
                (principal_id,),
            ).fetchone()
        return Principal.model_validate(row) if row else None

    def get_principal_by_email(self, email: str) -> Principal | None:
        normalized_email = email.strip().lower()
        candidate_id = deterministic_principal_uuid(normalized_email)
        with self.transaction(candidate_id) as conn:
            row = conn.execute(
                "SELECT id, email, display_name, created_at, updated_at "
                "FROM public.principals WHERE email = %s",
                (normalized_email,),
            ).fetchone()
        return Principal.model_validate(row) if row else None

    # ------------------------------------------------------------------
    # OAuth Connections (private.oauth_connections)
    # ------------------------------------------------------------------
    def upsert_oauth_connection(
        self,
        principal_id: UUID,
        provider: Literal["google"],
        google_email: str,
        scopes: list[str],
        encrypted_access_token: str,
        encrypted_refresh_token: str,
        token_expires_at: datetime | None,
        gmail_history_id: str | None = None,
    ) -> OAuthConnectionRecord:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO private.oauth_connections (
                    principal_id, provider, google_email, scopes,
                    encrypted_access_token, encrypted_refresh_token,
                    token_expires_at, gmail_history_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (principal_id, provider) DO UPDATE SET
                    google_email = EXCLUDED.google_email,
                    scopes = EXCLUDED.scopes,
                    encrypted_access_token = EXCLUDED.encrypted_access_token,
                    encrypted_refresh_token = EXCLUDED.encrypted_refresh_token,
                    token_expires_at = EXCLUDED.token_expires_at,
                    gmail_history_id = COALESCE(EXCLUDED.gmail_history_id, private.oauth_connections.gmail_history_id),
                    updated_at = now()
                RETURNING id, principal_id, provider, google_email, scopes,
                          encrypted_access_token, encrypted_refresh_token,
                          token_expires_at, gmail_history_id, created_at, updated_at
                """,
                (
                    principal_id,
                    provider,
                    google_email.strip().lower(),
                    scopes,
                    encrypted_access_token,
                    encrypted_refresh_token,
                    token_expires_at,
                    gmail_history_id,
                ),
            ).fetchone()
        return OAuthConnectionRecord.model_validate(row)

    def get_oauth_connection(
        self, principal_id: UUID, provider: Literal["google"] = "google"
    ) -> OAuthConnectionRecord | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT id, principal_id, provider, google_email, scopes,
                       encrypted_access_token, encrypted_refresh_token,
                       token_expires_at, gmail_history_id, created_at, updated_at
                FROM private.oauth_connections
                WHERE principal_id = %s AND provider = %s
                """,
                (principal_id, provider),
            ).fetchone()
        return OAuthConnectionRecord.model_validate(row) if row else None

    def update_oauth_tokens(
        self,
        principal_id: UUID,
        provider: Literal["google"],
        encrypted_access_token: str,
        token_expires_at: datetime | None,
        encrypted_refresh_token: str | None = None,
    ) -> OAuthConnectionRecord | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                UPDATE private.oauth_connections
                SET encrypted_access_token = %s,
                    token_expires_at = %s,
                    encrypted_refresh_token = COALESCE(%s, encrypted_refresh_token),
                    updated_at = now()
                WHERE principal_id = %s AND provider = %s
                RETURNING id, principal_id, provider, google_email, scopes,
                          encrypted_access_token, encrypted_refresh_token,
                          token_expires_at, gmail_history_id, created_at, updated_at
                """,
                (
                    encrypted_access_token,
                    token_expires_at,
                    encrypted_refresh_token,
                    principal_id,
                    provider,
                ),
            ).fetchone()
        return OAuthConnectionRecord.model_validate(row) if row else None

    def update_gmail_history_id(self, principal_id: UUID, history_id: str) -> None:
        with self.transaction(principal_id) as conn:
            conn.execute(
                """
                UPDATE private.oauth_connections
                SET gmail_history_id = %s, updated_at = now()
                WHERE principal_id = %s AND provider = 'google'
                """,
                (history_id, principal_id),
            )

    def delete_oauth_connection(
        self, principal_id: UUID, provider: Literal["google"] = "google"
    ) -> bool:
        with self.transaction(principal_id) as conn:
            cur = conn.execute(
                "DELETE FROM private.oauth_connections WHERE principal_id = %s AND provider = %s",
                (principal_id, provider),
            )
            return cur.rowcount > 0

    def list_connected_principal_ids(
        self, provider: Literal["google"] = "google"
    ) -> list[UUID]:
        with self.transaction(None) as conn:
            rows = conn.execute(
                "SELECT principal_id FROM private.oauth_connections WHERE provider = %s",
                (provider,),
            ).fetchall()
        return [row["principal_id"] for row in rows]

    # ------------------------------------------------------------------
    # Assistant Rules
    # ------------------------------------------------------------------
    def get_or_create_rules(self, principal_id: UUID) -> AssistantRules:
        default_permissions = {
            "gmail_read": True,
            "gmail_draft": True,
            "gmail_send_requires_approval": True,
            "calendar_read": True,
            "calendar_write": True,
        }
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT principal_id, access_permissions, sensitivity_keywords,
                       vip_senders, reply_templates, daily_brief_time, timezone, updated_at
                FROM public.assistant_rules
                WHERE principal_id = %s
                """,
                (principal_id,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    """
                    INSERT INTO public.assistant_rules (
                        principal_id, access_permissions, sensitivity_keywords,
                        vip_senders, reply_templates, daily_brief_time, timezone
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (principal_id) DO UPDATE SET
                        principal_id = EXCLUDED.principal_id
                    RETURNING principal_id, access_permissions, sensitivity_keywords,
                              vip_senders, reply_templates, daily_brief_time, timezone, updated_at
                    """,
                    (
                        principal_id,
                        Jsonb(default_permissions),
                        [],
                        [],
                        Jsonb(dict(DEFAULT_REPLY_TEMPLATES)),
                        "08:30",
                        "Asia/Kolkata",
                    ),
                ).fetchone()
        return AssistantRules.model_validate(row)

    def update_rules(
        self, principal_id: UUID, update: AssistantRulesUpdate
    ) -> AssistantRules:
        current = self.get_or_create_rules(principal_id)
        access_permissions = (
            update.access_permissions
            if update.access_permissions is not None
            else current.access_permissions
        )
        sensitivity_keywords = (
            update.sensitivity_keywords
            if update.sensitivity_keywords is not None
            else current.sensitivity_keywords
        )
        vip_senders = (
            update.vip_senders if update.vip_senders is not None else current.vip_senders
        )
        reply_templates = (
            update.reply_templates
            if update.reply_templates is not None
            else current.reply_templates
        )
        daily_brief_time = (
            update.daily_brief_time
            if update.daily_brief_time is not None
            else current.daily_brief_time
        )
        tz = update.timezone if update.timezone is not None else current.timezone

        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                UPDATE public.assistant_rules
                SET access_permissions = %s,
                    sensitivity_keywords = %s,
                    vip_senders = %s,
                    reply_templates = %s,
                    daily_brief_time = %s,
                    timezone = %s,
                    updated_at = now()
                WHERE principal_id = %s
                RETURNING principal_id, access_permissions, sensitivity_keywords,
                          vip_senders, reply_templates, daily_brief_time, timezone, updated_at
                """,
                (
                    Jsonb(access_permissions),
                    sensitivity_keywords,
                    vip_senders,
                    Jsonb(reply_templates),
                    daily_brief_time,
                    tz,
                    principal_id,
                ),
            ).fetchone()
        return AssistantRules.model_validate(row)

    # ------------------------------------------------------------------
    # Triaged Emails
    # ------------------------------------------------------------------
    def get_triaged_email(
        self, principal_id: UUID, triaged_email_id: int
    ) -> TriagedEmail | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT id, principal_id, gmail_message_id, gmail_thread_id,
                       sender_email, sender_name, subject, redacted_summary,
                       received_at, classification, sensitivity_reasons,
                       triage_status, correlation_id, created_at
                FROM public.triaged_emails
                WHERE principal_id = %s AND id = %s
                """,
                (principal_id, triaged_email_id),
            ).fetchone()
        return TriagedEmail.model_validate(row) if row else None

    def get_triaged_email_by_gmail_id(
        self, principal_id: UUID, gmail_message_id: str
    ) -> TriagedEmail | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT id, principal_id, gmail_message_id, gmail_thread_id,
                       sender_email, sender_name, subject, redacted_summary,
                       received_at, classification, sensitivity_reasons,
                       triage_status, correlation_id, created_at
                FROM public.triaged_emails
                WHERE principal_id = %s AND gmail_message_id = %s
                """,
                (principal_id, gmail_message_id),
            ).fetchone()
        return TriagedEmail.model_validate(row) if row else None

    def create_triaged_email(
        self,
        principal_id: UUID,
        gmail_message_id: str,
        gmail_thread_id: str,
        sender_email: str,
        sender_name: str | None,
        subject: str,
        redacted_summary: str | None,
        received_at: datetime,
        classification: Classification,
        sensitivity_reasons: list[str],
        triage_status: TriageStatus,
        correlation_id: UUID,
    ) -> TriagedEmail:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.triaged_emails (
                    principal_id, gmail_message_id, gmail_thread_id,
                    sender_email, sender_name, subject, redacted_summary,
                    received_at, classification, sensitivity_reasons,
                    triage_status, correlation_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, principal_id, gmail_message_id, gmail_thread_id,
                          sender_email, sender_name, subject, redacted_summary,
                          received_at, classification, sensitivity_reasons,
                          triage_status, correlation_id, created_at
                """,
                (
                    principal_id,
                    gmail_message_id,
                    gmail_thread_id,
                    sender_email,
                    sender_name,
                    subject,
                    redacted_summary,
                    received_at,
                    classification,
                    sensitivity_reasons,
                    triage_status,
                    correlation_id,
                ),
            ).fetchone()
        return TriagedEmail.model_validate(row)

    def update_triaged_email_status(
        self,
        principal_id: UUID,
        triaged_email_id: int,
        triage_status: TriageStatus,
    ) -> TriagedEmail | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                UPDATE public.triaged_emails
                SET triage_status = %s
                WHERE principal_id = %s AND id = %s
                RETURNING id, principal_id, gmail_message_id, gmail_thread_id,
                          sender_email, sender_name, subject, redacted_summary,
                          received_at, classification, sensitivity_reasons,
                          triage_status, correlation_id, created_at
                """,
                (triage_status, principal_id, triaged_email_id),
            ).fetchone()
        return TriagedEmail.model_validate(row) if row else None

    def list_triaged_emails(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[TriagedEmail]:
        with self.transaction(principal_id) as conn:
            rows = conn.execute(
                """
                SELECT id, principal_id, gmail_message_id, gmail_thread_id,
                       sender_email, sender_name, subject, redacted_summary,
                       received_at, classification, sensitivity_reasons,
                       triage_status, correlation_id, created_at
                FROM public.triaged_emails
                WHERE principal_id = %s
                ORDER BY received_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                (principal_id, limit, offset),
            ).fetchall()
        return [TriagedEmail.model_validate(r) for r in rows]

    # ------------------------------------------------------------------
    # Approval Queue
    # ------------------------------------------------------------------
    def create_approval_item(
        self,
        principal_id: UUID,
        triaged_email_id: int | None,
        action_type: ActionType,
        sensitivity_level: Classification,
        status: ApprovalStatus,
        correlation_id: UUID,
        gmail_draft_id: str | None = None,
        gmail_thread_id: str | None = None,
        recipient_email: str | None = None,
        subject: str | None = None,
        draft_body: str | None = None,
        escalation_note: str | None = None,
    ) -> ApprovalItem:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.approval_queue (
                    principal_id, triaged_email_id, action_type, sensitivity_level,
                    status, gmail_draft_id, gmail_thread_id, recipient_email,
                    subject, draft_body, escalation_note, correlation_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, principal_id, triaged_email_id, action_type,
                          sensitivity_level, status, gmail_draft_id, gmail_thread_id,
                          recipient_email, subject, draft_body, escalation_note,
                          approved_by, approved_at, executed_at, rejection_reason,
                          correlation_id, created_at, updated_at
                """,
                (
                    principal_id,
                    triaged_email_id,
                    action_type,
                    sensitivity_level,
                    status,
                    gmail_draft_id,
                    gmail_thread_id,
                    recipient_email,
                    subject,
                    draft_body,
                    escalation_note,
                    correlation_id,
                ),
            ).fetchone()
        return ApprovalItem.model_validate(row)

    def get_approval_item(
        self, principal_id: UUID, approval_id: int
    ) -> ApprovalItem | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT id, principal_id, triaged_email_id, action_type,
                       sensitivity_level, status, gmail_draft_id, gmail_thread_id,
                       recipient_email, subject, draft_body, escalation_note,
                       approved_by, approved_at, executed_at, rejection_reason,
                       correlation_id, created_at, updated_at
                FROM public.approval_queue
                WHERE principal_id = %s AND id = %s
                """,
                (principal_id, approval_id),
            ).fetchone()
        return ApprovalItem.model_validate(row) if row else None

    def list_approval_items(
        self,
        principal_id: UUID,
        status: ApprovalStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ApprovalItem]:
        with self.transaction(principal_id) as conn:
            if status is not None:
                rows = conn.execute(
                    """
                    SELECT id, principal_id, triaged_email_id, action_type,
                           sensitivity_level, status, gmail_draft_id, gmail_thread_id,
                           recipient_email, subject, draft_body, escalation_note,
                           approved_by, approved_at, executed_at, rejection_reason,
                           correlation_id, created_at, updated_at
                    FROM public.approval_queue
                    WHERE principal_id = %s AND status = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (principal_id, status, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, principal_id, triaged_email_id, action_type,
                           sensitivity_level, status, gmail_draft_id, gmail_thread_id,
                           recipient_email, subject, draft_body, escalation_note,
                           approved_by, approved_at, executed_at, rejection_reason,
                           correlation_id, created_at, updated_at
                    FROM public.approval_queue
                    WHERE principal_id = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (principal_id, limit, offset),
                ).fetchall()
        return [ApprovalItem.model_validate(r) for r in rows]

    def update_approval_item(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        status: ApprovalStatus | None = None,
        subject: str | None = None,
        draft_body: str | None = None,
        escalation_note: str | None = None,
        approved_by: UUID | None = None,
        approved_at: datetime | None = None,
        executed_at: datetime | None = None,
        rejection_reason: str | None = None,
    ) -> ApprovalItem | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                UPDATE public.approval_queue
                SET status = COALESCE(%s, status),
                    subject = COALESCE(%s, subject),
                    draft_body = COALESCE(%s, draft_body),
                    escalation_note = COALESCE(%s, escalation_note),
                    approved_by = COALESCE(%s, approved_by),
                    approved_at = COALESCE(%s, approved_at),
                    executed_at = COALESCE(%s, executed_at),
                    rejection_reason = COALESCE(%s, rejection_reason),
                    updated_at = now()
                WHERE principal_id = %s AND id = %s
                RETURNING id, principal_id, triaged_email_id, action_type,
                          sensitivity_level, status, gmail_draft_id, gmail_thread_id,
                          recipient_email, subject, draft_body, escalation_note,
                          approved_by, approved_at, executed_at, rejection_reason,
                          correlation_id, created_at, updated_at
                """,
                (
                    status,
                    subject,
                    draft_body,
                    escalation_note,
                    approved_by,
                    approved_at,
                    executed_at,
                    rejection_reason,
                    principal_id,
                    approval_id,
                ),
            ).fetchone()
        return ApprovalItem.model_validate(row) if row else None

    # ------------------------------------------------------------------
    # Audit Logs
    # ------------------------------------------------------------------
    def create_audit_log(
        self,
        principal_id: UUID,
        correlation_id: UUID,
        action_type: str,
        sensitivity_level: AuditSensitivityLevel,
        approval_status: str,
        payload_summary: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        safe_summary = redact_mapping(payload_summary or {})
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.audit_logs (
                    principal_id, correlation_id, action_type,
                    sensitivity_level, approval_status, payload_summary
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, principal_id, correlation_id, action_type,
                          sensitivity_level, approval_status, payload_summary, created_at
                """,
                (
                    principal_id,
                    correlation_id,
                    action_type,
                    sensitivity_level,
                    approval_status,
                    Jsonb(safe_summary),
                ),
            ).fetchone()
        return AuditLogEntry.model_validate(row)

    def list_audit_logs(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[AuditLogEntry]:
        with self.transaction(principal_id) as conn:
            rows = conn.execute(
                """
                SELECT id, principal_id, correlation_id, action_type,
                       sensitivity_level, approval_status, payload_summary, created_at
                FROM public.audit_logs
                WHERE principal_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                (principal_id, limit, offset),
            ).fetchall()
        return [AuditLogEntry.model_validate(r) for r in rows]

    # ------------------------------------------------------------------
    # Chat Messages
    # ------------------------------------------------------------------
    def create_chat_session(
        self, principal_id: UUID, title: str = "New Chat"
    ) -> ChatSession:
        cleaned_title = (title or "New Chat").strip()[:80] or "New Chat"
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.chat_sessions (principal_id, title)
                VALUES (%s, %s)
                RETURNING id, principal_id, title, created_at, updated_at
                """,
                (principal_id, cleaned_title),
            ).fetchone()
        return ChatSession.model_validate(row)

    def list_chat_sessions(
        self, principal_id: UUID, limit: int = 30
    ) -> list[ChatSession]:
        with self.transaction(principal_id) as conn:
            rows = conn.execute(
                """
                SELECT id, principal_id, title, created_at, updated_at
                FROM public.chat_sessions
                WHERE principal_id = %s
                ORDER BY updated_at DESC, created_at DESC
                LIMIT %s
                """,
                (principal_id, limit),
            ).fetchall()
        return [ChatSession.model_validate(r) for r in rows]

    def get_chat_session(
        self, principal_id: UUID, session_id: UUID
    ) -> ChatSession | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT id, principal_id, title, created_at, updated_at
                FROM public.chat_sessions
                WHERE principal_id = %s AND id = %s
                """,
                (principal_id, session_id),
            ).fetchone()
        return ChatSession.model_validate(row) if row else None

    def touch_chat_session(
        self, principal_id: UUID, session_id: UUID, title: str | None = None
    ) -> ChatSession | None:
        cleaned_title = title.strip()[:80] if title and title.strip() else None
        with self.transaction(principal_id) as conn:
            if cleaned_title:
                row = conn.execute(
                    """
                    UPDATE public.chat_sessions
                    SET updated_at = now(),
                        title = CASE WHEN title = 'New Chat' THEN %s ELSE title END
                    WHERE principal_id = %s AND id = %s
                    RETURNING id, principal_id, title, created_at, updated_at
                    """,
                    (cleaned_title, principal_id, session_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    UPDATE public.chat_sessions
                    SET updated_at = now()
                    WHERE principal_id = %s AND id = %s
                    RETURNING id, principal_id, title, created_at, updated_at
                    """,
                    (principal_id, session_id),
                ).fetchone()
        return ChatSession.model_validate(row) if row else None

    def create_chat_message(
        self,
        principal_id: UUID,
        role: Literal["user", "assistant"],
        content: str,
        correlation_id: UUID,
        *,
        session_id: UUID | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        email_refs: list[ChatEmailRef] | None = None,
        approval_id: int | None = None,
    ) -> ChatMessage:
        refs_payload = [
            r.model_dump(mode="json") if isinstance(r, ChatEmailRef) else r
            for r in (email_refs or [])
        ]
        tools_payload = redact_mapping({"calls": tool_calls or []}).get("calls", [])
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.chat_messages (
                    principal_id, session_id, role, content, tool_calls, email_refs,
                    approval_id, correlation_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, principal_id, session_id, role, content, tool_calls, email_refs,
                          approval_id, correlation_id, created_at
                """,
                (
                    principal_id,
                    session_id,
                    role,
                    content,
                    Jsonb(tools_payload),
                    Jsonb(refs_payload),
                    approval_id,
                    correlation_id,
                ),
            ).fetchone()
        return ChatMessage.model_validate(row)

    def list_chat_messages(
        self, principal_id: UUID, limit: int = 50, session_id: UUID | None = None
    ) -> list[ChatMessage]:
        with self.transaction(principal_id) as conn:
            if session_id is not None:
                rows = conn.execute(
                    """
                    SELECT id, principal_id, session_id, role, content, tool_calls, email_refs,
                           approval_id, correlation_id, created_at
                    FROM (
                        SELECT id, principal_id, session_id, role, content, tool_calls, email_refs,
                               approval_id, correlation_id, created_at
                        FROM public.chat_messages
                        WHERE principal_id = %s AND session_id = %s
                        ORDER BY created_at DESC, id DESC
                        LIMIT %s
                    ) sub
                    ORDER BY created_at ASC, id ASC
                    """,
                    (principal_id, session_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, principal_id, session_id, role, content, tool_calls, email_refs,
                           approval_id, correlation_id, created_at
                    FROM (
                        SELECT id, principal_id, session_id, role, content, tool_calls, email_refs,
                               approval_id, correlation_id, created_at
                        FROM public.chat_messages
                        WHERE principal_id = %s
                        ORDER BY created_at DESC, id DESC
                        LIMIT %s
                    ) sub
                    ORDER BY created_at ASC, id ASC
                    """,
                    (principal_id, limit),
                ).fetchall()
        return [ChatMessage.model_validate(r) for r in rows]

    def clear_chat_messages(
        self, principal_id: UUID, session_id: UUID | None = None
    ) -> int:
        with self.transaction(principal_id) as conn:
            if session_id is not None:
                cur = conn.execute(
                    "DELETE FROM public.chat_messages WHERE principal_id = %s AND session_id = %s",
                    (principal_id, session_id),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM public.chat_messages WHERE principal_id = %s",
                    (principal_id,),
                )
            return cur.rowcount

    # ------------------------------------------------------------------
    # Staged Calendar Events (Phase 2)
    # ------------------------------------------------------------------
    def create_staged_calendar_event(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        triaged_email_id: int | None = None,
        calendar_id: str = "primary",
        summary: str,
        description: str | None = None,
        location: str | None = None,
        start_time: datetime,
        end_time: datetime,
        timezone: str,
        attendees: list[str] | None = None,
        add_google_meet: bool = False,
        freebusy_checked_at: datetime,
    ) -> StagedCalendarEvent:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.staged_calendar_events (
                    principal_id, approval_id, triaged_email_id, calendar_id,
                    summary, description, location, start_time, end_time,
                    timezone, attendees, add_google_meet, freebusy_checked_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, principal_id, approval_id, triaged_email_id, calendar_id,
                          summary, description, location, start_time, end_time,
                          timezone, attendees, add_google_meet, freebusy_checked_at,
                          google_event_id, html_link, meet_link, created_at, updated_at
                """,
                (
                    principal_id,
                    approval_id,
                    triaged_email_id,
                    calendar_id,
                    summary,
                    description,
                    location,
                    start_time,
                    end_time,
                    timezone,
                    list(attendees or []),
                    add_google_meet,
                    freebusy_checked_at,
                ),
            ).fetchone()
        return StagedCalendarEvent.model_validate(row)

    def get_staged_calendar_event_by_approval(
        self, principal_id: UUID, approval_id: int
    ) -> StagedCalendarEvent | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                SELECT id, principal_id, approval_id, triaged_email_id, calendar_id,
                       summary, description, location, start_time, end_time,
                       timezone, attendees, add_google_meet, freebusy_checked_at,
                       google_event_id, html_link, meet_link, created_at, updated_at
                FROM public.staged_calendar_events
                WHERE principal_id = %s AND approval_id = %s
                """,
                (principal_id, approval_id),
            ).fetchone()
        return StagedCalendarEvent.model_validate(row) if row else None

    def list_staged_calendar_events(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[StagedCalendarEvent]:
        with self.transaction(principal_id) as conn:
            rows = conn.execute(
                """
                SELECT id, principal_id, approval_id, triaged_email_id, calendar_id,
                       summary, description, location, start_time, end_time,
                       timezone, attendees, add_google_meet, freebusy_checked_at,
                       google_event_id, html_link, meet_link, created_at, updated_at
                FROM public.staged_calendar_events
                WHERE principal_id = %s
                ORDER BY start_time ASC, id DESC
                LIMIT %s OFFSET %s
                """,
                (principal_id, limit, offset),
            ).fetchall()
        return [StagedCalendarEvent.model_validate(r) for r in rows]

    def update_staged_calendar_event_committed(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        google_event_id: str,
        html_link: str | None = None,
        meet_link: str | None = None,
    ) -> StagedCalendarEvent | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                UPDATE public.staged_calendar_events
                SET google_event_id = %s,
                    html_link = COALESCE(%s, html_link),
                    meet_link = COALESCE(%s, meet_link),
                    updated_at = now()
                WHERE principal_id = %s AND approval_id = %s
                RETURNING id, principal_id, approval_id, triaged_email_id, calendar_id,
                          summary, description, location, start_time, end_time,
                          timezone, attendees, add_google_meet, freebusy_checked_at,
                          google_event_id, html_link, meet_link, created_at, updated_at
                """,
                (google_event_id, html_link, meet_link, principal_id, approval_id),
            ).fetchone()
        return StagedCalendarEvent.model_validate(row) if row else None

    # ------------------------------------------------------------------
    # Meeting Prep Notes (Phase 2)
    # ------------------------------------------------------------------
    def create_prep_note(
        self,
        principal_id: UUID,
        *,
        google_event_id: str | None = None,
        event_summary: str,
        event_start: datetime | None = None,
        prep_notes: str,
        reminder_at: datetime | None = None,
        correlation_id: UUID,
    ) -> MeetingPrepNote:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                INSERT INTO public.meeting_prep_notes (
                    principal_id, google_event_id, event_summary,
                    event_start, prep_notes, reminder_at, status, correlation_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, 'active', %s)
                RETURNING id, principal_id, google_event_id, event_summary,
                          event_start, prep_notes, reminder_at, status,
                          correlation_id, created_at, updated_at
                """,
                (
                    principal_id,
                    google_event_id,
                    event_summary,
                    event_start,
                    prep_notes,
                    reminder_at,
                    correlation_id,
                ),
            ).fetchone()
        return MeetingPrepNote.model_validate(row)

    def list_prep_notes(
        self,
        principal_id: UUID,
        status: PrepNoteStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MeetingPrepNote]:
        with self.transaction(principal_id) as conn:
            if status is not None:
                rows = conn.execute(
                    """
                    SELECT id, principal_id, google_event_id, event_summary,
                           event_start, prep_notes, reminder_at, status,
                           correlation_id, created_at, updated_at
                    FROM public.meeting_prep_notes
                    WHERE principal_id = %s AND status = %s
                    ORDER BY COALESCE(event_start, created_at) ASC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (principal_id, status, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, principal_id, google_event_id, event_summary,
                           event_start, prep_notes, reminder_at, status,
                           correlation_id, created_at, updated_at
                    FROM public.meeting_prep_notes
                    WHERE principal_id = %s
                    ORDER BY COALESCE(event_start, created_at) ASC, id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (principal_id, limit, offset),
                ).fetchall()
        return [MeetingPrepNote.model_validate(r) for r in rows]

    def update_prep_note_status(
        self,
        principal_id: UUID,
        note_id: int,
        status: PrepNoteStatus,
    ) -> MeetingPrepNote | None:
        with self.transaction(principal_id) as conn:
            row = conn.execute(
                """
                UPDATE public.meeting_prep_notes
                SET status = %s,
                    updated_at = now()
                WHERE principal_id = %s AND id = %s
                RETURNING id, principal_id, google_event_id, event_summary,
                          event_start, prep_notes, reminder_at, status,
                          correlation_id, created_at, updated_at
                """,
                (status, principal_id, note_id),
            ).fetchone()
        return MeetingPrepNote.model_validate(row) if row else None


class InMemoryStore:
    """Thread-safe in-memory EAStore implementation for fast isolated tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._principals: dict[UUID, Principal] = {}
        self._oauth_connections: dict[tuple[UUID, str], OAuthConnectionRecord] = {}
        self._rules: dict[UUID, AssistantRules] = {}
        self._triaged_emails: dict[int, TriagedEmail] = {}
        self._approval_items: dict[int, ApprovalItem] = {}
        self._audit_logs: list[AuditLogEntry] = []
        self._chat_sessions: list[ChatSession] = []
        self._chat_messages: list[ChatMessage] = []
        self._staged_calendar_events: dict[int, StagedCalendarEvent] = {}
        self._prep_notes: dict[int, MeetingPrepNote] = {}
        self._seq_oauth = 0
        self._seq_triaged = 0
        self._seq_approval = 0
        self._seq_audit = 0
        self._seq_chat = 0
        self._seq_staged_cal = 0
        self._seq_prep_note = 0

    def open(self) -> None:
        return None

    def close(self) -> None:
        return None

    @contextmanager
    def transaction(self, principal_id: UUID | None = None) -> Iterator[None]:
        with self._lock:
            yield None

    @contextmanager
    def advisory_lock(self, principal_id: UUID) -> Iterator[None]:
        with self._lock:
            yield None

    def upsert_principal(
        self,
        email: str,
        display_name: str | None = None,
        principal_id: UUID | None = None,
    ) -> Principal:
        normalized_email = email.strip().lower()
        with self._lock:
            now = _utcnow()
            existing = self.get_principal_by_email(normalized_email)
            if existing:
                updated = existing.model_copy(
                    update={
                        "display_name": display_name or existing.display_name,
                        "updated_at": now,
                    }
                )
                self._principals[updated.id] = updated
                return updated

            pid = principal_id or deterministic_principal_uuid(normalized_email)
            principal = Principal(
                id=pid,
                email=normalized_email,
                display_name=display_name,
                created_at=now,
                updated_at=now,
            )
            self._principals[pid] = principal
            return principal

    def get_principal(self, principal_id: UUID) -> Principal | None:
        with self._lock:
            return self._principals.get(principal_id)

    def get_principal_by_email(self, email: str) -> Principal | None:
        normalized = email.strip().lower()
        with self._lock:
            for p in self._principals.values():
                if p.email.lower() == normalized:
                    return p
            return None

    def upsert_oauth_connection(
        self,
        principal_id: UUID,
        provider: Literal["google"],
        google_email: str,
        scopes: list[str],
        encrypted_access_token: str,
        encrypted_refresh_token: str,
        token_expires_at: datetime | None,
        gmail_history_id: str | None = None,
    ) -> OAuthConnectionRecord:
        with self._lock:
            now = _utcnow()
            key = (principal_id, provider)
            existing = self._oauth_connections.get(key)
            if existing:
                rec = existing.model_copy(
                    update={
                        "google_email": google_email.strip().lower(),
                        "scopes": list(scopes),
                        "encrypted_access_token": encrypted_access_token,
                        "encrypted_refresh_token": encrypted_refresh_token,
                        "token_expires_at": token_expires_at,
                        "gmail_history_id": gmail_history_id
                        if gmail_history_id is not None
                        else existing.gmail_history_id,
                        "updated_at": now,
                    }
                )
            else:
                self._seq_oauth += 1
                rec = OAuthConnectionRecord(
                    id=self._seq_oauth,
                    principal_id=principal_id,
                    provider=provider,
                    google_email=google_email.strip().lower(),
                    scopes=list(scopes),
                    encrypted_access_token=encrypted_access_token,
                    encrypted_refresh_token=encrypted_refresh_token,
                    token_expires_at=token_expires_at,
                    gmail_history_id=gmail_history_id,
                    created_at=now,
                    updated_at=now,
                )
            self._oauth_connections[key] = rec
            return rec

    def get_oauth_connection(
        self, principal_id: UUID, provider: Literal["google"] = "google"
    ) -> OAuthConnectionRecord | None:
        with self._lock:
            return self._oauth_connections.get((principal_id, provider))

    def update_oauth_tokens(
        self,
        principal_id: UUID,
        provider: Literal["google"],
        encrypted_access_token: str,
        token_expires_at: datetime | None,
        encrypted_refresh_token: str | None = None,
    ) -> OAuthConnectionRecord | None:
        with self._lock:
            key = (principal_id, provider)
            existing = self._oauth_connections.get(key)
            if not existing:
                return None
            rec = existing.model_copy(
                update={
                    "encrypted_access_token": encrypted_access_token,
                    "token_expires_at": token_expires_at,
                    "encrypted_refresh_token": (
                        encrypted_refresh_token
                        if encrypted_refresh_token is not None
                        else existing.encrypted_refresh_token
                    ),
                    "updated_at": _utcnow(),
                }
            )
            self._oauth_connections[key] = rec
            return rec

    def update_gmail_history_id(self, principal_id: UUID, history_id: str) -> None:
        with self._lock:
            key = (principal_id, "google")
            existing = self._oauth_connections.get(key)
            if existing:
                self._oauth_connections[key] = existing.model_copy(
                    update={"gmail_history_id": history_id, "updated_at": _utcnow()}
                )

    def delete_oauth_connection(
        self, principal_id: UUID, provider: Literal["google"] = "google"
    ) -> bool:
        with self._lock:
            return self._oauth_connections.pop((principal_id, provider), None) is not None

    def list_connected_principal_ids(
        self, provider: Literal["google"] = "google"
    ) -> list[UUID]:
        with self._lock:
            return [
                pid
                for (pid, prov) in self._oauth_connections.keys()
                if prov == provider
            ]

    def get_or_create_rules(self, principal_id: UUID) -> AssistantRules:
        with self._lock:
            rules = self._rules.get(principal_id)
            if rules is None:
                rules = AssistantRules(
                    principal_id=principal_id,
                    reply_templates=dict(DEFAULT_REPLY_TEMPLATES),
                    updated_at=_utcnow(),
                )
                self._rules[principal_id] = rules
            return rules

    def update_rules(
        self, principal_id: UUID, update: AssistantRulesUpdate
    ) -> AssistantRules:
        with self._lock:
            current = self.get_or_create_rules(principal_id)
            updates: dict[str, Any] = {"updated_at": _utcnow()}
            for field in (
                "access_permissions",
                "sensitivity_keywords",
                "vip_senders",
                "reply_templates",
                "daily_brief_time",
                "timezone",
            ):
                val = getattr(update, field)
                if val is not None:
                    updates[field] = val
            new_rules = current.model_copy(update=updates)
            self._rules[principal_id] = new_rules
            return new_rules

    def get_triaged_email(
        self, principal_id: UUID, triaged_email_id: int
    ) -> TriagedEmail | None:
        with self._lock:
            item = self._triaged_emails.get(triaged_email_id)
            if not item or item.principal_id != principal_id:
                return None
            return item

    def get_triaged_email_by_gmail_id(
        self, principal_id: UUID, gmail_message_id: str
    ) -> TriagedEmail | None:
        with self._lock:
            for item in self._triaged_emails.values():
                if (
                    item.principal_id == principal_id
                    and item.gmail_message_id == gmail_message_id
                ):
                    return item
            return None

    def create_triaged_email(
        self,
        principal_id: UUID,
        gmail_message_id: str,
        gmail_thread_id: str,
        sender_email: str,
        sender_name: str | None,
        subject: str,
        redacted_summary: str | None,
        received_at: datetime,
        classification: Classification,
        sensitivity_reasons: list[str],
        triage_status: TriageStatus,
        correlation_id: UUID,
    ) -> TriagedEmail:
        with self._lock:
            existing = self.get_triaged_email_by_gmail_id(principal_id, gmail_message_id)
            if existing is not None:
                raise ValueError(
                    f"Duplicate triaged_email for principal={principal_id} gmail_message_id={gmail_message_id}"
                )
            self._seq_triaged += 1
            entry = TriagedEmail(
                id=self._seq_triaged,
                principal_id=principal_id,
                gmail_message_id=gmail_message_id,
                gmail_thread_id=gmail_thread_id,
                sender_email=sender_email,
                sender_name=sender_name,
                subject=subject,
                redacted_summary=redacted_summary,
                received_at=received_at,
                classification=classification,
                sensitivity_reasons=list(sensitivity_reasons),
                triage_status=triage_status,
                correlation_id=correlation_id,
                created_at=_utcnow(),
            )
            self._triaged_emails[entry.id] = entry
            return entry

    def update_triaged_email_status(
        self,
        principal_id: UUID,
        triaged_email_id: int,
        triage_status: TriageStatus,
    ) -> TriagedEmail | None:
        with self._lock:
            existing = self._triaged_emails.get(triaged_email_id)
            if not existing or existing.principal_id != principal_id:
                return None
            updated = existing.model_copy(update={"triage_status": triage_status})
            self._triaged_emails[triaged_email_id] = updated
            return updated

    def list_triaged_emails(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[TriagedEmail]:
        with self._lock:
            items = [
                e for e in self._triaged_emails.values() if e.principal_id == principal_id
            ]
            items.sort(key=lambda e: (e.received_at, e.id), reverse=True)
            return items[offset : offset + limit]

    def create_approval_item(
        self,
        principal_id: UUID,
        triaged_email_id: int | None,
        action_type: ActionType,
        sensitivity_level: Classification,
        status: ApprovalStatus,
        correlation_id: UUID,
        gmail_draft_id: str | None = None,
        gmail_thread_id: str | None = None,
        recipient_email: str | None = None,
        subject: str | None = None,
        draft_body: str | None = None,
        escalation_note: str | None = None,
    ) -> ApprovalItem:
        with self._lock:
            self._seq_approval += 1
            now = _utcnow()
            item = ApprovalItem(
                id=self._seq_approval,
                principal_id=principal_id,
                triaged_email_id=triaged_email_id,
                action_type=action_type,
                sensitivity_level=sensitivity_level,
                status=status,
                gmail_draft_id=gmail_draft_id,
                gmail_thread_id=gmail_thread_id,
                recipient_email=recipient_email,
                subject=subject,
                draft_body=draft_body,
                escalation_note=escalation_note,
                correlation_id=correlation_id,
                created_at=now,
                updated_at=now,
            )
            self._approval_items[item.id] = item
            return item

    def get_approval_item(
        self, principal_id: UUID, approval_id: int
    ) -> ApprovalItem | None:
        with self._lock:
            item = self._approval_items.get(approval_id)
            if not item or item.principal_id != principal_id:
                return None
            return item

    def list_approval_items(
        self,
        principal_id: UUID,
        status: ApprovalStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ApprovalItem]:
        with self._lock:
            items = [
                a
                for a in self._approval_items.values()
                if a.principal_id == principal_id
                and (status is None or a.status == status)
            ]
            items.sort(key=lambda a: (a.created_at, a.id), reverse=True)
            return items[offset : offset + limit]

    def update_approval_item(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        status: ApprovalStatus | None = None,
        subject: str | None = None,
        draft_body: str | None = None,
        escalation_note: str | None = None,
        approved_by: UUID | None = None,
        approved_at: datetime | None = None,
        executed_at: datetime | None = None,
        rejection_reason: str | None = None,
    ) -> ApprovalItem | None:
        with self._lock:
            existing = self.get_approval_item(principal_id, approval_id)
            if not existing:
                return None
            updates: dict[str, Any] = {"updated_at": _utcnow()}
            if status is not None:
                updates["status"] = status
            if subject is not None:
                updates["subject"] = subject
            if draft_body is not None:
                updates["draft_body"] = draft_body
            if escalation_note is not None:
                updates["escalation_note"] = escalation_note
            if approved_by is not None:
                updates["approved_by"] = approved_by
            if approved_at is not None:
                updates["approved_at"] = approved_at
            if executed_at is not None:
                updates["executed_at"] = executed_at
            if rejection_reason is not None:
                updates["rejection_reason"] = rejection_reason
            updated = existing.model_copy(update=updates)
            self._approval_items[approval_id] = updated
            return updated

    def create_audit_log(
        self,
        principal_id: UUID,
        correlation_id: UUID,
        action_type: str,
        sensitivity_level: AuditSensitivityLevel,
        approval_status: str,
        payload_summary: dict[str, Any] | None = None,
    ) -> AuditLogEntry:
        with self._lock:
            self._seq_audit += 1
            entry = AuditLogEntry(
                id=self._seq_audit,
                principal_id=principal_id,
                correlation_id=correlation_id,
                action_type=action_type,
                sensitivity_level=sensitivity_level,
                approval_status=approval_status,
                payload_summary=redact_mapping(payload_summary or {}),
                created_at=_utcnow(),
            )
            self._audit_logs.append(entry)
            return entry

    def list_audit_logs(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[AuditLogEntry]:
        with self._lock:
            items = [a for a in self._audit_logs if a.principal_id == principal_id]
            items.sort(key=lambda a: (a.created_at, a.id), reverse=True)
            return items[offset : offset + limit]

    def create_chat_session(
        self, principal_id: UUID, title: str = "New Chat"
    ) -> ChatSession:
        with self._lock:
            now = _utcnow()
            session = ChatSession(
                id=uuid.uuid4(),
                principal_id=principal_id,
                title=(title or "New Chat").strip()[:80] or "New Chat",
                created_at=now,
                updated_at=now,
            )
            self._chat_sessions.append(session)
            return session

    def list_chat_sessions(
        self, principal_id: UUID, limit: int = 30
    ) -> list[ChatSession]:
        with self._lock:
            items = [s for s in self._chat_sessions if s.principal_id == principal_id]
            items.sort(key=lambda s: (s.updated_at, s.created_at), reverse=True)
            return items[:limit]

    def get_chat_session(
        self, principal_id: UUID, session_id: UUID
    ) -> ChatSession | None:
        with self._lock:
            for s in self._chat_sessions:
                if s.principal_id == principal_id and s.id == session_id:
                    return s
            return None

    def touch_chat_session(
        self, principal_id: UUID, session_id: UUID, title: str | None = None
    ) -> ChatSession | None:
        with self._lock:
            for idx, s in enumerate(self._chat_sessions):
                if s.principal_id == principal_id and s.id == session_id:
                    new_title = s.title
                    if title and title.strip() and s.title == "New Chat":
                        new_title = title.strip()[:80]
                    updated = s.model_copy(
                        update={"updated_at": _utcnow(), "title": new_title}
                    )
                    self._chat_sessions[idx] = updated
                    return updated
            return None

    def create_chat_message(
        self,
        principal_id: UUID,
        role: Literal["user", "assistant"],
        content: str,
        correlation_id: UUID,
        *,
        session_id: UUID | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        email_refs: list[ChatEmailRef] | None = None,
        approval_id: int | None = None,
    ) -> ChatMessage:
        with self._lock:
            self._seq_chat += 1
            msg = ChatMessage(
                id=self._seq_chat,
                principal_id=principal_id,
                session_id=session_id,
                role=role,
                content=content,
                tool_calls=list(tool_calls or []),
                email_refs=[
                    r if isinstance(r, ChatEmailRef) else ChatEmailRef.model_validate(r)
                    for r in (email_refs or [])
                ],
                approval_id=approval_id,
                correlation_id=correlation_id,
                created_at=_utcnow(),
            )
            self._chat_messages.append(msg)
            return msg

    def list_chat_messages(
        self, principal_id: UUID, limit: int = 50, session_id: UUID | None = None
    ) -> list[ChatMessage]:
        with self._lock:
            items = [
                m
                for m in self._chat_messages
                if m.principal_id == principal_id
                and (session_id is None or m.session_id == session_id)
            ]
            items.sort(key=lambda m: (m.created_at, m.id))
            return items[-limit:] if limit > 0 else []

    def clear_chat_messages(
        self, principal_id: UUID, session_id: UUID | None = None
    ) -> int:
        with self._lock:
            before = len(self._chat_messages)
            self._chat_messages = [
                m
                for m in self._chat_messages
                if not (
                    m.principal_id == principal_id
                    and (session_id is None or m.session_id == session_id)
                )
            ]
            return before - len(self._chat_messages)

    # Staged Calendar Events (Phase 2)
    def create_staged_calendar_event(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        triaged_email_id: int | None = None,
        calendar_id: str = "primary",
        summary: str,
        description: str | None = None,
        location: str | None = None,
        start_time: datetime,
        end_time: datetime,
        timezone: str,
        attendees: list[str] | None = None,
        add_google_meet: bool = False,
        freebusy_checked_at: datetime,
    ) -> StagedCalendarEvent:
        with self._lock:
            self._seq_staged_cal += 1
            now = _utcnow()
            event = StagedCalendarEvent(
                id=self._seq_staged_cal,
                principal_id=principal_id,
                approval_id=approval_id,
                triaged_email_id=triaged_email_id,
                calendar_id=calendar_id,
                summary=summary,
                description=description,
                location=location,
                start_time=start_time,
                end_time=end_time,
                timezone=timezone,
                attendees=list(attendees or []),
                add_google_meet=add_google_meet,
                freebusy_checked_at=freebusy_checked_at,
                created_at=now,
                updated_at=now,
            )
            self._staged_calendar_events[event.id] = event
            return event

    def get_staged_calendar_event_by_approval(
        self, principal_id: UUID, approval_id: int
    ) -> StagedCalendarEvent | None:
        with self._lock:
            for item in self._staged_calendar_events.values():
                if item.principal_id == principal_id and item.approval_id == approval_id:
                    return item
            return None

    def list_staged_calendar_events(
        self, principal_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[StagedCalendarEvent]:
        with self._lock:
            items = [
                ev
                for ev in self._staged_calendar_events.values()
                if ev.principal_id == principal_id
            ]
            items.sort(key=lambda ev: (ev.start_time, -ev.id))
            return items[offset : offset + limit]

    def update_staged_calendar_event_committed(
        self,
        principal_id: UUID,
        approval_id: int,
        *,
        google_event_id: str,
        html_link: str | None = None,
        meet_link: str | None = None,
    ) -> StagedCalendarEvent | None:
        with self._lock:
            existing = self.get_staged_calendar_event_by_approval(principal_id, approval_id)
            if not existing:
                return None
            updated = existing.model_copy(
                update={
                    "google_event_id": google_event_id,
                    "html_link": html_link if html_link is not None else existing.html_link,
                    "meet_link": meet_link if meet_link is not None else existing.meet_link,
                    "updated_at": _utcnow(),
                }
            )
            self._staged_calendar_events[existing.id] = updated
            return updated

    # Meeting Prep Notes (Phase 2)
    def create_prep_note(
        self,
        principal_id: UUID,
        *,
        google_event_id: str | None = None,
        event_summary: str,
        event_start: datetime | None = None,
        prep_notes: str,
        reminder_at: datetime | None = None,
        correlation_id: UUID,
    ) -> MeetingPrepNote:
        with self._lock:
            self._seq_prep_note += 1
            now = _utcnow()
            note = MeetingPrepNote(
                id=self._seq_prep_note,
                principal_id=principal_id,
                google_event_id=google_event_id,
                event_summary=event_summary,
                event_start=event_start,
                prep_notes=prep_notes,
                reminder_at=reminder_at,
                status="active",
                correlation_id=correlation_id,
                created_at=now,
                updated_at=now,
            )
            self._prep_notes[note.id] = note
            return note

    def list_prep_notes(
        self,
        principal_id: UUID,
        status: PrepNoteStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[MeetingPrepNote]:
        with self._lock:
            items = [
                n
                for n in self._prep_notes.values()
                if n.principal_id == principal_id
                and (status is None or n.status == status)
            ]
            items.sort(key=lambda n: (n.event_start or n.created_at, -n.id))
            return items[offset : offset + limit]

    def update_prep_note_status(
        self,
        principal_id: UUID,
        note_id: int,
        status: PrepNoteStatus,
    ) -> MeetingPrepNote | None:
        with self._lock:
            existing = self._prep_notes.get(note_id)
            if not existing or existing.principal_id != principal_id:
                return None
            updated = existing.model_copy(
                update={"status": status, "updated_at": _utcnow()}
            )
            self._prep_notes[note_id] = updated
            return updated
