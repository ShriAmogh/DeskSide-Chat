# Google Calendar Integration & Guardrails (Phase 2)

## 1. Overview
Phase 2 adds read/prepare/commit Google Calendar capabilities and meeting prep notes while preserving strict human-in-the-loop approval gates.

## 2. OAuth Scopes & Permissions
- **OAuth Scopes**:
  - `https://www.googleapis.com/auth/calendar.readonly` (read calendars, events, and `freebusy`)
  - `https://www.googleapis.com/auth/calendar.events` (insert events only upon explicit principal approval)
- **Principal Access Rules (`public.assistant_rules.access_permissions`)**:
  - `calendar_read` (default `true` when omitted; set `false` in Rules & Settings to disable Calendar reads)
  - `calendar_write` (default `true` when omitted; set `false` in Rules & Settings to block staging/committing Calendar events)
- **Scope Enforcement**: Calling Calendar endpoints with an older token missing Calendar scopes raises `CalendarScopeError` (`403`), directing the principal to re-authenticate via Google OAuth.

## 3. Clash-Free Scheduling Invariant
Before any meeting slot is staged for approval:
1. The backend reads the principal's live schedule (`calendar.events.list` on `primary`) **and** queries `calendar.freebusy.query` over `[start_time, end_time]`.
2. If any overlapping busy interval or event exists in that window, `CalendarClashError` is returned with the conflicting slot details and suggested alternative free slots. No `approval_queue` or `staged_calendar_events` row is created.
3. Only when the window is confirmed free is an `approval_queue` row (`action_type = 'calendar_create_event'`, `status = 'pending_approval'`) and linked `staged_calendar_events` row created, along with a `calendar_event_staged` entry in `audit_logs`.

## 4. Human Approval Gate & Confidentiality
- **No Autonomous Booking**: `calendar.events.insert` is **never** called during chat, email triage, or staging.
- **Explicit Sign-Off Required**: Executing a staged calendar event requires `POST /api/v1/approvals/{approval_id}/approve` followed by `POST /api/v1/approvals/{approval_id}/execute`. Attempting to execute an unapproved item returns `403 Forbidden` and records an audit log.
- **Google Meet & Attendees**: When approved and executed, `add_google_meet = true` passes `conferenceDataVersion=1` to generate a Google Meet link (`meet_link`), and `attendees` uses `sendUpdates="all"`.
- **Confidentiality Rule**: Confidential or `SENSITIVE` email content is never copied into external event descriptions or shared with external attendees.

## 5. Meeting Prep Notes
- Stored in `public.meeting_prep_notes` with RLS enforced per `principal_id`.
- Supports `active`, `completed`, and `dismissed` statuses, optional `google_event_id`, `event_start`, and `reminder_at` timestamps, and appears in both the Calendar & Prep page and the Daily Brief.
