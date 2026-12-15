"""Google Calendar REST API v3 wrapper for schedule reads, free/busy checks, and gated event inserts."""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote

import httpx

from apps.utils.logging import get_logger
from apps.utils.schemas import (
    BusyInterval,
    CalendarEventItem,
    CalendarSummaryItem,
    FreeBusyResult,
)

logger = get_logger(__name__)

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"


class CalendarAPIError(RuntimeError):
    """Raised when Google Calendar REST API v3 returns an error response."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@runtime_checkable
class CalendarClientProtocol(Protocol):
    """Structural interface for CalendarClient and test doubles."""

    def list_calendars(
        self, access_token: str | None = None
    ) -> list[CalendarSummaryItem]: ...

    def list_events(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_id: str = "primary",
        max_results: int = 50,
        single_events: bool = True,
        access_token: str | None = None,
    ) -> list[CalendarEventItem]: ...

    def query_freebusy(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_ids: list[str] | None = None,
        access_token: str | None = None,
    ) -> FreeBusyResult: ...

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
    ) -> CalendarEventItem: ...


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_event_boundary(boundary: dict[str, Any]) -> tuple[datetime, bool]:
    """Parse Google Calendar start/end dict into (utc_datetime, is_all_day)."""
    raw_dt = boundary.get("dateTime")
    if raw_dt:
        parsed = datetime.fromisoformat(str(raw_dt).replace("Z", "+00:00"))
        return _ensure_utc(parsed), False
    raw_date = boundary.get("date")
    if raw_date:
        parsed_date = date.fromisoformat(str(raw_date))
        return datetime.combine(parsed_date, time.min, tzinfo=timezone.utc), True
    raise CalendarAPIError("Google Calendar event boundary missing dateTime/date")


def _extract_meet_link(raw: dict[str, Any]) -> str | None:
    if raw.get("hangoutLink"):
        return str(raw["hangoutLink"])
    conf = raw.get("conferenceData") or {}
    for ep in conf.get("entryPoints") or []:
        if ep.get("entryPointType") == "video" and ep.get("uri"):
            return str(ep["uri"])
    return None


def _parse_event_item(
    raw: dict[str, Any], calendar_id: str = "primary"
) -> CalendarEventItem:
    start_dt, is_all_day = _parse_event_boundary(raw.get("start") or {})
    end_dt, _ = _parse_event_boundary(raw.get("end") or {})
    if end_dt <= start_dt and is_all_day:
        end_dt = start_dt + timedelta(days=1)

    transparency = str(
        raw.get("transparency") or ("transparent" if is_all_day else "opaque")
    ).lower()
    attendees = [
        str(a["email"]).strip().lower()
        for a in raw.get("attendees") or []
        if a.get("email")
    ]
    return CalendarEventItem(
        id=str(raw.get("id", "")),
        calendar_id=calendar_id,
        summary=str(raw.get("summary") or "(Busy)"),
        description=raw.get("description"),
        location=raw.get("location"),
        start_time=start_dt,
        end_time=end_dt,
        is_all_day=is_all_day,
        transparency=transparency,
        status=str(raw.get("status") or "confirmed"),
        html_link=raw.get("htmlLink"),
        meet_link=_extract_meet_link(raw),
        attendees=attendees,
    )


class CalendarClient:
    """Thin Google Calendar REST API v3 client supporting injected tokens and httpx.Client."""

    def __init__(
        self,
        access_token: str | None = None,
        http_client: httpx.Client | None = None,
        base_url: str = CALENDAR_API_BASE,
    ) -> None:
        self._access_token = access_token
        self._http_client = http_client
        self._base_url = base_url.rstrip("/")

    def _headers(self, access_token: str | None) -> dict[str, str]:
        token = access_token or self._access_token
        if not token:
            raise CalendarAPIError("Google Calendar access token is required")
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
        except httpx.HTTPError as exc:
            raise CalendarAPIError(
                f"Calendar API {method} {path} network error ({type(exc).__name__})"
            ) from exc
        finally:
            if owns_client:
                client.close()

        if resp.status_code >= 400:
            raise CalendarAPIError(
                f"Calendar API {method} {path} failed with status {resp.status_code}",
                status_code=resp.status_code,
            )
        return resp.json() if resp.content else {}

    def list_calendars(
        self, access_token: str | None = None
    ) -> list[CalendarSummaryItem]:
        data = self._request(
            "GET", "/users/me/calendarList", access_token=access_token
        )
        items: list[CalendarSummaryItem] = []
        for raw in data.get("items") or []:
            if raw.get("id"):
                items.append(
                    CalendarSummaryItem(
                        id=str(raw["id"]),
                        summary=str(raw.get("summary") or raw["id"]),
                        primary=bool(raw.get("primary", False)),
                        time_zone=raw.get("timeZone"),
                        access_role=raw.get("accessRole"),
                    )
                )
        return items

    def list_events(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_id: str = "primary",
        max_results: int = 50,
        single_events: bool = True,
        access_token: str | None = None,
    ) -> list[CalendarEventItem]:
        encoded_cal = quote(calendar_id, safe="")
        params: dict[str, Any] = {
            "timeMin": _ensure_utc(time_min).isoformat(),
            "timeMax": _ensure_utc(time_max).isoformat(),
            "maxResults": max_results,
            "singleEvents": "true" if single_events else "false",
        }
        if single_events:
            params["orderBy"] = "startTime"

        data = self._request(
            "GET",
            f"/calendars/{encoded_cal}/events",
            access_token=access_token,
            params=params,
        )
        events: list[CalendarEventItem] = []
        for raw in data.get("items") or []:
            if str(raw.get("status", "")).lower() == "cancelled":
                continue
            try:
                events.append(_parse_event_item(raw, calendar_id=calendar_id))
            except CalendarAPIError:
                continue
        return events

    def query_freebusy(
        self,
        time_min: datetime,
        time_max: datetime,
        calendar_ids: list[str] | None = None,
        access_token: str | None = None,
    ) -> FreeBusyResult:
        target_ids = calendar_ids or ["primary"]
        primary_id = target_ids[0]
        utc_min = _ensure_utc(time_min)
        utc_max = _ensure_utc(time_max)

        data = self._request(
            "POST",
            "/freeBusy",
            access_token=access_token,
            json_body={
                "timeMin": utc_min.isoformat(),
                "timeMax": utc_max.isoformat(),
                "items": [{"id": cid} for cid in target_ids],
            },
        )
        calendars_map = data.get("calendars") or {}
        busy_intervals: list[BusyInterval] = []
        for cid in target_ids:
            cal_info = calendars_map.get(cid) or {}
            for busy in cal_info.get("busy") or []:
                if busy.get("start") and busy.get("end"):
                    start_dt = _ensure_utc(
                        datetime.fromisoformat(str(busy["start"]).replace("Z", "+00:00"))
                    )
                    end_dt = _ensure_utc(
                        datetime.fromisoformat(str(busy["end"]).replace("Z", "+00:00"))
                    )
                    busy_intervals.append(BusyInterval(start=start_dt, end=end_dt))

        return FreeBusyResult(
            calendar_id=primary_id,
            time_min=utc_min,
            time_max=utc_max,
            busy_intervals=busy_intervals,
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
        """Gated Commit Tool: MUST only be called after assert_approval_gate passes."""
        encoded_cal = quote(calendar_id, safe="")
        cleaned_attendees = [a.strip().lower() for a in (attendees or []) if a and a.strip()]

        params: dict[str, Any] = {}
        if add_google_meet:
            params["conferenceDataVersion"] = 1
        if cleaned_attendees:
            params["sendUpdates"] = "all"

        body: dict[str, Any] = {
            "summary": summary,
            "start": {
                "dateTime": _ensure_utc(start_time).isoformat(),
                "timeZone": timezone,
            },
            "end": {
                "dateTime": _ensure_utc(end_time).isoformat(),
                "timeZone": timezone,
            },
        }
        if description:
            body["description"] = description
        if location:
            body["location"] = location
        if cleaned_attendees:
            body["attendees"] = [{"email": email} for email in cleaned_attendees]
        if add_google_meet:
            body["conferenceData"] = {
                "createRequest": {
                    "requestId": str(uuid.uuid4()),
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }

        data = self._request(
            "POST",
            f"/calendars/{encoded_cal}/events",
            access_token=access_token,
            params=params or None,
            json_body=body,
        )
        return _parse_event_item(data, calendar_id=calendar_id)
