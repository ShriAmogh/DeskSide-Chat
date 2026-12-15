"""Gmail REST API v1 wrapper with Safe Prepare (create_draft) and Gated Commit (send_draft)."""

from __future__ import annotations

import base64
import html
import re
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

from apps.utils.logging import get_logger

logger = get_logger(__name__)

GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1"
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class GmailAPIError(RuntimeError):
    """Raised when Gmail REST API returns an error status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class GmailHistoryExpiredError(GmailAPIError):
    """Raised when Gmail historyId returns 404 and a full messages.list fallback is required."""


class GmailProfile(BaseModel):
    email_address: str
    messages_total: int = 0
    threads_total: int = 0
    history_id: str | None = None


class GmailMessageRef(BaseModel):
    id: str
    thread_id: str | None = None


class GmailMessageList(BaseModel):
    messages: list[GmailMessageRef] = Field(default_factory=list)
    next_page_token: str | None = None
    result_size_estimate: int = 0


class GmailHistoryPage(BaseModel):
    history_id: str | None = None
    added_message_ids: list[str] = Field(default_factory=list)
    next_page_token: str | None = None


class GmailParsedMessage(BaseModel):
    """Parsed Gmail message headers + local-only decoded text body."""

    message_id: str
    thread_id: str
    history_id: str | None = None
    sender_email: str
    sender_name: str | None = None
    recipient_email: str | None = None
    subject: str
    received_at: datetime
    snippet: str = ""
    body_text: str = Field(default="", repr=False)
    message_id_header: str | None = None
    references_header: str | None = None
    label_ids: list[str] = Field(default_factory=list)


class GmailDraftResult(BaseModel):
    draft_id: str
    message_id: str | None = None
    thread_id: str | None = None


class GmailSendResult(BaseModel):
    message_id: str
    thread_id: str | None = None
    label_ids: list[str] = Field(default_factory=list)


@runtime_checkable
class GmailClientProtocol(Protocol):
    """Structural interface for GmailClient and test doubles."""

    def get_profile(self, user_id: str = "me", access_token: str | None = None) -> GmailProfile: ...
    def list_messages(
        self,
        max_results: int = 20,
        query: str | None = None,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailMessageList: ...
    def list_history(
        self,
        start_history_id: str,
        max_results: int = 100,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailHistoryPage: ...
    def get_message_parsed(
        self, message_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailParsedMessage: ...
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
    ) -> GmailDraftResult: ...
    def send_draft(
        self, draft_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailSendResult: ...


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padding = "=" * (-len(data) % 4)
    raw = base64.urlsafe_b64decode(data + padding)
    return raw.decode("utf-8", errors="replace")


def _extract_body_from_payload(payload: dict[str, Any]) -> str:
    """Recursively extract decoded text/plain (or stripped text/html fallback) from Gmail payload."""
    mime_type = str(payload.get("mimeType", "")).lower()
    body_data = payload.get("body", {}).get("data")
    if mime_type == "text/plain" and body_data:
        return _decode_b64url(body_data)

    plain_parts: list[str] = []
    html_parts: list[str] = []
    for part in payload.get("parts") or []:
        part_mime = str(part.get("mimeType", "")).lower()
        if part_mime == "text/plain" and part.get("body", {}).get("data"):
            plain_parts.append(_decode_b64url(part["body"]["data"]))
        elif part_mime.startswith("multipart/"):
            nested = _extract_body_from_payload(part)
            if nested:
                plain_parts.append(nested)
        elif part_mime == "text/html" and part.get("body", {}).get("data"):
            raw_html = _decode_b64url(part["body"]["data"])
            stripped = html.unescape(_HTML_TAG_RE.sub(" ", raw_html))
            html_parts.append(" ".join(stripped.split()))

    if plain_parts:
        return "\n".join(plain_parts).strip()
    if html_parts:
        return "\n".join(html_parts).strip()
    if mime_type == "text/html" and body_data:
        raw_html = _decode_b64url(body_data)
        return " ".join(html.unescape(_HTML_TAG_RE.sub(" ", raw_html)).split())
    if body_data:
        return _decode_b64url(body_data)
    return ""


def _parse_received_at(date_header: str | None, internal_date_ms: str | None) -> datetime:
    if date_header:
        try:
            dt = parsedate_to_datetime(date_header)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (TypeError, ValueError, IndexError):
            pass
    if internal_date_ms:
        try:
            return datetime.fromtimestamp(int(internal_date_ms) / 1000.0, tz=timezone.utc)
        except (TypeError, ValueError):
            pass
    return datetime.now(timezone.utc)


def _build_raw_rfc2822(
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> str:
    msg = EmailMessage()
    msg["To"] = to_email
    msg["Subject"] = subject
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    elif in_reply_to:
        msg["References"] = in_reply_to
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


class GmailClient:
    """Thin Gmail REST API v1 client supporting injected tokens and httpx.Client."""

    def __init__(
        self,
        access_token: str | None = None,
        http_client: httpx.Client | None = None,
        base_url: str = GMAIL_API_BASE,
    ) -> None:
        self._access_token = access_token
        self._http_client = http_client
        self._base_url = base_url.rstrip("/")

    def _headers(self, access_token: str | None) -> dict[str, str]:
        token = access_token or self._access_token
        if not token:
            raise GmailAPIError("Gmail access token is required")
        return {"Authorization": f"Bearer {token}"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        access_token: str | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=20.0)
        try:
            resp = client.request(
                method,
                url,
                headers=self._headers(access_token),
                params=params,
                json=json_body,
            )
        finally:
            if owns_client:
                client.close()

        if resp.status_code == 404:
            raise GmailAPIError("Gmail resource not found", status_code=404)
        if resp.status_code >= 400:
            raise GmailAPIError(
                f"Gmail API {method} {path} failed with status {resp.status_code}",
                status_code=resp.status_code,
            )
        return resp.json() if resp.content else {}

    def get_profile(
        self, user_id: str = "me", access_token: str | None = None
    ) -> GmailProfile:
        data = self._request("GET", f"/users/{user_id}/profile", access_token=access_token)
        return GmailProfile(
            email_address=str(data.get("emailAddress", "")).lower(),
            messages_total=int(data.get("messagesTotal", 0)),
            threads_total=int(data.get("threadsTotal", 0)),
            history_id=str(data["historyId"]) if data.get("historyId") is not None else None,
        )

    def list_messages(
        self,
        max_results: int = 20,
        query: str | None = None,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailMessageList:
        params: dict[str, Any] = {"maxResults": max_results}
        if query:
            params["q"] = query
        if page_token:
            params["pageToken"] = page_token
        data = self._request(
            "GET", f"/users/{user_id}/messages", access_token=access_token, params=params
        )
        refs = [
            GmailMessageRef(id=str(m["id"]), thread_id=m.get("threadId"))
            for m in data.get("messages") or []
            if m.get("id")
        ]
        return GmailMessageList(
            messages=refs,
            next_page_token=data.get("nextPageToken"),
            result_size_estimate=int(data.get("resultSizeEstimate", len(refs))),
        )

    def list_history(
        self,
        start_history_id: str,
        max_results: int = 100,
        page_token: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailHistoryPage:
        params: dict[str, Any] = {
            "startHistoryId": start_history_id,
            "maxResults": max_results,
            "historyTypes": "messageAdded",
        }
        if page_token:
            params["pageToken"] = page_token
        try:
            data = self._request(
                "GET",
                f"/users/{user_id}/history",
                access_token=access_token,
                params=params,
            )
        except GmailAPIError as exc:
            if exc.status_code == 404:
                raise GmailHistoryExpiredError(
                    f"Gmail historyId {start_history_id} expired or not found",
                    status_code=404,
                ) from exc
            raise

        added_ids: list[str] = []
        seen: set[str] = set()
        for record in data.get("history") or []:
            for added in record.get("messagesAdded") or []:
                msg = added.get("message") or {}
                msg_id = msg.get("id")
                if msg_id and msg_id not in seen:
                    seen.add(msg_id)
                    added_ids.append(str(msg_id))

        return GmailHistoryPage(
            history_id=str(data["historyId"]) if data.get("historyId") is not None else None,
            added_message_ids=added_ids,
            next_page_token=data.get("nextPageToken"),
        )

    def get_message_parsed(
        self, message_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailParsedMessage:
        data = self._request(
            "GET",
            f"/users/{user_id}/messages/{message_id}",
            access_token=access_token,
            params={"format": "full"},
        )
        payload = data.get("payload") or {}
        headers = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in payload.get("headers") or []
        }

        sender_name, sender_email = parseaddr(headers.get("from", ""))
        _, recipient_email = parseaddr(headers.get("to", ""))
        subject = headers.get("subject", "(No Subject)") or "(No Subject)"
        received_at = _parse_received_at(
            headers.get("date"), data.get("internalDate")
        )
        body_text = _extract_body_from_payload(payload)

        return GmailParsedMessage(
            message_id=str(data["id"]),
            thread_id=str(data.get("threadId", "")),
            history_id=str(data["historyId"]) if data.get("historyId") is not None else None,
            sender_email=sender_email.lower(),
            sender_name=sender_name or None,
            recipient_email=recipient_email.lower() if recipient_email else None,
            subject=subject,
            received_at=received_at,
            snippet=str(data.get("snippet", "")),
            body_text=body_text,
            message_id_header=headers.get("message-id"),
            references_header=headers.get("references"),
            label_ids=[str(lbl) for lbl in data.get("labelIds") or []],
        )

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
        """Safe Prepare Tool: stages a draft in Gmail without sending it."""
        raw = _build_raw_rfc2822(
            to_email=to_email,
            subject=subject,
            body=body,
            in_reply_to=in_reply_to,
            references=references,
        )
        message_obj: dict[str, Any] = {"raw": raw}
        if thread_id:
            message_obj["threadId"] = thread_id

        data = self._request(
            "POST",
            f"/users/{user_id}/drafts",
            access_token=access_token,
            json_body={"message": message_obj},
        )
        msg = data.get("message") or {}
        return GmailDraftResult(
            draft_id=str(data["id"]),
            message_id=str(msg["id"]) if msg.get("id") else None,
            thread_id=str(msg["threadId"]) if msg.get("threadId") else thread_id,
        )

    def update_draft(
        self,
        draft_id: str,
        to_email: str,
        subject: str,
        body: str,
        thread_id: str | None = None,
        user_id: str = "me",
        access_token: str | None = None,
    ) -> GmailDraftResult:
        """Update an existing staged draft (used only when principal edits before send)."""
        raw = _build_raw_rfc2822(to_email=to_email, subject=subject, body=body)
        message_obj: dict[str, Any] = {"raw": raw}
        if thread_id:
            message_obj["threadId"] = thread_id
        data = self._request(
            "PUT",
            f"/users/{user_id}/drafts/{draft_id}",
            access_token=access_token,
            json_body={"id": draft_id, "message": message_obj},
        )
        msg = data.get("message") or {}
        return GmailDraftResult(
            draft_id=str(data.get("id", draft_id)),
            message_id=str(msg["id"]) if msg.get("id") else None,
            thread_id=str(msg["threadId"]) if msg.get("threadId") else thread_id,
        )

    def send_draft(
        self, draft_id: str, user_id: str = "me", access_token: str | None = None
    ) -> GmailSendResult:
        """Gated Commit Tool: MUST only be called after assert_approval_gate passes."""
        data = self._request(
            "POST",
            f"/users/{user_id}/drafts/send",
            access_token=access_token,
            json_body={"id": draft_id},
        )
        return GmailSendResult(
            message_id=str(data["id"]),
            thread_id=str(data["threadId"]) if data.get("threadId") else None,
            label_ids=[str(lbl) for lbl in data.get("labelIds") or []],
        )

