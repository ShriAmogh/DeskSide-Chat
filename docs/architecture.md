# Executive Assistant Agent — Architecture

## 1. Overview
The Executive Assistant Agent is a text-based, human-in-the-loop assistant for a founder/director. It connects to a principal's Gmail and Google Calendar via least-privilege Google OAuth 2.0, triages incoming mail into `ROUTINE` vs `SENSITIVE`, stages Gmail drafts (`drafts.create`) for routine replies, immediately escalates sensitive mail to a Human Checkpoint, checks live calendar availability before staging clash-free calendar events, manages meeting prep notes, and exposes a conversational DeskSide Chat, Approval Inbox, Calendar & Prep view, Daily Brief, and Rules & Settings UI.

## 2. Stack & Repository Layout
- **Frontend (`apps/web`)**: Next.js (App Router, TypeScript) + Tailwind CSS running on port `3000`. Communicates with FastAPI via `fetch(..., { credentials: "include" })` using HTTP-only signed session cookies (`ea_session`). No Google OAuth tokens or secrets are ever stored in or exposed to the browser.
- **Backend (`apps/api`)**: FastAPI running on port `8000`. Thin HTTP layer handling request correlation IDs, CORS, cookie auth dependencies, and routing into `apps/utils/`.
- **Core Logic (`apps/utils`)**: Configuration (`config.py`), redacted JSON logging (`logging.py`, `redaction.py`), Fernet token encryption (`crypto.py`), Postgres pool + RLS context (`db.py`), OAuth & session signing (`auth.py`, `google_oauth.py`), Gmail & Calendar API clients (`gmail_client.py`, `calendar_client.py`), deterministic guardrails (`guardrails.py`), Gemini triage & chat (`triage.py`, `assistant_chat.py`), single-flight incremental sync (`sync_service.py`, `sync_poller.py`), and domain services (`approvals_service.py`, `calendar_service.py`, `rules_service.py`, `brief_service.py`, `audit_service.py`).
- **Database (`supabase/migrations`)**: Supabase Postgres accessed via `DATABASE_URL` and `psycopg_pool` (`prepare_threshold=None` for Supavisor transaction pooler compatibility).
- **Tests (`tests/{unit,integration,contract}`)**: Deterministic `pytest` suite with mocked Gmail, Calendar, Gemini, and in-memory stores.

## 3. Data Flow (Phase 1 & Phase 2)
1. **Authentication**: Principal clicks **Sign in with Google** -> `GET /api/v1/auth/google/start` sets an OAuth `state`/PKCE cookie and redirects to Google with combined least-privilege Gmail + Calendar scopes -> `GET /api/v1/auth/google/callback` exchanges the code, upserts `public.principals` + `public.assistant_rules`, encrypts OAuth tokens with Fernet into `private.oauth_connections`, and sets an HTTP-only HMAC-signed `ea_session` cookie.
2. **Incremental Gmail Sync**: Every `GMAIL_POLL_INTERVAL_SECONDS` (default `30s`) or on manual `POST /api/v1/gmail/sync`, the single-flight sync service acquires a per-principal lock (in-process `asyncio.Lock` + Postgres advisory lock) and fetches new messages using `users.history.list` (falling back to `users.messages.list` when `gmail_history_id` is missing or returns `404`).
3. **Deterministic Guardrails First**: Before calling Gemini, `classify_deterministic_sensitivity` inspects sender, subject, snippet/body, and custom `sensitivity_keywords` for:
   - Payment, invoice, wire, banking, or expense terms
   - Flight, hotel, or travel itinerary terms
   - Legal, contract, NDA, HR, board, or credential/OTP terms
   Any match forces `classification = 'SENSITIVE'` and `triage_status = 'escalated'`, creates a `gmail_escalated_review` item in `public.approval_queue`, logs to `public.audit_logs`, and **blocks auto-drafting and third-party summarization**.
4. **LLM Triage & Draft Staging**: Non-sensitive messages are evaluated via Gemini (`google-genai`) with structured JSON output and the principal's `reply_templates`. If Gemini marks it `ROUTINE`, the agent calls `gmail.users.drafts.create` (never `send`), queues `gmail_send_draft` in `public.approval_queue` with `status = 'pending_approval'`, and writes to `public.audit_logs`.
5. **Phase 2 — Clash-Free Calendar & Meeting Prep**:
   - **Always Read Schedule First**: Checking availability or staging a calendar booking always calls both `calendar.events.list` (on `primary`) and `calendar.freebusy.query` across the target `[start_time, end_time]` window.
   - **Clash Rejection**: If any busy interval or overlapping event exists, `CalendarClashError` is raised with the conflicting slots and suggested free alternatives—no event is staged or created.
   - **Confidentiality Guard**: When staging an event linked to a email/thread, confidential mail content is never copied into external event descriptions or sent to external attendees.
   - **Staged Approval**: `stage_calendar_event` writes a `calendar_create_event` row to `public.approval_queue` (`status = 'pending_approval'`) and a linked row to `public.staged_calendar_events` (including `freebusy_checked_at`, attendees, timezone, and optional `add_google_meet`), plus an `audit_logs` entry.
   - **Meeting Prep Notes**: Principals and the DeskSide Chat can create/update `public.meeting_prep_notes` surfaced on the Calendar page and in the Daily Brief.
6. **Human Approval Gate**: Only when the principal explicitly calls `POST /api/v1/approvals/{id}/approve` (setting `status = 'approved'` and `approved_by = principal_id`) can `POST /api/v1/approvals/{id}/execute` call `gmail.users.drafts.send` (for `gmail_send_draft`) or `calendar.events.insert` (for `calendar_create_event`, persisting `google_event_id`, `html_link`, and `meet_link`). Executing any non-approved item returns `403 Forbidden` and logs the blocked attempt.

## 4. Database & Multi-Tenant Isolation
- **`private.oauth_connections`**: Stored in a non-exposed `private` schema (`REVOKE ALL` from `PUBLIC, anon, authenticated`) with Fernet-encrypted access and refresh tokens.
- **`public.*` tables** (`principals`, `assistant_rules`, `triaged_emails`, `approval_queue`, `audit_logs`, `chat_messages`, `staged_calendar_events`, `meeting_prep_notes`): Every table enables and forces Row-Level Security (`ENABLE` + `FORCE ROW LEVEL SECURITY`) with policies comparing `principal_id` (or `id` on `principals`) against `(select nullif(current_setting('app.current_principal_id', true), '')::uuid)`.
- **Transaction Context**: Every tenant-scoped DB transaction runs `SELECT set_config('app.current_principal_id', %s, true)` before querying `public.*` tables.

## 5. Logging & Redaction
- All backend logs emit structured JSON containing a `correlation_id` propagated from `X-Correlation-ID` (or generated per sync/request).
- Raw OAuth tokens, secrets, bearer headers, card/bank patterns, and unredacted email bodies are stripped before logging or storing summaries.

## 6. Future Roadmap
- **Daily Brief Delivery**: Scheduled morning brief dispatch via email or WhatsApp after principal opt-in.
- **Document Drive Integration**: Meeting prep document retrieval from Google Drive with read-only scopes.
