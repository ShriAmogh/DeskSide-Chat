# DeskSide — Executive Assistant Agent

## About

DeskSide is a text-based Executive Assistant Agent for a founder or director. It manages Primary Gmail triage, conversational inbox queries, templated reply/new-email drafting, clash-free Google Calendar scheduling, meeting prep notes, and a Daily Brief—all behind strict human-in-the-loop approval gates.

**Stack:** Next.js + Tailwind CSS (`apps/web`), FastAPI (`apps/api`), shared core services (`apps/utils`), Supabase Postgres (`DATABASE_URL` with Row-Level Security), Gemini (`google-genai` SDK), and Google OAuth 2.0 (Gmail + Google Calendar).

## WalkThrough Video on Youtube

Link : https://www.youtube.com/watch?v=8Vr6QNmmrQU

---

## Architecture

```mermaid
flowchart LR
    Web["apps/web (Next.js :3000)"] -->|HTTP-only ea_session cookie| API["apps/api (FastAPI :8000)"]
    API --> Utils["apps/utils (Core Services & Guardrails)"]
    Utils -->|google-genai SDK| Gemini["Gemini API"]
    Utils -->|Encrypted OAuth Tokens| Google["Gmail & Google Calendar APIs"]
    Utils -->|psycopg_pool + RLS| DB["Supabase Postgres"]
```

- **`apps/web` (Frontend, port `3000`):** Assistant Chat (`/`), Approval Inbox (`/inbox` with Calendar Approvals, Inbox Approvals, Primary Mails, and Audit Log), Calendar (`/calendar`), Daily Brief (`/brief`), and Rules & Settings (`/settings`).
- **`apps/api` (Backend, port `8000`):** Thin FastAPI routers (`auth`, `chat`, `gmail`, `calendar`, `approvals`, `brief`, `rules`, `audit`, `health`), correlation-ID middleware, and 30s background poller lifecycle.
- **`apps/utils` (Core Logic):** Config, Fernet token encryption, redacted logging, Postgres/InMemory stores, Google OAuth, Gmail/Calendar REST clients, deterministic guardrails, Gemini triage/chat, and gated commit execution.
- **`supabase/migrations/`:** Versioned SQL schemas (`0001`–`0003`) with `private.oauth_connections` (unexposed) and RLS-enforced `public.*` tables.

---

## Query Flow (Chat Area → Result Block)

1. **User Submits Query (`apps/web/src/app/page.tsx`):** `api.streamChatMessage` sends `POST /api/v1/chat/stream` with `{ message }` and `credentials: "include"`.
2. **SSE Stream Setup (`apps/api/routers/chat.py`):** `stream_chat_message` authenticates `ea_session`, starts `handle_chat_turn` in a worker thread, and streams live `status`, `tool_start`, and `tool_done` events over `text/event-stream`.
3. **Intent & Tool Loop (`apps/utils/assistant_chat.py`):**
   - Loads `AssistantRules` (timezone, sensitivity keywords, salutation/signature templates) and recent `chat_messages` + `email_refs`.
   - Calls `google-genai` (`generate_content`) with `_tool_declarations()` in a bounded loop (`_MAX_TOOL_TURNS = 5`).
   - Executes requested **Safe Read / Safe Prepare** tools via `_ChatToolbox`, feeds `function_response` parts back to Gemini, and persists the final assistant message and linked `approval_id` in `public.chat_messages`.
4. **Result Block Rendered (`apps/web/src/app/page.tsx`):**
   - **Live Progress:** Displays active tool-step spinners and completed checkmarks while streaming.
   - **Formatted Response:** `<FormattedMessage />` renders headings, bullet/numbered lists, bold, italic, and inline code cleanly.
   - **Tool Pills & Inline Approval Card:** Shows executed tool badges and, when a draft or calendar invite is staged, renders an inline **Staged Gmail Draft Preview** or **Staged Calendar Invite** card with **Approve & Send / Create Event**, **Approve Only**, and **Reject** buttons.
5. **Gated Execution (`apps/api/routers/approvals.py`):** Clicking approve + execute calls `POST /api/v1/approvals/{id}/approve` then `POST /api/v1/approvals/{id}/execute`, which verifies `assert_approval_gate` before calling Gmail `drafts.send` or Calendar `events.insert`.

---

## Agents Used

| Agent | Location | Responsibility |
| :--- | :--- | :--- |
| **Conversational Assistant Agent** | `apps/utils/assistant_chat.py` | Interprets natural-language chat queries via Gemini tool calling, routes to specialized sub-agents, runs Safe Read/Prepare tools, and formats responses. |
| **Calendar Clarification Agent** | `apps/utils/agents/calendar_clarifier.py` | Intercepts underspecified scheduling requests (missing title, duration, or optional purpose), asks clarifying questions before staging, and honors `"skip"` / `"leave it"` defaults. |
| **Email Drafting & Editorial Agent** | `apps/utils/agents/email_drafter.py` | Polishes and formats email drafts using predefined templates (`meeting_confirmation`, `follow_up`, `schedule_reply`, `general`) with principal salutation and signature. |
| **Email Triage Agent** | `apps/utils/triage.py` | Classifies synced Primary inbox emails as `ROUTINE` or `SENSITIVE` (with deterministic guardrail pre-checks) during manual sync or the 30s `GmailSyncPoller`. |

---

## Tools & Permissions

### Safe Read & Safe Prepare Tools (Exposed to Gemini)

| Tool | Description | Permissions Required |
| :--- | :--- | :--- |
| `list_emails` | Lists Primary inbox email subjects (supports `today_only` in principal timezone). | `gmail.readonly` |
| `read_email_summary` | Returns a redacted summary of a specific email, withholding content if `SENSITIVE`. | `gmail.readonly` |
| `stage_reply_draft` | Stages a templated Gmail draft reply (`salutation` + body + `signature`) into `approval_queue`. | `gmail.readonly`, `gmail.compose` |
| `stage_new_email_draft` | Stages a brand-new outgoing Gmail draft to a specified recipient into `approval_queue`. | `gmail.compose` |
| `get_daily_brief_summary` | Returns Daily Brief counts, escalations, pending drafts, and today's calendar events. | Session auth (`gmail.readonly`, optional `calendar.readonly`) |
| `get_reply_templates` | Returns configured `salutation`, `signature`, and named reply templates. | Session auth |
| `list_calendar_events` | Lists upcoming Google Calendar events for the requested date/window. | `calendar.readonly`, `calendar_read` rule |
| `check_calendar_availability` | Reads `events.list` + `freebusy.query` and suggests free slots if busy. | `calendar.readonly`, `calendar_read` rule |
| `stage_calendar_event` | Verifies clash-free availability and stages a `calendar_create_event` item in `approval_queue`. | `calendar.readonly`, `calendar.events`, `calendar_write` rule |
| `save_meeting_prep_note` | Saves a principal-only meeting prep note and optional reminder in `meeting_prep_notes`. | Session auth |

### Gated Commit Actions (Server-Only, Never Exposed to Gemini)

| Action | Description | Permissions & Gate |
| :--- | :--- | :--- |
| `gmail_send_draft` | Sends a staged Gmail draft via `gmail.users.drafts.send`. | `gmail.compose` + DB `approval_queue.status = 'approved'` & `approved_by = principal_id` |
| `calendar_create_event` | Inserts a staged event via `calendar.events.insert` (re-checks clashes first). | `calendar.events` + DB `approval_queue.status = 'approved'` & `approved_by = principal_id` |

---

## Guardrails

- **No Autonomous Sends or Bookings:** `gmail.users.messages.send`, `gmail.users.drafts.send`, and `calendar.events.insert` are never exposed to Gemini and are blocked with **`403 Forbidden`** by `assert_approval_gate` unless `approval_queue` has `status = 'approved'` and `approved_by = principal_id`.
- **Deterministic Sensitivity Escalation:** Payments, invoices, banking/wires, flights/hotels/travel, legal/NDAs/HR, credentials/OTPs, and custom `sensitivity_keywords` force `SENSITIVE` + `escalated` and block auto-drafting.
- **Clash-Free Scheduling:** `stage_calendar_event` and `execute_approved_item` run both `events.list` and `freebusy.query`, raising **`409 Conflict`** with suggested free slots on any overlap.
- **Confidentiality & Third-Party Isolation:** Sensitive email content is never included in external calendar invite descriptions or third-party summaries.
- **OAuth Least Privilege & Token Isolation:** Requests only `gmail.readonly`, `gmail.compose`, `calendar.readonly`, `calendar.events`, `openid`, `email`. Tokens are Fernet-encrypted in `private.oauth_connections` (unexposed to PostgREST/browser); the browser only receives an HTTP-only signed `ea_session` cookie.
- **Redacted Audit & Terminal Logging:** `ReadableLogFormatter` / `JsonLogFormatter` strip tokens, secrets, and email bodies while attaching `correlation_id`. Every triage, draft, approval, rejection, and commit writes an immutable row to `public.audit_logs`.
- **Multi-Tenant RLS Isolation:** All `public.*` tables enforce Postgres Row-Level Security via `app.current_principal_id`.

---

## Test Cases Used

All `56` tests run isolated with mocked Gmail, mocked Calendar, mocked Gemini, and `InMemoryStore` (`.venv/bin/python -m pytest -q`):

- **`tests/unit/test_guardrails.py`:** Deterministic `SENSITIVE` triggers (payment/invoice/wire, travel/flight/hotel, legal/NDA/HR, credentials/OTP, custom keywords), auto-draft blocking, log/text redaction, and `assert_approval_gate` `403`/`404` enforcement.
- **`tests/unit/test_crypto_auth_poller.py`:** Fernet encryption roundtrip, HMAC session/OAuth state signing & expiry, incremental `history.list` sync + 404 expired-cursor fallback, 404 deleted-draft skip, and single-flight per-principal locking.
- **`tests/unit/test_calendar_unit.py`:** `has_calendar_scopes` / `CalendarScopeError`, `events.list` + `freebusy.query` clash detection & suggested slots, confidential description blocking, `calendar_read`/`calendar_write` toggles, `403` gate + execute-time clash re-check, and prep notes isolation.
- **`tests/integration/test_approval_gate.py`:** Default no-auto-draft sync, opt-in draft staging without sending, `SENSITIVE` escalation blocking `create_draft`, `403` pre-approval execute block, `approve` → `execute` happy path, and cross-tenant isolation.
- **`tests/integration/test_chat_assistant.py`:** `"list top 5 todays email"` subject listing, templated `salutation` + `signature` draft staging, `SENSITIVE` escalation in chat, new email composition (`stage_new_email_draft`) without hijacking unrelated threads, and `/api/v1/chat/stream` SSE step events.
- **`tests/integration/test_calendar_integration.py`:** `/api/v1/calendar/*` endpoints (`403` missing scopes, `409` clash + free slots, `403` unapproved execute → `approve` → `execute` with Google Meet + `sendUpdates="all"`), prep notes CRUD/404, chat Calendar tools, and Daily Brief `todays_events`.
- **`tests/unit/test_specialized_agents.py`:** `CalendarClarifierAgent` missing-field elicitation, `"skip"` / `"leave it"` default handling, natural-language durations (`"an hour"`), and `EmailDraftingAgent` `meeting_confirmation` template formatting.
- **`tests/contract/test_api_contracts.py`:** OpenAPI Phase 1 + Phase 2 endpoint coverage, `401` unauthenticated protection, and zero OAuth token leakage across all API responses.
