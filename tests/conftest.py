"""Shared pytest fixtures for isolated, deterministic Executive Assistant tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from apps.api.main import create_app
from apps.utils.auth import sign_session_token
from apps.utils.calendar_client import CalendarAPIError
from apps.utils.config import Settings
from apps.utils.crypto import encrypt_token, generate_fernet_key
from apps.utils.db import InMemoryStore
from apps.utils.gmail_client import (
    GmailDraftResult,
    GmailHistoryExpiredError,
    GmailHistoryPage,
    GmailMessageList,
    GmailMessageRef,
    GmailParsedMessage,
    GmailProfile,
    GmailSendResult,
)
from apps.utils.google_oauth import GOOGLE_OAUTH_SCOPES
from apps.utils.schemas import (
    BusyInterval,
    CalendarEventItem,
    CalendarSummaryItem,
    FreeBusyResult,
    Principal,
)
from apps.utils.sync_service import reset_sync_locks
from apps.utils.triage import GeminiTriageOutput


class MockGmailClient:
    """Deterministic in-memory GmailClientProtocol double (never hits network)."""

    def __init__(self, principal_email: str = "principal_a@example.com") -> None:
        self.principal_email = principal_email
        self.profile_history_id = "100"
        self.messages: dict[str, GmailParsedMessage] = {}
        self.history_pages: dict[str, GmailHistoryPage] = {}
        self.expire_history_ids: set[str] = set()
        self.list_history_calls: list[str] = []
        self.list_messages_calls: int = 0
        self.created_drafts: list[dict[str, Any]] = []
        self.sent_drafts: list[str] = []

    def add_message(self, msg: GmailParsedMessage, *, history_id: str | None = None) -> None:
        self.messages[msg.message_id] = msg
        if history_id is not None:
            page = self.history_pages.get(
                "100",
                GmailHistoryPage(history_id=history_id, added_message_ids=[]),
            )
            if msg.message_id not in page.added_message_ids:
                page.added_message_ids.append(msg.message_id)
            page.history_id = history_id
            self.history_pages["100"] = page

    def get_profile(self, user_id: str = "me", access_token: str | None = None) -> GmailProfile:
        return GmailProfile(
            email_address=self.principal_email,
            messages_total=len(self.messages),
            threads_total=len(self.messages),
            history_id=self.profile_history_id,
        )

    def list_messages(
        self,
        max_results: int = 20,
        query: str | None = None,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailMessageList:
        self.list_messages_calls += 1
        refs = [
            GmailMessageRef(id=m.message_id, thread_id=m.thread_id)
            for m in list(self.messages.values())[:max_results]
        ]
        return GmailMessageList(messages=refs, result_size_estimate=len(refs))

    def list_history(
        self,
        start_history_id: str,
        max_results: int = 100,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailHistoryPage:
        self.list_history_calls.append(start_history_id)
        if start_history_id in self.expire_history_ids:
            raise GmailHistoryExpiredError(
                f"History ID {start_history_id} expired", status_code=404
            )
        return self.history_pages.get(
            start_history_id,
            GmailHistoryPage(history_id=start_history_id, added_message_ids=[]),
        )

    def get_message_parsed(
        self, message_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailParsedMessage:
        return self.messages[message_id]

    def create_draft(
        self,
        to_email: str,
        subject: str,
        body: str,
        thread_id: str | None = None,
        in_reply_to: str | None = None,
        references: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailDraftResult:
        draft_id = f"draft-{len(self.created_drafts) + 1}"
        self.created_drafts.append(
            {
                "draft_id": draft_id,
                "to_email": to_email,
                "subject": subject,
                "body": body,
                "thread_id": thread_id,
            }
        )
        return GmailDraftResult(
            draft_id=draft_id,
            message_id=f"draft-msg-{len(self.created_drafts)}",
            thread_id=thread_id,
        )

    def send_draft(
        self, draft_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailSendResult:
        self.sent_drafts.append(draft_id)
        return GmailSendResult(
            message_id=f"sent-{len(self.sent_drafts)}",
            thread_id="thread-sent",
            label_ids=["SENT"],
        )


class MockCalendarClient:
    """Deterministic in-memory CalendarClientProtocol double (never hits Google Calendar API)."""

    def __init__(self, principal_email: str = "principal_a@example.com") -> None:
        self.principal_email = principal_email
        self.calendars: list[CalendarSummaryItem] = [
            CalendarSummaryItem(
                id="primary",
                summary=principal_email,
                primary=True,
                time_zone="Asia/Kolkata",
                access_role="owner",
            )
        ]
        self.events: list[CalendarEventItem] = []
        self.extra_busy_intervals: list[BusyInterval] = []
        self.list_events_calls: list[dict[str, Any]] = []
        self.query_freebusy_calls: list[dict[str, Any]] = []
        self.inserted_events: list[dict[str, Any]] = []
        self.raise_on_insert: CalendarAPIError | None = None

    @staticmethod
    def _utc(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def add_event(
        self,
        *,
        event_id: str = "ev-1",
        summary: str = "Existing Meeting",
        start_time: datetime,
        end_time: datetime,
        calendar_id: str = "primary",
        is_all_day: bool = False,
        transparency: str = "opaque",
        status: str = "confirmed",
        attendees: list[str] | None = None,
        meet_link: str | None = None,
    ) -> CalendarEventItem:
        ev = CalendarEventItem(
            id=event_id,
            calendar_id=calendar_id,
            summary=summary,
            start_time=self._utc(start_time),
            end_time=self._utc(end_time),
            is_all_day=is_all_day,
            transparency=transparency,
            status=status,
            attendees=list(attendees or []),
            meet_link=meet_link,
        )
        self.events.append(ev)
        return ev

    def list_calendars(self, access_token: str | None = None) -> list[CalendarSummaryItem]:
        return list(self.calendars)

    def list_events(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_id: str = "primary",
        max_results: int = 50,
        single_events: bool = True,
        access_token: str | None = None,
    ) -> list[CalendarEventItem]:
        utc_min = self._utc(time_min)
        utc_max = self._utc(time_max)
        self.list_events_calls.append(
            {
                "time_min": utc_min,
                "time_max": utc_max,
                "calendar_id": calendar_id,
                "max_results": max_results,
            }
        )
        matched = [
            ev
            for ev in self.events
            if ev.calendar_id == calendar_id
            and ev.status.lower() != "cancelled"
            and self._utc(ev.start_time) < utc_max
            and self._utc(ev.end_time) > utc_min
        ]
        matched.sort(key=lambda ev: ev.start_time)
        return matched[:max_results]

    def query_freebusy(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_ids: list[str] | None = None,
        access_token: str | None = None,
    ) -> FreeBusyResult:
        utc_min = self._utc(time_min)
        utc_max = self._utc(time_max)
        target_ids = calendar_ids or ["primary"]
        self.query_freebusy_calls.append(
            {
                "time_min": utc_min,
                "time_max": utc_max,
                "calendar_ids": list(target_ids),
            }
        )
        busy: list[BusyInterval] = []
        for ev in self.events:
            if (
                ev.calendar_id in target_ids
                and ev.status.lower() != "cancelled"
                and ev.transparency.lower() != "transparent"
                and self._utc(ev.start_time) < utc_max
                and self._utc(ev.end_time) > utc_min
            ):
                busy.append(
                    BusyInterval(
                        start=self._utc(ev.start_time),
                        end=self._utc(ev.end_time),
                    )
                )
        for extra in self.extra_busy_intervals:
            if self._utc(extra.start) < utc_max and self._utc(extra.end) > utc_min:
                busy.append(extra)
        return FreeBusyResult(
            calendar_id=target_ids[0],
            time_min=utc_min,
            time_max=utc_max,
            busy_intervals=busy,
        )

    def insert_event(
        self,
        summary: str,
        start_time: datetime,
        end_time: datetime,
        timezone: str,
        calendar_id: str = "primary",
        description: str | None = None,
        location: str | None = None,
        attendees: list[str] | None = None,
        add_google_meet: bool = False,
        access_token: str | None = None,
    ) -> CalendarEventItem:
        if self.raise_on_insert is not None:
            raise self.raise_on_insert
        cleaned_attendees = [a.strip().lower() for a in (attendees or []) if a and a.strip()]
        seq = len(self.inserted_events) + 1
        event_id = f"gcal-ev-{seq}"
        meet_link = f"https://meet.google.com/mock-meet-{seq}" if add_google_meet else None
        html_link = f"https://calendar.google.com/calendar/event?eid={event_id}"
        self.inserted_events.append(
            {
                "id": event_id,
                "summary": summary,
                "start_time": self._utc(start_time),
                "end_time": self._utc(end_time),
                "timezone": timezone,
                "calendar_id": calendar_id,
                "description": description,
                "location": location,
                "attendees": cleaned_attendees,
                "add_google_meet": add_google_meet,
                "send_updates": "all" if cleaned_attendees else None,
                "conference_data_version": 1 if add_google_meet else None,
            }
        )
        created = CalendarEventItem(
            id=event_id,
            calendar_id=calendar_id,
            summary=summary,
            description=description,
            location=location,
            start_time=self._utc(start_time),
            end_time=self._utc(end_time),
            is_all_day=False,
            transparency="opaque",
            status="confirmed",
            html_link=html_link,
            meet_link=meet_link,
            attendees=cleaned_attendees,
        )
        self.events.append(created)
        return created


class MockGeminiClient:
    """Mock `google-genai` client returning deterministic structured JSON triage outputs."""

    def __init__(self, default_output: GeminiTriageOutput | None = None) -> None:
        self.calls: list[str] = []
        self.default_output = default_output or GeminiTriageOutput(
            classification="ROUTINE",
            reason="Standard meeting scheduling request",
            reply_subject="Re: Coffee chat",
            reply_body="Thank you for reaching out. Happy to meet next Tuesday at 2 PM.",
            brief_bullet="Coffee chat scheduling request",
        )
        self.models = SimpleNamespace(generate_content=self._generate_content)

    def _generate_content(self, *, model: str, contents: str, config: Any) -> SimpleNamespace:
        self.calls.append(contents)
        return SimpleNamespace(
            parsed=self.default_output,
            text=self.default_output.model_dump_json(),
        )


@pytest.fixture()
def fernet_key() -> str:
    return generate_fernet_key()


@pytest.fixture()
def test_settings(fernet_key: str) -> Settings:
    return Settings(
        gemini_key="test-fake-gemini-key",
        database_url="",
        supabase_url="https://test.supabase.local",
        supabase_publishable_key="test-pub-key",
        google_client_id="test-google-client-id",
        google_client_secret="test-google-client-secret",
        app_session_secret="test-session-secret-key-at-least-32-chars",
        token_encryption_key=fernet_key,
        gmail_poll_interval_seconds=30,
        enable_background_poller=False,
        cookie_secure=False,
    )


@pytest.fixture()
def store() -> InMemoryStore:
    reset_sync_locks()
    repo = InMemoryStore()
    yield repo
    reset_sync_locks()


@pytest.fixture()
def principal_a(store: InMemoryStore, fernet_key: str) -> Principal:
    principal = store.upsert_principal("principal_a@example.com", "Principal A")
    store.get_or_create_rules(principal.id)
    store.upsert_oauth_connection(
        principal_id=principal.id,
        provider="google",
        google_email="principal_a@example.com",
        scopes=list(GOOGLE_OAUTH_SCOPES),
        encrypted_access_token=encrypt_token("ya29.fake-access-token-a", key=fernet_key),
        encrypted_refresh_token=encrypt_token("1//fake-refresh-token-a", key=fernet_key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )
    return principal


@pytest.fixture()
def principal_b(store: InMemoryStore, fernet_key: str) -> Principal:
    principal = store.upsert_principal("principal_b@example.com", "Principal B")
    store.get_or_create_rules(principal.id)
    store.upsert_oauth_connection(
        principal_id=principal.id,
        provider="google",
        google_email="principal_b@example.com",
        scopes=list(GOOGLE_OAUTH_SCOPES),
        encrypted_access_token=encrypt_token("ya29.fake-access-token-b", key=fernet_key),
        encrypted_refresh_token=encrypt_token("1//fake-refresh-token-b", key=fernet_key),
        token_expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        gmail_history_id="100",
    )
    return principal


@pytest.fixture()
def fake_gmail() -> MockGmailClient:
    return MockGmailClient()


@pytest.fixture()
def fake_calendar() -> MockCalendarClient:
    return MockCalendarClient()


@pytest.fixture()
def fake_gemini() -> MockGeminiClient:
    return MockGeminiClient()


@pytest.fixture()
def app(
    store: InMemoryStore,
    test_settings: Settings,
    fake_gmail: MockGmailClient,
    fake_calendar: MockCalendarClient,
    fake_gemini: MockGeminiClient,
):
    fastapi_app = create_app(
        store=store,
        settings=test_settings,
        enable_poller=False,
    )
    fastapi_app.state.gmail_client = fake_gmail
    fastapi_app.state.calendar_client = fake_calendar
    fastapi_app.state.gemini_client = fake_gemini
    return fastapi_app


@pytest.fixture()
def client_a(app, principal_a: Principal, test_settings: Settings):
    token = sign_session_token(
        principal_a.id, principal_a.email, secret=test_settings.app_session_secret
    )
    with TestClient(app) as client:
        client.cookies.set(test_settings.session_cookie_name, token)
        yield client


@pytest.fixture()
def client_b(app, principal_b: Principal, test_settings: Settings):
    token = sign_session_token(
        principal_b.id, principal_b.email, secret=test_settings.app_session_secret
    )
    with TestClient(app) as client:
        client.cookies.set(test_settings.session_cookie_name, token)
        yield client


@pytest.fixture()
def anon_client(app):
    with TestClient(app) as client:
        yield client
