"""Structured JSON and readable logging with correlation ID propagation and redaction."""

from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any

from apps.utils.redaction import redact_mapping, redact_sensitive_text

correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "thread",
        "threadName",
        "taskName",
    }
)


def get_correlation_id() -> str:
    """Return active correlation_id or generate a fresh UUID4 string."""
    cid = correlation_id_var.get()
    if not cid:
        cid = str(uuid.uuid4())
        correlation_id_var.set(cid)
    return cid


def set_correlation_id(correlation_id: str | uuid.UUID | None) -> Token[str | None]:
    """Bind correlation_id into the current execution context."""
    value = str(correlation_id) if correlation_id is not None else str(uuid.uuid4())
    return correlation_id_var.set(value)


def reset_correlation_id(token: Token[str | None]) -> None:
    """Restore previous correlation_id context token."""
    correlation_id_var.reset(token)


def _extract_safe_extra(record: logging.LogRecord) -> dict[str, Any]:
    extra_fields: dict[str, Any] = {}
    for key, val in record.__dict__.items():
        if key not in _STANDARD_RECORD_ATTRS and key != "correlation_id":
            extra_fields[key] = val
    return redact_mapping(extra_fields) if extra_fields else {}


class JsonLogFormatter(logging.Formatter):
    """Formats LogRecord as single-line JSON with correlation_id and redacted fields."""

    def format(self, record: logging.LogRecord) -> str:
        raw_message = record.getMessage()
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "correlation_id": getattr(record, "correlation_id", None)
            or correlation_id_var.get()
            or "",
            "message": redact_sensitive_text(raw_message, max_length=500),
        }

        safe_extra = _extract_safe_extra(record)
        if safe_extra:
            payload["extra"] = safe_extra

        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            payload["exception"] = redact_sensitive_text(exc_text, max_length=1000)

        return json.dumps(payload, default=str)


class ReadableLogFormatter(logging.Formatter):
    """Human-readable multi-line console formatter with correlation_id and redaction."""

    def format(self, record: logging.LogRecord) -> str:
        cid = (
            getattr(record, "correlation_id", None)
            or correlation_id_var.get()
            or ""
        )
        cid_short = str(cid)[:8] if cid else "none"
        ts = datetime.now().strftime("%H:%M:%S")
        msg = redact_sensitive_text(record.getMessage(), max_length=500)
        safe_extra = _extract_safe_extra(record)

        lines = [
            f"[{ts}] {record.levelname:<8} | {record.name} | cid={cid_short}",
            f"  Message : {msg}",
        ]
        if safe_extra:
            details = ", ".join(f"{k}={v}" for k, v in safe_extra.items())
            lines.append(f"  Details : {details}")
        if record.exc_info:
            exc_text = redact_sensitive_text(
                self.formatException(record.exc_info), max_length=1000
            )
            lines.append(f"  Error   : {exc_text}")
        lines.append("─" * 78)
        return "\n".join(lines)


def _make_formatter(log_format: str | None = None) -> logging.Formatter:
    fmt = (log_format or os.getenv("LOG_FORMAT", "pretty")).strip().lower()
    if fmt == "json":
        return JsonLogFormatter()
    return ReadableLogFormatter()


def configure_logging(
    level: int | str = logging.INFO,
    log_format: str | None = None,
) -> None:
    """Configure root logger with ReadableLogFormatter (default) or JsonLogFormatter."""
    root = logging.getLogger()
    root.setLevel(level)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_make_formatter(log_format))
    root.handlers.clear()
    root.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """Get a named logger configured with formatting if no handlers exist."""
    logger = logging.getLogger(name)
    if not logging.getLogger().handlers and not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_make_formatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger
