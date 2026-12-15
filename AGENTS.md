# AGENTS.md

## Mission & Scope
Text-based Executive Assistant Agent for a founder/director using Next.js, Tailwind, FastAPI, Supabase Postgres, Gemini, and Google OAuth 2.0 (Gmail + Calendar). No voice/STT/TTS/calling unless requested.

## Stack & Env
- Frontend: `apps/web` (Next.js + Tailwind)
- Backend: `apps/api` (FastAPI, Python `.venv` + `pip`, `pytest`)
- DB & AI: Supabase Postgres (`DATABASE_URL` in `.env`) + Gemini
- Tests: `tests/{unit,integration,contract}` (`pytest` via `.venv`) — never hit real accounts or send real emails/invites in tests.

## Non-Negotiable Guardrails
- Never send emails, accept commitments, or book payments/travel without explicit human approval; stage drafts/actions for review.
- Never log raw tokens, secrets, PII, or full email bodies; attach correlation IDs and redact sensitive fields.
- Isolate data per user/tenant; never expose OAuth secrets/refresh tokens to the browser.
- Use `pip` + `.venv` only (`pyproject.toml` synced with `requirements.txt`; run `pip check` after dep changes).

## Skills & Layout
Read matching `.agents/skills/<name>/SKILL.md` before touching that domain:
- `ea-guardrails` (approval gates, triage, audit rules)
- `gws-gmail` & `gws-calendar` (Gmail & Calendar API patterns)
- `supabase` & `supabase-postgres-best-practices` (DB, schema, RLS, queries)

Keep code in `apps/`, tests in `tests/`, docs in `docs/`, scripts in `scripts/`. Never commit `.env`, `.venv`, logs, or secrets.

## Workflow & Sign-Off
- For ambiguous architectural choices, state the issue, give 4 options with trade-offs + 1 recommended default, and ask before implementing.
- Make focused changes, update tests/docs, run `.venv/bin/python -m pytest -q`, and end completion reports with: `🚀 [Codebase Ready]`