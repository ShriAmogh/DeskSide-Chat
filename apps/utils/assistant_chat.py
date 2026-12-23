"""Conversational Executive Assistant using Gemini tool calling and ea-guardrails."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, time, timedelta, timezone
from typing import Any, Callable
from uuid import UUID
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types

from apps.utils.audit_service import record_audit_log
from apps.utils.brief_service import generate_daily_brief
from apps.utils.calendar_client import (
    CalendarAPIError,
    CalendarClient,
    CalendarClientProtocol,
)
from apps.utils.calendar_service import (
    CalendarClashError,
    CalendarPermissionError,
    check_availability_and_slots,
    create_prep_note,
    list_upcoming_events,
    stage_calendar_event as service_stage_calendar_event,
)
from apps.utils.agents import draft_and_polish_email, evaluate_calendar_request
from apps.utils.config import Settings, get_settings
from apps.utils.db import DEFAULT_REPLY_TEMPLATES, EAStore
from apps.utils.gmail_client import (
    GmailAPIError,
    GmailClient,
    GmailClientProtocol,
    GmailParsedMessage,
)
from apps.utils.google_oauth import (
    CalendarScopeError,
    GoogleOAuthError,
    get_valid_access_token,
)
from apps.utils.guardrails import (
    GuardrailError,
    classify_deterministic_sensitivity,
    redact_sensitive_text,
)
from apps.utils.logging import get_correlation_id, get_logger
from apps.utils.schemas import (
    ApprovalItem,
    AssistantRules,
    CalendarStageRequest,
    ChatEmailRef,
    ChatMessage,
    ChatTurnResponse,
    MeetingPrepNoteCreate,
    Principal,
)

logger = get_logger(__name__)

_MAX_TOOL_TURNS = 5


def _recipient_first_name(sender_name: str | None, sender_email: str) -> str:
    if sender_name and sender_name.strip():
        cleaned = sender_name.strip().strip('"').strip("'")
        if cleaned:
            return cleaned.split()[0]
    local_part = sender_email.split("@", 1)[0]
    cleaned_local = re.sub(r"[._-]+", " ", local_part).strip()
    return cleaned_local.split()[0].title() if cleaned_local else "there"


def _principal_display(principal: Principal | None, fallback_email: str) -> str:
    if principal and principal.display_name and principal.display_name.strip():
        return principal.display_name.strip()
    email = principal.email if principal else fallback_email
    local_part = email.split("@", 1)[0] if email else "Executive Office"
    cleaned = re.sub(r"[._-]+", " ", local_part).strip()
    return cleaned.title() if cleaned else "Executive Office"


def render_templated_reply(
    *,
    body_text: str,
    rules: AssistantRules,
    sender_name: str | None,
    sender_email: str,
    principal: Principal | None,
    template_name: str = "",
) -> str:
    """Format an email reply using the principal's prebuilt salutation and signature."""
    templates = {**DEFAULT_REPLY_TEMPLATES, **(rules.reply_templates or {})}
    recipient_name = _recipient_first_name(sender_name, sender_email)
    principal_name = _principal_display(principal, sender_email)

    salutation_tpl = str(templates.get("salutation") or DEFAULT_REPLY_TEMPLATES["salutation"]).strip()
    signature_tpl = str(templates.get("signature") or DEFAULT_REPLY_TEMPLATES["signature"]).strip()

    body = body_text.strip()
    if not body and template_name and template_name in templates:
        body = str(templates[template_name]).strip()
    if not body:
        body = str(templates.get("schedule_reply") or "").strip()

    try:
        salutation = salutation_tpl.format(recipient_name=recipient_name, principal_name=principal_name)
    except Exception:
        salutation = f"Hi {recipient_name},"

    try:
        signature = signature_tpl.format(recipient_name=recipient_name, principal_name=principal_name)
    except Exception:
        signature = f"Best regards,\n{principal_name}"

    try:
        formatted_body = body.format(recipient_name=recipient_name, principal_name=principal_name)
    except Exception:
        formatted_body = body

    sections = [part for part in (salutation, formatted_body, signature) if part]
    return "\n\n".join(sections)


def _tool_declarations() -> list[types.Tool]:
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="list_emails",
                    description=(
                        "List emails from the principal's Gmail inbox. Use today_only=true when the "
                        "user asks for today's emails. Returns indexed email subjects and metadata."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "integer",
                                "description": "Max number of emails to return (1-20, default 5).",
                            },
                            "today_only": {
                                "type": "boolean",
                                "description": "If true, filter to emails received today in the principal's timezone.",
                            },
                            "query": {
                                "type": "string",
                                "description": "Optional Gmail search filter (e.g. sender name or keyword).",
                            },
                            "subjects_only": {
                                "type": "boolean",
                                "description": "True when the user wants just a list of subjects.",
                            },
                        },
                    },
                ),
                types.FunctionDeclaration(
                    name="read_email_summary",
                    description=(
                        "Read a redacted summary of a specific email by its #index from the list, "
                        "subject keywords, sender, or Gmail message ID."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "email_selector": {
                                "type": "string",
                                "description": "Index like '1' or '#2', Gmail message ID, or subject/sender phrase.",
                            }
                        },
                        "required": ["email_selector"],
                    },
                ),
                types.FunctionDeclaration(
                    name="stage_new_email_draft",
                    description=(
                        "Compose and stage a brand-new outgoing Gmail draft to a specified recipient email "
                        "address using the principal's prebuilt salutation and signature template. "
                        "Use this whenever the user asks to create, write, or compose a NEW email to someone. "
                        "NEVER sends autonomously; stages in Approval Inbox or escalates if SENSITIVE."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "to_email": {
                                "type": "string",
                                "description": "Target recipient email address (e.g. 'alice@example.com').",
                            },
                            "subject": {
                                "type": "string",
                                "description": "Clear, concise email subject line.",
                            },
                            "message_body": {
                                "type": "string",
                                "description": "Core email body (without salutation or signature; those are added automatically from the principal's template).",
                            },
                            "recipient_name": {
                                "type": "string",
                                "description": "Optional recipient first/display name if provided by the user.",
                            },
                            "template_name": {
                                "type": "string",
                                "description": "Optional named template key from reply_templates if applicable.",
                            },
                        },
                        "required": ["to_email", "subject", "message_body"],
                    },
                ),
                types.FunctionDeclaration(
                    name="stage_reply_draft",
                    description=(
                        "Prepare and stage a Gmail draft REPLY to an existing email thread from the inbox "
                        "using the principal's prebuilt salutation and signature template. Only use when replying "
                        "to an existing email (#index, subject, or inbox sender)—never use for composing a new email. "
                        "NEVER sends the email; stages in Approval Inbox or escalates if SENSITIVE."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "email_selector": {
                                "type": "string",
                                "description": "Index ('1', '#2'), Gmail message ID, or subject/sender phrase identifying which email to reply to.",
                            },
                            "reply_message": {
                                "type": "string",
                                "description": "Core reply message body (without salutation or signature; those are added automatically from the principal's template).",
                            },
                            "template_name": {
                                "type": "string",
                                "description": "Optional named template key from reply_templates if applicable.",
                            },
                        },
                        "required": ["email_selector", "reply_message"],
                    },
                ),
                types.FunctionDeclaration(
                    name="get_daily_brief_summary",
                    description="Fetch the principal's executive Daily Brief counts, escalations, todays_events, and pending drafts.",
                    parameters_json_schema={"type": "object", "properties": {}},
                ),
                types.FunctionDeclaration(
                    name="get_reply_templates",
                    description="Inspect the principal's configured salutation, signature, and prebuilt reply templates.",
                    parameters_json_schema={"type": "object", "properties": {}},
                ),
                types.FunctionDeclaration(
                    name="list_calendar_events",
                    description=(
                        "Read upcoming events from the principal's Google Calendar. Always call this or "
                        "check_calendar_availability before proposing or staging a meeting slot."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "start_date": {
                                "type": "string",
                                "description": "Optional start ISO date or datetime (e.g. '2026-12-15' or '2026-12-15T09:00:00Z'). Defaults to now.",
                            },
                            "end_date": {
                                "type": "string",
                                "description": "Optional end ISO date or datetime. Defaults to start + days_ahead.",
                            },
                            "days_ahead": {
                                "type": "integer",
                                "description": "Number of days ahead to fetch if end_date is omitted (1-30, default 7).",
                            },
                            "max_results": {
                                "type": "integer",
                                "description": "Maximum number of events to return (default 15).",
                            },
                        },
                    },
                ),
                types.FunctionDeclaration(
                    name="check_calendar_availability",
                    description=(
                        "Check Google Calendar schedule and free/busy status for a requested time window. "
                        "Reads events.list and freebusy.query and returns conflicting events and suggested free slots."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "start_time": {
                                "type": "string",
                                "description": "Start ISO 8601 datetime (e.g. '2026-12-15T15:00:00+05:30').",
                            },
                            "end_time": {
                                "type": "string",
                                "description": "End ISO 8601 datetime (e.g. '2026-12-15T15:30:00+05:30').",
                            },
                            "timezone": {
                                "type": "string",
                                "description": "Optional IANA timezone (defaults to principal's configured timezone).",
                            },
                            "calendar_id": {
                                "type": "string",
                                "description": "Calendar ID (default 'primary').",
                            },
                        },
                        "required": ["start_time", "end_time"],
                    },
                ),
                types.FunctionDeclaration(
                    name="stage_calendar_event",
                    description=(
                        "Stage a clash-free Google Calendar event in the Approval Inbox (pending_approval). "
                        "Automatically reads schedule + free/busy first and blocks if any clash exists. "
                        "NEVER inserts into Google Calendar autonomously; requires explicit principal approval."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "summary": {
                                "type": "string",
                                "description": "Meeting title / summary.",
                            },
                            "start_time": {
                                "type": "string",
                                "description": "Start ISO 8601 datetime.",
                            },
                            "end_time": {
                                "type": "string",
                                "description": "End ISO 8601 datetime.",
                            },
                            "timezone": {
                                "type": "string",
                                "description": "Optional IANA timezone (defaults to principal's timezone).",
                            },
                            "description": {
                                "type": "string",
                                "description": "Optional agenda/description (never include confidential email text for external attendees).",
                            },
                            "location": {
                                "type": "string",
                                "description": "Optional meeting location.",
                            },
                            "attendees": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Optional list of attendee email addresses.",
                            },
                            "add_google_meet": {
                                "type": "boolean",
                                "description": "Set true to attach a Google Meet video link upon approval.",
                            },
                        },
                        "required": ["summary", "start_time", "end_time"],
                    },
                ),
                types.FunctionDeclaration(
                    name="save_meeting_prep_note",
                    description="Save a meeting prep note or reminder for the principal.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "event_summary": {
                                "type": "string",
                                "description": "Meeting title the prep note relates to.",
                            },
                            "prep_notes": {
                                "type": "string",
                                "description": "Concise preparation notes, talking points, or reminder details.",
                            },
                            "event_start": {
                                "type": "string",
                                "description": "Optional meeting start ISO 8601 datetime.",
                            },
                            "reminder_at": {
                                "type": "string",
                                "description": "Optional reminder ISO 8601 datetime.",
                            },
                            "google_event_id": {
                                "type": "string",
                                "description": "Optional Google Calendar event ID.",
                            },
                        },
                        "required": ["event_summary", "prep_notes"],
                    },
                ),
            ]
        )
    ]


def _parse_iso_dt(raw: str, tz_name: str, *, end_of_day_if_date: bool = False) -> datetime:
    cleaned = raw.strip()
    if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
        tz = ZoneInfo(tz_name or "UTC")
        d = datetime.strptime(cleaned, "%Y-%m-%d").date()
        t = time(23, 59, 59) if end_of_day_if_date else time.min
        return datetime.combine(d, t, tzinfo=tz).astimezone(timezone.utc)
    dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        tz = ZoneInfo(tz_name or "UTC")
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def _resolve_gmail_client(
    store: EAStore,
    principal_id: UUID,
    gmail_client: GmailClientProtocol | None,
    settings: Settings,
) -> GmailClientProtocol:
    if gmail_client is not None:
        return gmail_client
    access_token = get_valid_access_token(
        store=store, principal_id=principal_id, settings=settings
    )
    return GmailClient(access_token=access_token)


def _collect_recent_email_refs(history: list[ChatMessage]) -> list[ChatEmailRef]:
    latest: list[ChatEmailRef] = []
    for msg in history:
        if msg.email_refs:
            latest = list(msg.email_refs)
    return latest


_STOP_TOKENS = frozenset(
    {"mail", "email", "gmail", "yahoo", "outlook", "com", "org", "net", "edu", "for", "the", "and"}
)
_EMAIL_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _resolve_email_ref(
    selector: str,
    recent_refs: list[ChatEmailRef],
    client: GmailClientProtocol,
) -> ChatEmailRef | None:
    raw = selector.strip().strip('"').strip("'")
    if not raw:
        return recent_refs[0] if recent_refs else None

    # 1. Numeric index like "1" or "#2"
    num_match = re.fullmatch(r"#?(\d+)", raw)
    if num_match:
        idx = int(num_match.group(1))
        for ref in recent_refs:
            if ref.index == idx:
                return ref
        if 1 <= idx <= len(recent_refs):
            return recent_refs[idx - 1]

    # 2. Exact Gmail message_id match
    for ref in recent_refs:
        if ref.gmail_message_id == raw:
            return ref

    needle = raw.lower()

    # 3. If selector is an email address, require an exact sender_email match (never match on 'gmail'/'com').
    if _EMAIL_ADDRESS_RE.match(needle):
        for ref in recent_refs:
            if ref.sender_email.strip().lower() == needle:
                return ref
        msg_list = client.list_messages(max_results=10, query=f"in:inbox from:{needle}")
        for idx, ref_id in enumerate(msg_list.messages, start=1):
            try:
                parsed = client.get_message_parsed(ref_id.id)
            except GmailAPIError as exc:
                if exc.status_code == 404:
                    continue
                raise
            if parsed.sender_email.strip().lower() == needle:
                return ChatEmailRef(
                    index=idx,
                    gmail_message_id=parsed.message_id,
                    gmail_thread_id=parsed.thread_id,
                    subject=parsed.subject,
                    sender_email=parsed.sender_email,
                    sender_name=parsed.sender_name,
                    received_at=parsed.received_at,
                )
        return None

    # 4. Fuzzy subject/sender phrase match in recent refs
    for ref in recent_refs:
        haystack = f"{ref.subject} {ref.sender_email} {ref.sender_name or ''}".lower()
        if needle in haystack:
            return ref

    tokens = [
        t for t in re.findall(r"[a-z0-9]+", needle) if len(t) > 2 and t not in _STOP_TOKENS
    ]
    if tokens and recent_refs:
        best_ref: ChatEmailRef | None = None
        best_score = 0
        for ref in recent_refs:
            haystack = f"{ref.subject} {ref.sender_email} {ref.sender_name or ''}".lower()
            score = sum(1 for tok in tokens if tok in haystack)
            if score > best_score:
                best_score = score
                best_ref = ref
        if best_ref is not None and best_score > 0:
            return best_ref

    # 5. Fallback: query Gmail inbox using the selector phrase (no unfiltered inbox scan)
    msg_list = client.list_messages(max_results=10, query=f"in:inbox {raw}")
    for idx, ref_id in enumerate(msg_list.messages, start=1):
        try:
            parsed = client.get_message_parsed(ref_id.id)
        except GmailAPIError as exc:
            if exc.status_code == 404:
                continue
            raise
        haystack = f"{parsed.subject} {parsed.sender_email} {parsed.sender_name or ''}".lower()
        if needle in haystack or (tokens and all(tok in haystack for tok in tokens)):
            return ChatEmailRef(
                index=idx,
                gmail_message_id=parsed.message_id,
                gmail_thread_id=parsed.thread_id,
                subject=parsed.subject,
                sender_email=parsed.sender_email,
                sender_name=parsed.sender_name,
                received_at=parsed.received_at,
            )
    return None


def _ensure_triaged_record(
    store: EAStore,
    principal_id: UUID,
    parsed: GmailParsedMessage,
    *,
    classification: str,
    reasons: list[str],
    triage_status: str,
    summary: str,
    correlation_id: UUID,
):
    existing = store.get_triaged_email_by_gmail_id(principal_id, parsed.message_id)
    if existing is not None:
        return store.update_triaged_email_status(
            principal_id, existing.id, triage_status  # type: ignore[arg-type]
        ) or existing
    return store.create_triaged_email(
        principal_id=principal_id,
        gmail_message_id=parsed.message_id,
        gmail_thread_id=parsed.thread_id,
        sender_email=parsed.sender_email,
        sender_name=parsed.sender_name,
        subject=parsed.subject,
        redacted_summary=summary,
        received_at=parsed.received_at,
        classification=classification,  # type: ignore[arg-type]
        sensitivity_reasons=reasons,
        triage_status=triage_status,  # type: ignore[arg-type]
        correlation_id=correlation_id,
    )


class _ChatToolbox:
    """Executes Safe Read and Safe Prepare tools for a single chat turn."""

    def __init__(
        self,
        *,
        store: EAStore,
        principal_id: UUID,
        principal: Principal | None,
        rules: AssistantRules,
        gmail_client: GmailClientProtocol | None,
        calendar_client: CalendarClientProtocol | None = None,
        settings: Settings | None = None,
        recent_refs: list[ChatEmailRef],
        correlation_id: UUID,
        user_message: str = "",
        recent_user_messages: list[str] | None = None,
        gemini_client: Any | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.principal_id = principal_id
        self.principal = principal
        self.rules = rules
        self._gmail_client = gmail_client
        self._calendar_client = calendar_client
        self._settings = settings or get_settings()
        self.recent_refs = list(recent_refs)
        self.correlation_id = correlation_id
        self.user_message = user_message
        self.recent_user_messages = list(recent_user_messages or [])
        self._gemini_client = gemini_client
        self._on_event = on_event
        self.last_listed_refs: list[ChatEmailRef] = []
        self.staged_approval: ApprovalItem | None = None
        self.last_clarification_question: str | None = None
        self.executed_tools: list[dict[str, Any]] = []

    @property
    def gmail_client(self) -> GmailClientProtocol:
        if self._gmail_client is None:
            self._gmail_client = _resolve_gmail_client(
                self.store, self.principal_id, None, self._settings
            )
        return self._gmail_client

    def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        self.executed_tools.append({"name": name, "args": args})
        if name == "list_emails":
            return self.list_emails(
                limit=int(args.get("limit") or 5),
                today_only=bool(args.get("today_only", True)),
                query=str(args.get("query") or ""),
                subjects_only=bool(args.get("subjects_only", True)),
            )
        if name == "read_email_summary":
            return self.read_email_summary(str(args.get("email_selector") or ""))
        if name == "stage_new_email_draft":
            return self.stage_new_email_draft(
                to_email=str(args.get("to_email") or ""),
                subject=str(args.get("subject") or ""),
                message_body=str(args.get("message_body") or ""),
                recipient_name=str(args.get("recipient_name") or ""),
                template_name=str(args.get("template_name") or ""),
            )
        if name == "stage_reply_draft":
            return self.stage_reply_draft(
                email_selector=str(args.get("email_selector") or ""),
                reply_message=str(args.get("reply_message") or ""),
                template_name=str(args.get("template_name") or ""),
            )
        if name == "get_daily_brief_summary":
            return self.get_daily_brief_summary()
        if name == "get_reply_templates":
            return self.get_reply_templates()
        if name == "list_calendar_events":
            return self.list_calendar_events(
                start_date=str(args.get("start_date") or "") or None,
                end_date=str(args.get("end_date") or "") or None,
                days_ahead=int(args.get("days_ahead") or 7),
                max_results=int(args.get("max_results") or 15),
            )
        if name == "check_calendar_availability":
            return self.check_calendar_availability(
                start_time=str(args.get("start_time") or ""),
                end_time=str(args.get("end_time") or ""),
                timezone_name=str(args.get("timezone") or "") or None,
                calendar_id=str(args.get("calendar_id") or "primary"),
            )
        if name == "stage_calendar_event":
            attendees_raw = args.get("attendees") or []
            attendees = (
                [str(a) for a in attendees_raw]
                if isinstance(attendees_raw, list)
                else [str(attendees_raw)]
            )
            return self.stage_calendar_event(
                summary=str(args.get("summary") or ""),
                start_time=str(args.get("start_time") or ""),
                end_time=str(args.get("end_time") or ""),
                timezone_name=str(args.get("timezone") or "") or None,
                description=str(args.get("description") or "") or None,
                location=str(args.get("location") or "") or None,
                attendees=attendees,
                add_google_meet=bool(args.get("add_google_meet", False)),
            )
        if name == "save_meeting_prep_note":
            return self.save_meeting_prep_note(
                event_summary=str(args.get("event_summary") or ""),
                prep_notes=str(args.get("prep_notes") or ""),
                event_start=str(args.get("event_start") or "") or None,
                reminder_at=str(args.get("reminder_at") or "") or None,
                google_event_id=str(args.get("google_event_id") or "") or None,
            )
        return {"error": f"Unknown tool: {name}"}

    def list_emails(
        self,
        *,
        limit: int = 5,
        today_only: bool = True,
        query: str = "",
        subjects_only: bool = True,
    ) -> dict[str, Any]:
        bounded_limit = max(1, min(limit, 20))
        tz = ZoneInfo(self.rules.timezone or "UTC")
        today_local = datetime.now(tz).date()

        parts = ["in:inbox", "category:primary"]
        if today_only:
            parts.append(f"after:{today_local.strftime('%Y/%m/%d')}")
        if query.strip():
            parts.append(query.strip())

        msg_list = self.gmail_client.list_messages(
            max_results=bounded_limit * 2 if today_only else bounded_limit,
            query=" ".join(parts),
        )

        refs: list[ChatEmailRef] = []
        for ref in msg_list.messages:
            try:
                parsed = self.gmail_client.get_message_parsed(ref.id)
            except GmailAPIError as exc:
                if exc.status_code == 404:
                    continue
                raise
            if "DRAFT" in {lbl.upper() for lbl in parsed.label_ids}:
                continue
            if today_only and parsed.received_at.astimezone(tz).date() != today_local:
                continue
            refs.append(
                ChatEmailRef(
                    index=len(refs) + 1,
                    gmail_message_id=parsed.message_id,
                    gmail_thread_id=parsed.thread_id,
                    subject=parsed.subject,
                    sender_email=parsed.sender_email,
                    sender_name=parsed.sender_name,
                    received_at=parsed.received_at,
                )
            )
            if len(refs) >= bounded_limit:
                break

        self.last_listed_refs = refs
        if refs:
            self.recent_refs = refs

        record_audit_log(
            self.store,
            principal_id=self.principal_id,
            correlation_id=self.correlation_id,
            action_type="chat_list_emails",
            sensitivity_level="SYSTEM",
            approval_status="completed",
            payload_summary={"count": len(refs), "today_only": today_only},
        )
        return {
            "count": len(refs),
            "today_only": today_only,
            "subjects_only": subjects_only,
            "emails": [
                {
                    "index": r.index,
                    "gmail_message_id": r.gmail_message_id,
                    "subject": r.subject,
                    **(
                        {}
                        if subjects_only
                        else {
                            "sender_email": r.sender_email,
                            "sender_name": r.sender_name,
                            "received_at": r.received_at.isoformat() if r.received_at else None,
                        }
                    ),
                }
                for r in refs
            ],
        }

    def read_email_summary(self, email_selector: str) -> dict[str, Any]:
        target = _resolve_email_ref(email_selector, self.recent_refs, self.gmail_client)
        if target is None:
            return {"error": f"Could not find an email matching '{email_selector}'."}

        parsed = self.gmail_client.get_message_parsed(target.gmail_message_id)
        reasons = classify_deterministic_sensitivity(
            subject=parsed.subject,
            body_or_snippet=parsed.body_text or parsed.snippet,
            sender_email=parsed.sender_email,
            custom_keywords=self.rules.sensitivity_keywords,
        )
        if reasons:
            return {
                "subject": parsed.subject,
                "sender_email": parsed.sender_email,
                "classification": "SENSITIVE",
                "sensitivity_reasons": reasons,
                "summary": "Flagged SENSITIVE by guardrails; content withheld from automated summarization.",
            }
        return {
            "subject": parsed.subject,
            "sender_email": parsed.sender_email,
            "sender_name": parsed.sender_name,
            "classification": "ROUTINE",
            "summary": redact_sensitive_text(parsed.snippet or parsed.body_text, max_length=240),
        }

    def stage_new_email_draft(
        self,
        *,
        to_email: str,
        subject: str,
        message_body: str,
        recipient_name: str = "",
        template_name: str = "",
    ) -> dict[str, Any]:
        cleaned_to = to_email.strip().strip('"').strip("'").lower()
        if not _EMAIL_ADDRESS_RE.match(cleaned_to):
            return {
                "status": "error",
                "error": f"Invalid recipient email address: '{to_email}'",
            }

        cleaned_subject = subject.strip() or "Message from Executive Office"
        reasons = classify_deterministic_sensitivity(
            subject=cleaned_subject,
            body_or_snippet=message_body,
            sender_email=cleaned_to,
            custom_keywords=self.rules.sensitivity_keywords,
        )
        if reasons:
            approval = self.store.create_approval_item(
                principal_id=self.principal_id,
                triaged_email_id=None,
                action_type="gmail_escalated_review",
                sensitivity_level="SENSITIVE",
                status="escalated",
                recipient_email=cleaned_to,
                subject=cleaned_subject,
                escalation_note=f"Blocked auto-drafting new email via chat: {', '.join(reasons)}",
                correlation_id=self.correlation_id,
            )
            self.staged_approval = approval
            record_audit_log(
                self.store,
                principal_id=self.principal_id,
                correlation_id=self.correlation_id,
                action_type="chat_compose_escalated",
                sensitivity_level="SENSITIVE",
                approval_status="escalated",
                payload_summary={
                    "approval_id": approval.id,
                    "recipient_email": cleaned_to,
                    "reasons": reasons,
                },
            )
            return {
                "status": "escalated",
                "approval_id": approval.id,
                "reasons": reasons,
                "message": "Guardrail triggered: sensitive/payment/travel/commitment content cannot be auto-drafted. Escalated to Human Checkpoint.",
            }

        if self._on_event is not None:
            try:
                self._on_event({"type": "status", "step": "polishing_email", "label": "Drafting & polishing email with template..."})
            except Exception:
                pass
        draft_agent_res = draft_and_polish_email(
            raw_body=message_body,
            subject=cleaned_subject,
            recipient_email=cleaned_to,
            rules=self.rules,
            template_name=template_name,
            gemini_client=self._gemini_client,
            gemini_model=self._settings.gemini_model,
        )
        rendered_body = render_templated_reply(
            body_text=draft_agent_res.polished_body,
            rules=self.rules,
            sender_name=recipient_name.strip() or None,
            sender_email=cleaned_to,
            principal=self.principal,
            template_name=draft_agent_res.template_key,
        )

        # Safe Prepare Tool ONLY: create_draft (NEVER send_draft autonomously)
        draft = self.gmail_client.create_draft(
            to_email=cleaned_to,
            subject=cleaned_subject,
            body=rendered_body,
        )
        approval = self.store.create_approval_item(
            principal_id=self.principal_id,
            triaged_email_id=None,
            action_type="gmail_send_draft",
            sensitivity_level="ROUTINE",
            status="pending_approval",
            gmail_draft_id=draft.draft_id,
            recipient_email=cleaned_to,
            subject=cleaned_subject,
            draft_body=rendered_body,
            correlation_id=self.correlation_id,
        )
        self.staged_approval = approval
        record_audit_log(
            self.store,
            principal_id=self.principal_id,
            correlation_id=self.correlation_id,
            action_type="gmail_draft_staged",
            sensitivity_level="ROUTINE",
            approval_status="pending_approval",
            payload_summary={
                "source": "assistant_chat_compose",
                "approval_id": approval.id,
                "gmail_draft_id": draft.draft_id,
                "recipient_email": cleaned_to,
            },
        )
        return {
            "status": "pending_approval",
            "approval_id": approval.id,
            "gmail_draft_id": draft.draft_id,
            "to": cleaned_to,
            "subject": cleaned_subject,
            "final_email_preview": rendered_body,
            "note": "New Gmail draft staged and queued for explicit principal approval before sending.",
        }

    def stage_reply_draft(
        self,
        *,
        email_selector: str,
        reply_message: str,
        template_name: str = "",
    ) -> dict[str, Any]:
        target = _resolve_email_ref(email_selector, self.recent_refs, self.gmail_client)
        if target is None:
            return {
                "status": "not_found",
                "error": f"Could not locate an email matching '{email_selector}'. Please list emails first or specify the subject/sender.",
            }

        parsed = self.gmail_client.get_message_parsed(target.gmail_message_id)
        if not parsed.sender_email:
            return {"status": "error", "error": "Target email has no sender address."}

        # Enforce ea-guardrails on both the incoming email AND the requested reply intent.
        email_reasons = classify_deterministic_sensitivity(
            subject=parsed.subject,
            body_or_snippet=parsed.body_text or parsed.snippet,
            sender_email=parsed.sender_email,
            custom_keywords=self.rules.sensitivity_keywords,
        )
        reply_reasons = classify_deterministic_sensitivity(
            subject=parsed.subject,
            body_or_snippet=reply_message,
            sender_email=parsed.sender_email,
            custom_keywords=self.rules.sensitivity_keywords,
        )
        all_reasons = sorted(set(email_reasons + reply_reasons))

        if all_reasons:
            triaged = _ensure_triaged_record(
                self.store,
                self.principal_id,
                parsed,
                classification="SENSITIVE",
                reasons=all_reasons,
                triage_status="escalated",
                summary=redact_sensitive_text(parsed.snippet or parsed.subject, max_length=200),
                correlation_id=self.correlation_id,
            )
            approval = self.store.create_approval_item(
                principal_id=self.principal_id,
                triaged_email_id=triaged.id,
                action_type="gmail_escalated_review",
                sensitivity_level="SENSITIVE",
                status="escalated",
                gmail_thread_id=parsed.thread_id,
                recipient_email=parsed.sender_email,
                subject=parsed.subject,
                escalation_note=f"Blocked auto-drafting via chat: {', '.join(all_reasons)}",
                correlation_id=self.correlation_id,
            )
            self.staged_approval = approval
            record_audit_log(
                self.store,
                principal_id=self.principal_id,
                correlation_id=self.correlation_id,
                action_type="chat_reply_escalated",
                sensitivity_level="SENSITIVE",
                approval_status="escalated",
                payload_summary={
                    "approval_id": approval.id,
                    "gmail_message_id": parsed.message_id,
                    "reasons": all_reasons,
                },
            )
            return {
                "status": "escalated",
                "approval_id": approval.id,
                "reasons": all_reasons,
                "message": "Guardrail triggered: sensitive/payment/travel/commitment content cannot be auto-drafted. Escalated to Human Checkpoint.",
            }

        reply_subject = (
            parsed.subject
            if parsed.subject.lower().startswith("re:")
            else f"Re: {parsed.subject}"
        )
        rendered_body = render_templated_reply(
            body_text=reply_message,
            rules=self.rules,
            sender_name=parsed.sender_name,
            sender_email=parsed.sender_email,
            principal=self.principal,
            template_name=template_name,
        )

        # Safe Prepare Tool ONLY: create_draft (NEVER send_draft autonomously)
        draft = self.gmail_client.create_draft(
            to_email=parsed.sender_email,
            subject=reply_subject,
            body=rendered_body,
            thread_id=parsed.thread_id,
            in_reply_to=parsed.message_id_header,
            references=parsed.references_header,
        )

        triaged = _ensure_triaged_record(
            self.store,
            self.principal_id,
            parsed,
            classification="ROUTINE",
            reasons=[],
            triage_status="draft_staged",
            summary=redact_sensitive_text(parsed.snippet or parsed.subject, max_length=200),
            correlation_id=self.correlation_id,
        )
        approval = self.store.create_approval_item(
            principal_id=self.principal_id,
            triaged_email_id=triaged.id,
            action_type="gmail_send_draft",
            sensitivity_level="ROUTINE",
            status="pending_approval",
            gmail_draft_id=draft.draft_id,
            gmail_thread_id=parsed.thread_id,
            recipient_email=parsed.sender_email,
            subject=reply_subject,
            draft_body=rendered_body,
            correlation_id=self.correlation_id,
        )
        self.staged_approval = approval
        record_audit_log(
            self.store,
            principal_id=self.principal_id,
            correlation_id=self.correlation_id,
            action_type="gmail_draft_staged",
            sensitivity_level="ROUTINE",
            approval_status="pending_approval",
            payload_summary={
                "source": "assistant_chat",
                "approval_id": approval.id,
                "gmail_message_id": parsed.message_id,
                "gmail_draft_id": draft.draft_id,
            },
        )
        return {
            "status": "pending_approval",
            "approval_id": approval.id,
            "gmail_draft_id": draft.draft_id,
            "to": parsed.sender_email,
            "subject": reply_subject,
            "final_email_preview": rendered_body,
            "note": "Draft staged in Gmail and queued for explicit principal approval before sending.",
        }

    def get_daily_brief_summary(self) -> dict[str, Any]:
        brief = generate_daily_brief(
            self.store,
            self.principal_id,
            correlation_id=self.correlation_id,
            calendar_client=self._calendar_client,
            settings=self._settings,
        )
        return brief.model_dump(mode="json")

    def get_reply_templates(self) -> dict[str, Any]:
        return {**DEFAULT_REPLY_TEMPLATES, **(self.rules.reply_templates or {})}

    def list_calendar_events(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        days_ahead: int = 7,
        max_results: int = 15,
    ) -> dict[str, Any]:
        tz_name = self.rules.timezone or "UTC"
        try:
            t_min = _parse_iso_dt(start_date, tz_name) if start_date else None
            t_max = (
                _parse_iso_dt(end_date, tz_name, end_of_day_if_date=True)
                if end_date
                else None
            )
            events = list_upcoming_events(
                self.store,
                self.principal_id,
                time_min=t_min,
                time_max=t_max,
                days_ahead=days_ahead,
                max_results=max_results,
                calendar_client=self._calendar_client,
                settings=self._settings,
                correlation_id=self.correlation_id,
            )
        except (CalendarScopeError, CalendarPermissionError, GoogleOAuthError, CalendarAPIError, ValueError) as exc:
            return {"status": "error", "error": str(exc)}

        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("UTC")

        return {
            "status": "ok",
            "timezone": tz_name,
            "count": len(events),
            "events": [
                {
                    "id": ev.id,
                    "summary": ev.summary,
                    "start_time": ev.start_time.astimezone(tz).isoformat(),
                    "end_time": ev.end_time.astimezone(tz).isoformat(),
                    "is_all_day": ev.is_all_day,
                    "location": ev.location,
                    "meet_link": ev.meet_link,
                    "attendees": ev.attendees,
                }
                for ev in events
            ],
        }

    def check_calendar_availability(
        self,
        *,
        start_time: str,
        end_time: str,
        timezone_name: str | None = None,
        calendar_id: str = "primary",
    ) -> dict[str, Any]:
        tz_name = timezone_name or self.rules.timezone or "UTC"
        try:
            utc_start = _parse_iso_dt(start_time, tz_name)
            utc_end = _parse_iso_dt(end_time, tz_name)
            avail = check_availability_and_slots(
                self.store,
                self.principal_id,
                start_time=utc_start,
                end_time=utc_end,
                calendar_id=calendar_id,
                timezone_name=tz_name,
                calendar_client=self._calendar_client,
                settings=self._settings,
                correlation_id=self.correlation_id,
            )
        except (CalendarScopeError, CalendarPermissionError, GoogleOAuthError, CalendarAPIError, ValueError) as exc:
            return {"status": "error", "error": str(exc)}

        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("UTC")

        return {
            "status": "ok",
            "timezone": tz_name,
            "is_free": avail.is_free,
            "conflicting_events": [
                {
                    "id": ev.id,
                    "summary": ev.summary,
                    "start_time": ev.start_time.astimezone(tz).isoformat(),
                    "end_time": ev.end_time.astimezone(tz).isoformat(),
                }
                for ev in avail.conflicting_events
            ],
            "busy_intervals": [
                {
                    "start": b.start.astimezone(tz).isoformat(),
                    "end": b.end.astimezone(tz).isoformat(),
                }
                for b in avail.busy_intervals
            ],
            "suggested_slots": [
                {
                    "start_time": s.start_time.astimezone(tz).isoformat(),
                    "end_time": s.end_time.astimezone(tz).isoformat(),
                }
                for s in avail.suggested_slots
            ],
        }

    def stage_calendar_event(
        self,
        *,
        summary: str,
        start_time: str,
        end_time: str,
        timezone_name: str | None = None,
        description: str | None = None,
        location: str | None = None,
        attendees: list[str] | None = None,
        add_google_meet: bool = False,
    ) -> dict[str, Any]:
        tz_name = timezone_name or self.rules.timezone or "UTC"
        try:
            utc_start = _parse_iso_dt(start_time, tz_name)
            utc_end = _parse_iso_dt(end_time, tz_name)
            if self._on_event is not None:
                try:
                    self._on_event({"type": "status", "step": "clarifying_calendar", "label": "Checking event details (title, duration, purpose)..."})
                except Exception:
                    pass
            clarification = evaluate_calendar_request(
                user_message=self.user_message,
                recent_user_messages=self.recent_user_messages,
                summary=summary,
                start_dt=utc_start,
                end_dt=utc_end,
                description=description,
            )
            if clarification.needs_clarification:
                self.last_clarification_question = clarification.clarification_question
                return {
                    "status": "needs_clarification",
                    "missing_fields": clarification.missing_fields,
                    "question": clarification.clarification_question,
                }
            final_summary = clarification.resolved_summary
            final_end = utc_start + timedelta(minutes=clarification.resolved_duration_minutes)
            final_description = clarification.resolved_purpose
            outcome = service_stage_calendar_event(
                self.store,
                self.principal_id,
                CalendarStageRequest(
                    summary=final_summary,
                    start_time=utc_start,
                    end_time=final_end,
                    timezone=tz_name,
                    description=final_description,
                    location=location,
                    attendees=attendees or [],
                    add_google_meet=add_google_meet,
                ),
                calendar_client=self._calendar_client,
                settings=self._settings,
                correlation_id=self.correlation_id,
            )
        except CalendarClashError as exc:
            return {
                "status": "clash",
                "error": str(exc),
                "conflicting_events": [
                    {
                        "summary": e.summary,
                        "start_time": e.start_time.isoformat(),
                        "end_time": e.end_time.isoformat(),
                    }
                    for e in exc.conflicting_events
                ],
                "suggested_slots": [
                    {
                        "start_time": s.start_time.isoformat(),
                        "end_time": s.end_time.isoformat(),
                    }
                    for s in exc.suggested_slots
                ],
            }
        except (CalendarScopeError, CalendarPermissionError, GoogleOAuthError, CalendarAPIError, GuardrailError, ValueError) as exc:
            return {"status": "error", "error": str(exc)}

        self.staged_approval = outcome.approval_item
        try:
            tz = ZoneInfo(outcome.staged_event.timezone)
        except Exception:
            tz = ZoneInfo("UTC")

        return {
            "status": "pending_approval",
            "approval_id": outcome.approval_item.id,
            "staged_event_id": outcome.staged_event.id,
            "summary": outcome.staged_event.summary,
            "start_time": outcome.staged_event.start_time.astimezone(tz).isoformat(),
            "end_time": outcome.staged_event.end_time.astimezone(tz).isoformat(),
            "timezone": outcome.staged_event.timezone,
            "attendees": outcome.staged_event.attendees,
            "location": outcome.staged_event.location,
            "add_google_meet": outcome.staged_event.add_google_meet,
            "note": "Calendar event is staged and queued for explicit principal approval before creating on Google Calendar.",
        }

    def save_meeting_prep_note(
        self,
        *,
        event_summary: str,
        prep_notes: str,
        event_start: str | None = None,
        reminder_at: str | None = None,
        google_event_id: str | None = None,
    ) -> dict[str, Any]:
        tz_name = self.rules.timezone or "UTC"
        try:
            parsed_start = _parse_iso_dt(event_start, tz_name) if event_start else None
            parsed_reminder = _parse_iso_dt(reminder_at, tz_name) if reminder_at else None
            note = create_prep_note(
                self.store,
                self.principal_id,
                MeetingPrepNoteCreate(
                    google_event_id=google_event_id,
                    event_summary=event_summary,
                    event_start=parsed_start,
                    prep_notes=prep_notes,
                    reminder_at=parsed_reminder,
                ),
                correlation_id=self.correlation_id,
            )
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        return {
            "status": "saved",
            "prep_note_id": note.id,
            "event_summary": note.event_summary,
            "prep_notes": note.prep_notes,
            "event_start": note.event_start.isoformat() if note.event_start else None,
            "reminder_at": note.reminder_at.isoformat() if note.reminder_at else None,
        }


def _build_system_instruction(rules: AssistantRules, principal: Principal | None) -> str:
    tz = rules.timezone or "UTC"
    now_local = datetime.now(ZoneInfo(tz))
    today_str = now_local.strftime("%Y-%m-%d (%A, %H:%M %Z)")
    principal_name = _principal_display(principal, principal.email if principal else "")
    return (
        "You are an Executive Assistant Agent for a founder/director.\n"
        f"Principal: {principal_name}. Current local date/time ({tz}): {today_str}.\n"
        "You understand the user's intent and call tools accordingly.\n"
        "Strict rules:\n"
        "1. When the user asks to list emails (e.g. 'list top 5 todays email'), call `list_emails`. "
        "Unless they ask for senders/details, list ONLY a clean numbered list of subjects (1. ..., 2. ...).\n"
        "2. When the user asks to create/compose/write a NEW email to a recipient address, call `stage_new_email_draft` "
        "(with `to_email`, `subject`, and core `message_body`). Do NOT call `stage_reply_draft` for new emails.\n"
        "3. When the user asks to reply to an EXISTING email, call `stage_reply_draft` with the target email selector "
        "and the core reply message. If the email is a routine meeting request, check calendar availability FIRST "
        "(`check_calendar_availability` or `list_calendar_events`) before drafting a reply proposing or confirming a slot. "
        "Do NOT invent salutation or signature yourself—both draft tools automatically apply the principal's prebuilt template.\n"
        "4. After `stage_new_email_draft` or `stage_reply_draft` succeeds with status `pending_approval`, present the "
        "final formatted email (To, Subject, and full Body with salutation and signature) clearly and ask the user to "
        "click **Approve & Send** to send it.\n"
        "5. If either draft tool returns `escalated`, explain clearly that sensitive/payment/travel/commitment "
        "guardrails blocked auto-drafting and routed it to Human Checkpoints.\n"
        "6. When the user asks to view their schedule or check availability, call `list_calendar_events` or `check_calendar_availability`.\n"
        "7. When booking/scheduling a meeting or calendar slot, ALWAYS first read the schedule / check availability "
        "(`list_calendar_events` and/or `check_calendar_availability`). Only if the slot is free, call `stage_calendar_event`.\n"
        "8. If `stage_calendar_event` returns `needs_clarification`, ask the returned `question` clearly and wait for the user's answer (or skip/leave-it). If `stage_calendar_event` or `check_calendar_availability` reports a clash, explain the conflicting event(s) "
        "and offer the suggested alternative free slots.\n"
        "9. After `stage_calendar_event` succeeds with status `pending_approval`, display the full event details "
        "(Summary, Date/Time + Timezone, Attendees, Location, Google Meet toggle) and ask the user to click "
        "**Approve** in the Approval Inbox or approval card to create it on Google Calendar. Never claim an event "
        "is already booked before user approval.\n"
        "10. You can NEVER send emails or commit Google Calendar events autonomously; all external actions require explicit UI approval.\n"
        "11. Always treat `[Live Approval #... Current Status: ...]` annotations and live `list_calendar_events` results as authoritative over older chat message text. Never describe an `executed` or `approved` item (or a live Google Calendar event) as 'Pending Approval'."
    )


def _format_history_contents(
    history: list[ChatMessage],
    user_text: str,
    *,
    store: EAStore | None = None,
    principal_id: UUID | None = None,
) -> list[types.Content]:
    contents: list[types.Content] = []
    approval_cache: dict[int, ApprovalItem | None] = {}
    for msg in history[-10:]:
        role = "user" if msg.role == "user" else "model"
        extra_parts: list[str] = []
        if msg.role == "assistant" and msg.email_refs:
            ref_lines = ", ".join(
                f"#{r.index}: {r.subject} (id={r.gmail_message_id})"
                for r in msg.email_refs
            )
            extra_parts.append(f"[Referenced emails: {ref_lines}]")
        if (
            msg.role == "assistant"
            and msg.approval_id is not None
            and store is not None
            and principal_id is not None
        ):
            if msg.approval_id not in approval_cache:
                approval_cache[msg.approval_id] = store.get_approval_item(
                    principal_id, msg.approval_id
                )
            item = approval_cache[msg.approval_id]
            if item is not None:
                outcome_hint = ""
                if item.status == "executed":
                    outcome_hint = (
                        " (Approved & Created in Google Calendar)"
                        if item.action_type == "calendar_create_event"
                        else " (Approved & Executed)"
                    )
                extra_parts.append(
                    f"[Live Approval #{item.id} ({item.action_type}) Current Status: {item.status}{outcome_hint}; Subject: {item.subject}]"
                )
        extra_suffix = ("\n" + "\n".join(extra_parts)) if extra_parts else ""
        contents.append(
            types.Content(
                role=role,
                parts=[types.Part.from_text(text=f"{msg.content}{extra_suffix}")],
            )
        )
    contents.append(
        types.Content(role="user", parts=[types.Part.from_text(text=user_text)])
    )
    return contents


def _extract_response_text(response: Any) -> str:
    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()
    candidates = getattr(response, "candidates", None) or []
    for cand in candidates:
        content = getattr(cand, "content", None)
        parts = getattr(content, "parts", None) or []
        chunks = [
            p.text for p in parts if getattr(p, "text", None)
        ]
        if chunks:
            return "\n".join(chunks).strip()
    return ""


_TOOL_STEP_LABELS: dict[str, str] = {
    "list_emails": "Checking your Gmail inbox...",
    "read_email_summary": "Reading email summary...",
    "stage_new_email_draft": "Applying template & staging new Gmail draft...",
    "stage_reply_draft": "Checking guardrails & staging reply draft...",
    "get_daily_brief_summary": "Compiling your Daily Brief...",
    "get_reply_templates": "Loading your reply templates...",
    "list_calendar_events": "Reading your Google Calendar schedule...",
    "check_calendar_availability": "Checking schedule & free/busy availability...",
    "stage_calendar_event": "Verifying clash-free slot & staging invite...",
    "save_meeting_prep_note": "Saving meeting prep note...",
}


def _tool_step_label(tool_name: str) -> str:
    return _TOOL_STEP_LABELS.get(tool_name, f"Running {tool_name}...")


def _tool_done_label(tool_name: str, result: dict[str, Any]) -> str:
    if tool_name == "list_emails":
        count = result.get("count")
        return f"Found {count} email(s)" if count is not None else "Checked Gmail inbox"
    if tool_name == "list_calendar_events":
        count = result.get("count")
        return f"Loaded {count} calendar event(s)" if count is not None else "Read calendar schedule"
    if tool_name == "check_calendar_availability":
        return "Slot is free" if result.get("is_free") else "Checked availability (conflicts found)"
    if tool_name in ("stage_reply_draft", "stage_new_email_draft", "stage_calendar_event"):
        status = result.get("status")
        if status == "pending_approval":
            return "Staged for your approval"
        if status == "escalated":
            return "Escalated by guardrails"
        if status == "clash_conflict":
            return "Schedule clash detected"
    return f"Completed {tool_name}"


def handle_chat_turn(
    store: EAStore,
    principal_id: UUID,
    user_message: str,
    *,
    session_id: UUID | None = None,
    gmail_client: GmailClientProtocol | None = None,
    calendar_client: CalendarClientProtocol | None = None,
    gemini_client: Any | None = None,
    settings: Settings | None = None,
    correlation_id: UUID | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> ChatTurnResponse:
    """Process one user chat query using Gemini tool calling and ea-guardrails."""
    def _emit(payload: dict[str, Any]) -> None:
        if on_event is not None:
            try:
                on_event(payload)
            except Exception:
                pass

    cfg = settings or get_settings()
    cid = correlation_id or uuid.UUID(get_correlation_id())
    cleaned_input = user_message.strip()
    if not cleaned_input:
        raise ValueError("Message cannot be empty")

    _emit({"type": "status", "step": "understanding", "label": "Understanding your request..."})

    principal = store.get_principal(principal_id)
    rules = store.get_or_create_rules(principal_id)

    active_session_id: UUID
    if session_id is not None:
        existing_session = store.get_chat_session(principal_id, session_id)
        if existing_session is None:
            raise ValueError("Chat session not found")
        active_session_id = existing_session.id
    else:
        existing_sessions = store.list_chat_sessions(principal_id, limit=1)
        if existing_sessions:
            active_session_id = existing_sessions[0].id
        else:
            created = store.create_chat_session(principal_id, title=cleaned_input[:48])
            active_session_id = created.id

    history = store.list_chat_messages(
        principal_id, limit=20, session_id=active_session_id
    )
    recent_refs = _collect_recent_email_refs(history)

    user_msg = store.create_chat_message(
        principal_id=principal_id,
        session_id=active_session_id,
        role="user",
        content=cleaned_input,
        correlation_id=cid,
    )
    store.touch_chat_session(
        principal_id, active_session_id, title=cleaned_input[:48]
    )

    resolved_gmail: GmailClientProtocol | None = gmail_client
    if resolved_gmail is None:
        try:
            resolved_gmail = _resolve_gmail_client(store, principal_id, None, cfg)
        except GoogleOAuthError as exc:
            if calendar_client is None:
                assistant_msg = store.create_chat_message(
                    principal_id=principal_id,
                    session_id=active_session_id,
                    role="assistant",
                    content=f"Google is not connected yet ({exc}). Please connect Google in Rules & Settings first.",
                    correlation_id=cid,
                )
                return ChatTurnResponse(
                    session_id=active_session_id,
                    user_message=user_msg,
                    assistant_message=assistant_msg,
                )

    ai_client = gemini_client
    if ai_client is None:
        if not cfg.gemini_key:
            raise RuntimeError("GEMINI_KEY is not configured")
        ai_client = genai.Client(api_key=cfg.gemini_key)

    recent_user_msgs = [m.content for m in history[-6:] if m.role == "user"]
    toolbox = _ChatToolbox(
        store=store,
        principal_id=principal_id,
        principal=principal,
        rules=rules,
        gmail_client=resolved_gmail,
        calendar_client=calendar_client,
        settings=cfg,
        recent_refs=recent_refs,
        correlation_id=cid,
        user_message=cleaned_input,
        recent_user_messages=recent_user_msgs,
        gemini_client=ai_client,
        on_event=_emit,
    )

    config = types.GenerateContentConfig(
        system_instruction=_build_system_instruction(rules, principal),
        tools=_tool_declarations(),
        temperature=0.2,
    )
    contents = _format_history_contents(
        history,
        cleaned_input,
        store=store,
        principal_id=principal_id,
    )

    reply_text = ""
    for _ in range(_MAX_TOOL_TURNS):
        response = ai_client.models.generate_content(
            model=cfg.gemini_model,
            contents=contents,
            config=config,
        )
        function_calls = getattr(response, "function_calls", None) or []
        if not function_calls:
            reply_text = _extract_response_text(response)
            break

        # Append model's tool-call turn, then execute each Safe Read/Prepare tool.
        candidates = getattr(response, "candidates", None) or []
        if candidates and getattr(candidates[0], "content", None) is not None:
            contents.append(candidates[0].content)
        else:
            contents.append(
                types.Content(
                    role="model",
                    parts=[
                        types.Part.from_function_call(
                            name=fc.name, args=dict(fc.args or {})
                        )
                        for fc in function_calls
                    ],
                )
            )

        response_parts: list[types.Part] = []
        for fc in function_calls:
            _emit(
                {
                    "type": "tool_start",
                    "tool": fc.name,
                    "label": _tool_step_label(fc.name),
                }
            )
            result = toolbox.execute(fc.name, dict(fc.args or {}))
            _emit(
                {
                    "type": "tool_done",
                    "tool": fc.name,
                    "label": _tool_done_label(fc.name, result),
                }
            )
            response_parts.append(
                types.Part.from_function_response(name=fc.name, response=result)
            )
        contents.append(types.Content(role="user", parts=response_parts))
        _emit({"type": "status", "step": "composing", "label": "Formatting final response..."})

    if not reply_text:
        if toolbox.staged_approval is not None and toolbox.staged_approval.status == "pending_approval":
            item = toolbox.staged_approval
            if item.action_type == "calendar_create_event":
                reply_text = (
                    f"I have staged a Google Calendar event for your approval:\n\n"
                    f"**Summary:** {item.subject}\n\n"
                    f"{item.draft_body}\n\n"
                    f"Review and click **Approve** when ready to create it on Google Calendar."
                )
            else:
                reply_text = (
                    f"I have staged a Gmail draft for your approval:\n\n"
                    f"**To:** {item.recipient_email}\n"
                    f"**Subject:** {item.subject}\n\n"
                    f"{item.draft_body}\n\n"
                    f"Review and click **Approve & Send** below when ready."
                )
        elif toolbox.last_clarification_question:
            reply_text = toolbox.last_clarification_question
        elif toolbox.last_listed_refs:
            lines = [f"{r.index}. {r.subject}" for r in toolbox.last_listed_refs]
            reply_text = "\n".join(lines)
        else:
            reply_text = "Done. Let me know what you would like to handle next."

    persisted_refs = toolbox.last_listed_refs or []
    assistant_msg = store.create_chat_message(
        principal_id=principal_id,
        session_id=active_session_id,
        role="assistant",
        content=reply_text,
        tool_calls=toolbox.executed_tools,
        email_refs=persisted_refs,
        approval_id=toolbox.staged_approval.id if toolbox.staged_approval else None,
        correlation_id=cid,
    )
    store.touch_chat_session(principal_id, active_session_id)
    return ChatTurnResponse(
        session_id=active_session_id,
        user_message=user_msg,
        assistant_message=assistant_msg,
        approval_item=toolbox.staged_approval,
    )
