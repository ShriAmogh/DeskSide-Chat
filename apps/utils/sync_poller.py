"""Configurable background asyncio poller for single-flight Gmail inbox synchronization."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import UUID

from apps.utils.config import Settings, get_settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClientProtocol
from apps.utils.logging import get_logger, reset_correlation_id, set_correlation_id
from apps.utils.redaction import redact_sensitive_text
from apps.utils.sync_service import sync_principal

logger = get_logger(__name__)


class GmailSyncPoller:
    """Periodic asyncio background poller with clean start()/stop() lifecycle."""

    def __init__(
        self,
        store: EAStore,
        interval_seconds: int | None = None,
        settings: Settings | None = None,
        gmail_client_factory: Callable[[UUID], GmailClientProtocol] | None = None,
        gemini_client: Any | None = None,
    ) -> None:
        self._store = store
        self._settings = settings or get_settings()
        self._interval_seconds = (
            interval_seconds
            if interval_seconds is not None
            else self._settings.gmail_poll_interval_seconds
        )
        self._gmail_client_factory = gmail_client_factory
        self._gemini_client = gemini_client
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self.last_run_at: datetime | None = None
        self.last_error: str | None = None

    @property
    def interval_seconds(self) -> int:
        return self._interval_seconds

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        """Start background polling task if not already running."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="gmail-sync-poller")
        logger.info(
            "Started Gmail background sync poller",
            extra={"interval_seconds": self._interval_seconds},
        )

    async def stop(self) -> None:
        """Signal the poller to stop and wait for clean task shutdown."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        logger.info("Stopped Gmail background sync poller")

    async def poll_once(self) -> None:
        """Run one full polling pass across all connected principals."""
        self.last_run_at = datetime.now(timezone.utc)
        try:
            principal_ids = await asyncio.to_thread(
                self._store.list_connected_principal_ids, "google"
            )
        except Exception as exc:
            self.last_error = redact_sensitive_text(str(exc), max_length=200)
            logger.error(
                "Background poll failed while listing connected principals",
                extra={"error": self.last_error},
            )
            return

        for pid in principal_ids:
            cid = uuid.uuid4()
            token = set_correlation_id(cid)
            try:
                gmail_client = (
                    self._gmail_client_factory(pid)
                    if self._gmail_client_factory is not None
                    else None
                )
                await sync_principal(
                    store=self._store,
                    principal_id=pid,
                    gmail_client=gmail_client,
                    gemini_client=self._gemini_client,
                    settings=self._settings,
                    correlation_id=cid,
                )
                self.last_error = None
            except Exception as exc:
                self.last_error = redact_sensitive_text(str(exc), max_length=200)
                logger.error(
                    "Background poll failed for principal",
                    extra={"principal_id": str(pid), "error": self.last_error},
                )
            finally:
                reset_correlation_id(token)

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(), timeout=float(self._interval_seconds)
                )
            except asyncio.TimeoutError:
                continue
