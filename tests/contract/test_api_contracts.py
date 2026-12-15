"""API contract tests verifying OpenAPI routes, auth enforcement, and zero token leakage."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from apps.utils.gmail_client import GmailParsedMessage
from apps.utils.schemas import AssistantRulesUpdate, Principal
from tests.conftest import MockGmailClient

FORBIDDEN_TOKEN_KEYS = frozenset(
    {
        "encrypted_access_token",
        "encrypted_refresh_token",
        "access_token",
        "refresh_token",
    }
)

FORBIDDEN_TOKEN_VALUES = (
    "ya29.fake-access-token-a",
    "1//fake-refresh-token-a",
    "ya29.fake-access-token-b",
    "1//fake-refresh-token-b",
)


def _assert_no_token_leak(payload: Any, path: str = "$") -> None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            lowered = str(key).lower()
            assert lowered not in FORBIDDEN_TOKEN_KEYS, (
                f"Forbidden token field '{key}' exposed at {path}"
            )
            _assert_no_token_leak(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            _assert_no_token_leak(item, f"{path}[{idx}]")
    elif isinstance(payload, str):
        for secret_val in FORBIDDEN_TOKEN_VALUES:
            assert secret_val not in payload, f"Raw OAuth token leaked at {path}"


def test_openapi_schema_includes_all_phase_1_endpoints(anon_client) -> None:
    schema = anon_client.get("/openapi.json").json()
    paths = schema["paths"]

    expected: dict[str, set[str]] = {
        "/health": {"get"},
        "/api/v1/auth/google/start": {"get"},
        "/api/v1/auth/google/callback": {"get"},
        "/api/v1/auth/me": {"get"},
        "/api/v1/auth/logout": {"post"},
        "/api/v1/auth/google": {"delete"},
        "/api/v1/gmail/sync": {"post"},
        "/api/v1/gmail/messages": {"get"},
        "/api/v1/approvals": {"get"},
        "/api/v1/approvals/{approval_id}/approve": {"post"},
        "/api/v1/approvals/{approval_id}/reject": {"post"},
        "/api/v1/approvals/{approval_id}/execute": {"post"},
        "/api/v1/brief/daily": {"get"},
        "/api/v1/rules": {"get", "put"},
        "/api/v1/audit-logs": {"get"},
        "/api/v1/chat/messages": {"get", "delete"},
        "/api/v1/chat/message": {"post"},
        "/api/v1/calendar/events": {"get"},
        "/api/v1/calendar/freebusy": {"post"},
        "/api/v1/calendar/stage": {"post"},
        "/api/v1/calendar/staged": {"get"},
        "/api/v1/calendar/prep-notes": {"get", "post"},
        "/api/v1/calendar/prep-notes/{note_id}": {"patch"},
    }

    for path, methods in expected.items():
        assert path in paths, f"Missing OpenAPI endpoint: {path}"
        actual_methods = set(paths[path].keys())
        assert methods <= actual_methods, (
            f"Endpoint {path} missing methods {methods - actual_methods}"
        )


def test_unauthenticated_protected_endpoints_return_401(anon_client) -> None:
    for method, path in (
        ("GET", "/api/v1/auth/me"),
        ("POST", "/api/v1/gmail/sync"),
        ("GET", "/api/v1/gmail/messages"),
        ("GET", "/api/v1/approvals"),
        ("GET", "/api/v1/audit-logs"),
        ("GET", "/api/v1/rules"),
        ("GET", "/api/v1/brief/daily"),
        ("GET", "/api/v1/calendar/events"),
        ("POST", "/api/v1/calendar/freebusy"),
        ("POST", "/api/v1/calendar/stage"),
        ("GET", "/api/v1/calendar/staged"),
        ("GET", "/api/v1/calendar/prep-notes"),
    ):
        resp = anon_client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} should require auth"
        assert "X-Correlation-ID" in resp.headers


def test_api_responses_never_expose_oauth_tokens(
    client_a,
    principal_a: Principal,
    fake_gmail: MockGmailClient,
) -> None:
    # Seed a message + approval + rules update + daily brief
    fake_gmail.add_message(
        GmailParsedMessage(
            message_id="contract-msg-1",
            thread_id="thread-contract-1",
            history_id="120",
            sender_email="colleague@example.com",
            sender_name="Colleague",
            recipient_email=principal_a.email,
            subject="Agenda for Monday",
            received_at=datetime.now(timezone.utc),
            snippet="Can we review the agenda on Monday?",
            body_text="Can we review the agenda on Monday?",
            label_ids=["INBOX"],
        ),
        history_id="120",
    )
    assert client_a.post("/api/v1/gmail/sync").status_code == 200
    assert (
        client_a.put(
            "/api/v1/rules",
            json=AssistantRulesUpdate(sensitivity_keywords=["board-deck"]).model_dump(
                exclude_none=True
            ),
        ).status_code
        == 200
    )

    cid = str(uuid.uuid4())
    for endpoint in (
        "/health",
        "/api/v1/auth/me",
        "/api/v1/gmail/messages",
        "/api/v1/approvals",
        "/api/v1/audit-logs",
        "/api/v1/rules",
        "/api/v1/brief/daily",
        "/api/v1/calendar/events",
        "/api/v1/calendar/staged",
        "/api/v1/calendar/prep-notes",
    ):
        resp = client_a.get(endpoint, headers={"X-Correlation-ID": cid})
        assert resp.status_code == 200, f"GET {endpoint} failed: {resp.text}"
        assert resp.headers.get("X-Correlation-ID") == cid
        data = resp.json()
        _assert_no_token_leak(data, path=endpoint)
        raw_text = resp.text
        for forbidden_key in FORBIDDEN_TOKEN_KEYS:
            assert forbidden_key not in raw_text, (
                f"Forbidden key '{forbidden_key}' appeared in response of {endpoint}"
            )
        for secret_val in FORBIDDEN_TOKEN_VALUES:
            assert secret_val not in raw_text

    # Spot-check /api/v1/auth/me safe metadata
    me = client_a.get("/api/v1/auth/me").json()
    assert me["principal_id"] == str(principal_a.id)
    assert me["email"] == principal_a.email
    assert me["google_connected"] is True
    assert me["calendar_connected"] is True
    assert "https://www.googleapis.com/auth/gmail.readonly" in me["scopes"]
    assert "https://www.googleapis.com/auth/calendar.events" in me["scopes"]
