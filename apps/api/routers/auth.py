"""Google OAuth 2.0 + HTTP-only session cookie authentication router."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse

from apps.api.deps import get_app_settings, get_current_principal, get_store
from apps.api.schemas import (
    AuthMeResponse,
    GoogleAuthStartResponse,
    GoogleDisconnectResponse,
    LogoutResponse,
)
from apps.utils.audit_service import record_audit_log
from apps.utils.auth import (
    AuthError,
    clear_oauth_state_cookie,
    clear_session_cookie,
    generate_oauth_state_nonce,
    generate_pkce_pair,
    set_oauth_state_cookie,
    set_session_cookie,
    sign_oauth_state,
    sign_session_token,
    verify_oauth_state,
)
from apps.utils.config import Settings
from apps.utils.crypto import TokenCipher
from apps.utils.db import EAStore
from apps.utils.google_oauth import (
    GoogleOAuthError,
    build_google_auth_url,
    exchange_code_for_tokens,
    has_calendar_scopes,
    store_google_oauth_connection,
)
from apps.utils.logging import get_logger
from apps.utils.schemas import Principal

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.get("/google/start", response_model=GoogleAuthStartResponse)
def google_oauth_start(
    redirect: bool = Query(default=False),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Start Google OAuth 2.0 PKCE flow and set transient signed state cookie."""
    code_verifier, code_challenge = generate_pkce_pair()
    state_nonce = generate_oauth_state_nonce()
    signed_state = sign_oauth_state(
        state_nonce=state_nonce,
        code_verifier=code_verifier,
        secret=settings.app_session_secret,
    )
    auth_url = build_google_auth_url(
        state=state_nonce,
        code_challenge=code_challenge,
        settings=settings,
    )

    if redirect:
        response: Response = RedirectResponse(
            url=auth_url, status_code=status.HTTP_302_FOUND
        )
    else:
        response = JSONResponse(content={"auth_url": auth_url})

    set_oauth_state_cookie(response, signed_state, settings=settings)
    return response


@router.get("/google/callback")
def google_oauth_callback(
    request: Request,
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Handle Google OAuth callback, encrypt/store tokens, and issue ea_session cookie."""
    frontend_home = f"{settings.frontend_url.rstrip('/')}/"
    if error:
        err_response = RedirectResponse(
            url=f"{frontend_home}?auth_error={quote(error)}",
            status_code=status.HTTP_302_FOUND,
        )
        clear_oauth_state_cookie(err_response, settings=settings)
        return err_response

    if not code or not state:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing OAuth code or state parameter",
        )

    state_cookie = request.cookies.get(settings.oauth_state_cookie_name)
    try:
        code_verifier = verify_oauth_state(
            state_cookie_value=state_cookie or "",
            returned_state=state,
            secret=settings.app_session_secret,
        )
    except AuthError as exc:
        logger.warning("Google OAuth state verification failed", extra={"reason": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    try:
        tokens = exchange_code_for_tokens(
            code=code,
            code_verifier=code_verifier,
            settings=settings,
        )
    except GoogleOAuthError as exc:
        logger.error("Google OAuth token exchange error", extra={"reason": str(exc)})
        raise

    try:
        principal = store.upsert_principal(
            email=tokens.google_email,
            display_name=tokens.display_name,
        )
        store.get_or_create_rules(principal.id)

        cipher = TokenCipher(key=settings.token_encryption_key or None)
        conn_public = store_google_oauth_connection(
            store=store,
            principal_id=principal.id,
            tokens=tokens,
            cipher=cipher,
        )
    except Exception as exc:
        logger.exception(
            "Google OAuth callback persistence failed",
            extra={"error_type": type(exc).__name__},
        )
        raise
    record_audit_log(
        store=store,
        principal_id=principal.id,
        action_type="google_oauth_connected",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary={"scopes": conn_public.scopes},
    )

    session_token = sign_session_token(
        principal_id=principal.id,
        email=principal.email,
        secret=settings.app_session_secret,
        ttl_seconds=settings.session_ttl_seconds,
    )
    response = RedirectResponse(url=frontend_home, status_code=status.HTTP_302_FOUND)
    clear_oauth_state_cookie(response, settings=settings)
    set_session_cookie(response, session_token, settings=settings)
    return response


@router.get("/me", response_model=AuthMeResponse)
def get_me(
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> AuthMeResponse:
    """Return authenticated principal profile and safe Gmail/Calendar connection metadata."""
    conn = store.get_oauth_connection(current_principal.id, "google")
    can_read_calendar_scope = (
        has_calendar_scopes(conn.scopes)[0] if conn is not None else False
    )
    return AuthMeResponse(
        principal_id=current_principal.id,
        email=current_principal.email,
        display_name=current_principal.display_name,
        google_connected=conn is not None,
        calendar_connected=can_read_calendar_scope,
        scopes=list(conn.scopes) if conn is not None else [],
    )


@router.post("/logout", response_model=LogoutResponse)
def logout(
    response: Response,
    settings: Settings = Depends(get_app_settings),
) -> LogoutResponse:
    """Clear the HTTP-only `ea_session` cookie."""
    clear_session_cookie(response, settings=settings)
    return LogoutResponse()


@router.delete("/google", response_model=GoogleDisconnectResponse)
def disconnect_google(
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> GoogleDisconnectResponse:
    """Disconnect Google OAuth tokens for the authenticated principal."""
    deleted = store.delete_oauth_connection(current_principal.id, "google")
    record_audit_log(
        store=store,
        principal_id=current_principal.id,
        action_type="google_oauth_disconnected",
        sensitivity_level="SYSTEM",
        approval_status="completed",
        payload_summary={"disconnected": deleted},
    )
    return GoogleDisconnectResponse(status="disconnected", google_connected=False)
