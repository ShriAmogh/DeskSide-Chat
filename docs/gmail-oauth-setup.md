# Gmail & Google Calendar OAuth 2.0 Setup Guide

This project uses Google OAuth 2.0 Authorization Code flow with combined least-privilege Gmail and Google Calendar scopes.

## 1. Google Cloud Console Project
1. Open [Google Cloud Console](https://console.cloud.google.com/) and select or create a project.
2. Enable both APIs under **APIs & Services -> Library**:
   - **Gmail API**
   - **Google Calendar API**

## 2. Configure OAuth Consent Screen
1. Go to `APIs & Services` -> `OAuth consent screen`.
2. Choose **External** (or **Internal** if using a Google Workspace organization).
3. Fill in the app name (e.g. `Executive Assistant Agent`) and support/developer contact email.
4. Add the following least-privilege Phase 1 + Phase 2 scopes:
   - `openid`
   - `https://www.googleapis.com/auth/userinfo.email`
   - `https://www.googleapis.com/auth/gmail.readonly`
   - `https://www.googleapis.com/auth/gmail.compose`
   - `https://www.googleapis.com/auth/calendar.readonly`
   - `https://www.googleapis.com/auth/calendar.events`
   > **Guardrail note:** Do **not** request `https://mail.google.com/` (full mailbox deletion access). `gmail.compose` and `calendar.events` are only invoked after explicit principal approval in the Approval Inbox.
5. While in **Testing** publishing status, add your founder/principal Google account(s) under **Test users**.

## 3. Create OAuth 2.0 Client Credentials
1. Go to `APIs & Services` -> `Credentials` -> `Create Credentials` -> `OAuth client ID`.
2. Application type: **Web application**.
3. Authorized JavaScript origins:
   - `http://localhost:3000`
   - `http://localhost:8000`
4. Authorized redirect URIs:
   - `http://localhost:8000/api/v1/auth/google/callback`
5. Copy the **Client ID** and **Client Secret**.

## 4. Configure Local Environment Variables
Copy `.env.example` to `.env` (never commit `.env` or secret JSON files) and fill in:
```env
GOOGLE_CLIENT_ID=<your-client-id>
GOOGLE_CLIENT_SECRET=<your-client-secret>
GOOGLE_REDIRECT_URI=http://localhost:8000/api/v1/auth/google/callback
GOOGLE_OAUTH_SCOPES="https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose https://www.googleapis.com/auth/calendar.readonly https://www.googleapis.com/auth/calendar.events openid email"
FRONTEND_URL=http://localhost:3000
NEXT_PUBLIC_API_URL=http://localhost:8000
```

Generate local encryption and session keys:
```bash
python3 -c "import secrets; print('APP_SESSION_SECRET=' + secrets.token_urlsafe(32))"
.venv/bin/python -c "from cryptography.fernet import Fernet; print('TOKEN_ENCRYPTION_KEY=' + Fernet.generate_key().decode())"
```

## 5. Re-Consenting Existing Users (Phase 1 -> Phase 2)
If a principal already authenticated during Phase 1 (before Calendar scopes were added), their stored `private.oauth_connections.scopes` will only contain Gmail scopes. Calendar endpoints will return `403` (`CalendarScopeError`) prompting them to **Sign out** (or **Disconnect Google**) in Rules & Settings and **Sign in with Google** again to grant `calendar.readonly` and `calendar.events`.

## 6. Verify Connection
1. Apply database migrations:
   ```bash
   .venv/bin/python scripts/apply_migration.py
   ```
2. Start the backend (`uvicorn` on port `8000`) and frontend (`next` on port `3000`):
   ```bash
   ./scripts/dev.sh
   ```
3. Visit `http://localhost:3000` and click **Sign in with Google**. After consenting, you will be redirected back to the Approval Inbox with an HTTP-only `ea_session` cookie and encrypted tokens stored in `private.oauth_connections`.
