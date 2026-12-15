"""FastAPI application factory, middleware, exception handlers, and lifespan."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

import psycopg
import psycopg_pool
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from apps.api.routers import (
    approvals,
    audit,
    auth,
    brief,
    calendar,
    chat,
    gmail,
    health,
    rules,
)
from apps.utils.auth import AuthError
from apps.utils.calendar_client import CalendarAPIError
from apps.utils.calendar_service import (
    CalendarClashError,
    CalendarPermissionError,
    PrepNoteNotFoundError,
)
from apps.utils.config import Settings, get_settings
from apps.utils.crypto import CryptoConfigError, TokenDecryptionError
from apps.utils.db import EAStore, InMemoryStore, PostgresStore
from apps.utils.gmail_client import GmailAPIError
from apps.utils.google_oauth import CalendarScopeError, GoogleOAuthError
from apps.utils.guardrails import (
    ApprovalGateError,
    ApprovalNotFoundError,
    GuardrailError,
)
from apps.utils.logging import (
    configure_logging,
    get_logger,
    reset_correlation_id,
    set_correlation_id,
)
from apps.utils.redaction import redact_sensitive_text
from apps.utils.sync_poller import GmailSyncPoller

logger = get_logger(__name__)


def _normalize_correlation_id(raw_header: str | None) -> str:
    if raw_header:
        try:
            return str(uuid.UUID(raw_header.strip()))
        except ValueError:
            pass
    return str(uuid.uuid4())


def _build_cors_origins(frontend_url: str) -> list[str]:
    base = frontend_url.rstrip("/")
    origins = [base]
    if base == "http://localhost:3000":
        origins.append("http://127.0.0.1:3000")
    elif base == "http://127.0.0.1:3000":
        origins.append("http://localhost:3000")
    return origins


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApprovalNotFoundError)
    async def handle_approval_not_found(
        _request: Request, exc: ApprovalNotFoundError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(ApprovalGateError)
    async def handle_approval_gate(
        _request: Request, exc: ApprovalGateError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc)},
        )

    @app.exception_handler(PrepNoteNotFoundError)
    async def handle_prep_note_not_found(
        _request: Request, exc: PrepNoteNotFoundError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(CalendarClashError)
    async def handle_calendar_clash(
        _request: Request, exc: CalendarClashError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=exc.to_detail_dict(),
        )

    @app.exception_handler(CalendarPermissionError)
    async def handle_calendar_permission(
        _request: Request, exc: CalendarPermissionError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc), "code": "calendar_permission_disabled"},
        )

    @app.exception_handler(GuardrailError)
    async def handle_guardrail_error(
        _request: Request, exc: GuardrailError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": redact_sensitive_text(str(exc), max_length=300)},
        )

    @app.exception_handler(AuthError)
    async def handle_auth_error(_request: Request, exc: AuthError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"detail": str(exc)},
        )

    @app.exception_handler(CalendarScopeError)
    async def handle_calendar_scope_error(
        _request: Request, exc: CalendarScopeError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"detail": str(exc), "code": "calendar_scope_missing"},
        )

    @app.exception_handler(GoogleOAuthError)
    async def handle_google_oauth_error(
        _request: Request, exc: GoogleOAuthError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": redact_sensitive_text(str(exc), max_length=300)},
        )

    @app.exception_handler(CalendarAPIError)
    async def handle_calendar_api_error(
        _request: Request, exc: CalendarAPIError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": redact_sensitive_text(str(exc), max_length=300)},
        )

    @app.exception_handler(GmailAPIError)
    async def handle_gmail_api_error(
        _request: Request, exc: GmailAPIError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": redact_sensitive_text(str(exc), max_length=300)},
        )

    @app.exception_handler(CryptoConfigError)
    @app.exception_handler(TokenDecryptionError)
    async def handle_crypto_error(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Token encryption configuration error"},
        )

    @app.exception_handler(psycopg_pool.PoolTimeout)
    @app.exception_handler(psycopg.Error)
    async def handle_database_error(_request: Request, exc: Exception) -> JSONResponse:
        err_name = type(exc).__name__
        is_missing_table = isinstance(exc, psycopg.errors.UndefinedTable)
        logger.error(
            "Database operation failed",
            extra={"error_type": err_name, "missing_table": is_missing_table},
        )
        detail = (
            "Database schema is not initialized; run scripts/apply_migration.py"
            if is_missing_table
            else "Database connection unavailable; verify DATABASE_URL uses an IPv4-reachable Supavisor pooler URI and migrations are applied"
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": detail},
        )


def create_app(
    *,
    store: EAStore | None = None,
    settings: Settings | None = None,
    enable_poller: bool | None = None,
) -> FastAPI:
    """Create and configure the Executive Assistant FastAPI application."""
    cfg = settings or get_settings()
    log_format = getattr(cfg, "log_format", None)
    if log_format is not None:
        try:
            configure_logging(log_format=log_format)
        except TypeError:
            configure_logging()
    else:
        configure_logging()

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        active_cfg = getattr(fastapi_app.state, "settings", None) or cfg
        fastapi_app.state.settings = active_cfg

        owns_store = False
        active_store: EAStore | None = getattr(fastapi_app.state, "store", None)
        if active_store is not None:
            active_store.open()
        elif store is not None:
            active_store = store
            active_store.open()
            fastapi_app.state.store = active_store
        elif active_cfg.database_url:
            active_store = PostgresStore(database_url=active_cfg.database_url)
            active_store.open()
            fastapi_app.state.store = active_store
            owns_store = True
        else:
            logger.warning(
                "DATABASE_URL is not configured; falling back to InMemoryStore"
            )
            active_store = InMemoryStore()
            active_store.open()
            fastapi_app.state.store = active_store
            owns_store = True

        poller_flag = (
            enable_poller
            if enable_poller is not None
            else getattr(
                fastapi_app.state,
                "enable_background_poller",
                active_cfg.enable_background_poller,
            )
        )
        poller = GmailSyncPoller(store=active_store, settings=active_cfg)
        fastapi_app.state.poller = poller
        fastapi_app.state.poller_enabled = bool(poller_flag)

        if poller_flag:
            poller.start()

        try:
            yield
        finally:
            if poller.is_running:
                await poller.stop()
            if owns_store:
                active_store.close()

    fastapi_app = FastAPI(
        title="Executive Assistant Agent API",
        version="0.1.0",
        lifespan=lifespan,
    )
    fastapi_app.state.settings = cfg
    if store is not None:
        fastapi_app.state.store = store
    if enable_poller is not None:
        fastapi_app.state.enable_background_poller = enable_poller

    @fastapi_app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        cid = _normalize_correlation_id(request.headers.get("X-Correlation-ID"))
        request.state.correlation_id = cid
        token = set_correlation_id(cid)
        try:
            response = await call_next(request)
        finally:
            reset_correlation_id(token)
        response.headers["X-Correlation-ID"] = cid
        return response

    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=_build_cors_origins(cfg.frontend_url),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-ID"],
    )

    _register_exception_handlers(fastapi_app)

    fastapi_app.include_router(health.router)
    fastapi_app.include_router(auth.router)
    fastapi_app.include_router(chat.router)
    fastapi_app.include_router(gmail.router)
    fastapi_app.include_router(calendar.router)
    fastapi_app.include_router(approvals.router)
    fastapi_app.include_router(brief.router)
    fastapi_app.include_router(rules.router)
    fastapi_app.include_router(audit.router)

    return fastapi_app


app = create_app()
