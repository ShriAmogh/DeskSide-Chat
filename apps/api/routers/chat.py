"""Conversational Executive DeskSide Chat router."""

from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from apps.api.deps import (
    get_app_settings,
    get_calendar_client_override,
    get_current_principal,
    get_gemini_client_override,
    get_gmail_client_override,
    get_store,
)
from apps.api.routers.approvals import enrich_approval_item
from apps.api.schemas import (
    ApprovalItemResponse,
    ChatClearResponse,
    ChatHistoryResponse,
    ChatMessageRequest,
    ChatTurnApiResponse,
)
from apps.utils.assistant_chat import handle_chat_turn
from apps.utils.calendar_client import CalendarClientProtocol
from apps.utils.config import Settings
from apps.utils.db import EAStore
from apps.utils.gmail_client import GmailClientProtocol
from apps.utils.logging import get_logger
from apps.utils.redaction import redact_sensitive_text
from apps.utils.schemas import Principal

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


@router.get("/messages", response_model=ChatHistoryResponse)
def list_chat_history(
    limit: int = Query(default=50, ge=1, le=200),
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> ChatHistoryResponse:
    """Return persisted chat history and linked approval items for the current principal."""
    messages = store.list_chat_messages(principal_id=current_principal.id, limit=limit)
    approvals: dict[int, ApprovalItemResponse] = {}
    for msg in messages:
        if msg.approval_id is not None and msg.approval_id not in approvals:
            item = store.get_approval_item(current_principal.id, msg.approval_id)
            if item is not None:
                approvals[msg.approval_id] = enrich_approval_item(
                    store, current_principal.id, item
                )
    return ChatHistoryResponse(messages=messages, approvals=approvals)


@router.post("/message", response_model=ChatTurnApiResponse)
def send_chat_message(
    payload: ChatMessageRequest,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    gmail_client: GmailClientProtocol | None = Depends(get_gmail_client_override),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
    gemini_client: Any | None = Depends(get_gemini_client_override),
) -> ChatTurnApiResponse:
    """Process one user query via Gemini tool calling and ea-guardrails."""
    text = payload.message.strip()
    if not text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message cannot be empty",
        )
    try:
        turn = handle_chat_turn(
            store=store,
            principal_id=current_principal.id,
            user_message=text,
            gmail_client=gmail_client,
            calendar_client=calendar_client,
            gemini_client=gemini_client,
            settings=settings,
        )
        enriched_approval = (
            enrich_approval_item(store, current_principal.id, turn.approval_item)
            if turn.approval_item is not None
            else None
        )
        return ChatTurnApiResponse(
            user_message=turn.user_message,
            assistant_message=turn.assistant_message,
            approval_item=enriched_approval,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        logger.error(
            "DeskSide Chat runtime error",
            extra={"error": redact_sensitive_text(str(exc), max_length=200)},
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Assistant AI service unavailable; please retry.",
        ) from exc


@router.post("/stream")
async def stream_chat_message(
    payload: ChatMessageRequest,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
    settings: Settings = Depends(get_app_settings),
    gmail_client: GmailClientProtocol | None = Depends(get_gmail_client_override),
    calendar_client: CalendarClientProtocol | None = Depends(
        get_calendar_client_override
    ),
    gemini_client: Any | None = Depends(get_gemini_client_override),
) -> StreamingResponse:
    """Stream live step-by-step tool progress via SSE and emit the final ChatTurnApiResponse."""
    text = payload.message.strip()
    if not text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Message cannot be empty",
        )

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def _emit_threadsafe(event: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, event)

    async def _run_turn() -> None:
        try:
            turn = await asyncio.to_thread(
                handle_chat_turn,
                store=store,
                principal_id=current_principal.id,
                user_message=text,
                gmail_client=gmail_client,
                calendar_client=calendar_client,
                gemini_client=gemini_client,
                settings=settings,
                on_event=_emit_threadsafe,
            )
            enriched_approval = (
                enrich_approval_item(store, current_principal.id, turn.approval_item)
                if turn.approval_item is not None
                else None
            )
            api_resp = ChatTurnApiResponse(
                user_message=turn.user_message,
                assistant_message=turn.assistant_message,
                approval_item=enriched_approval,
            )
            await queue.put({"type": "done", "data": api_resp.model_dump(mode="json")})
        except ValueError as exc:
            await queue.put({"type": "error", "detail": str(exc)})
        except Exception as exc:
            logger.error(
                "DeskSide Chat stream error",
                extra={"error": redact_sensitive_text(str(exc), max_length=200)},
            )
            await queue.put(
                {"type": "error", "detail": "DeskSide Chat service unavailable; please retry."}
            )
        finally:
            await queue.put(None)

    async def _event_generator() -> AsyncIterator[str]:
        task = asyncio.create_task(_run_turn())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.delete("/messages", response_model=ChatClearResponse)
def clear_chat_history(
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> ChatClearResponse:
    """Clear chat history for the authenticated principal."""
    deleted = store.clear_chat_messages(current_principal.id)
    return ChatClearResponse(deleted=deleted)
