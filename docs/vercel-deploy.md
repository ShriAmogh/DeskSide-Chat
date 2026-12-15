# Deploying DeskSide Monorepo to Vercel

This repository deploys `apps/web` (Next.js) and `apps/api` (FastAPI + `apps/utils`) as a unified single-origin project using **Vercel Services** in [`vercel.json`](../vercel.json).

## 1. Vercel Project Setup
1. Import `ShriAmogh/DeskSide-Chat` in Vercel.
2. Keep the **Root Directory** as `.` (repo root) so `vercel.json` orchestrates both `frontend` (`apps/web/`) and `backend` (`apps/api/main.py` with `apps/utils/` and `requirements.txt`).

## 2. Required Environment Variables in Vercel
Set these in **Vercel Project → Settings → Environment Variables** (Production & Preview):

- `DATABASE_URL` — Supabase **Supavisor Pooler** URI (`*.pooler.supabase.com:5432` or `:6543`, IPv4-compatible)
- `GEMINI_KEY` — Gemini API key
- `GOOGLE_CLIENT_ID` — Google OAuth Client ID
- `GOOGLE_CLIENT_SECRET` — Google OAuth Client Secret
- `GOOGLE_REDIRECT_URI` — `https://<your-vercel-domain>/api/v1/auth/google/callback`
- `GOOGLE_OAUTH_SCOPES` — `https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose https://www.googleapis.com/auth/calendar.readonly https://www.googleapis.com/auth/calendar.events openid email`
- `FRONTEND_URL` — `https://<your-vercel-domain>`
- `TOKEN_ENCRYPTION_KEY` — 32-byte Fernet key (or passphrase)
- `APP_SESSION_SECRET` — Random high-entropy signing secret
- `ENABLE_BACKGROUND_POLLER` — `false` (serverless functions are request-scoped)
- `COOKIE_SECURE` — `true` (HTTPS)

## 3. Google Cloud Console
Add `https://<your-vercel-domain>/api/v1/auth/google/callback` under **APIs & Services → Credentials → OAuth 2.0 Client → Authorized redirect URIs**.
