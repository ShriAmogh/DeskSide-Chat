"""Calendar Clarification Agent for underspecified scheduling requests."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

_GENERIC_TITLES = {
    "",
    "event",
    "meeting",
    "calendar event",
    "scheduled meeting",
    "scheduled event",
    "appointment",
    "call",
    "sync",
    "new event",
    "new meeting",
}

_SKIP_PATTERNS = re.compile(
    r"\b(skip|leave it|leave without|leave blank|no purpose|no title|default|defaults|just book|just schedule|doesn'?t matter|anything is fine|up to you)\b",
    re.IGNORECASE,
)

_DURATION_PATTERNS = re.compile(
    r"\b(?:(?:\d+|an?|one|two|three|four|five|six|half|quarter)\s*(?:min|mins|minute|minutes|hr|hrs|hour|hours|h|m)\b|half\s+an?\s+hour|quarter\s+(?:of\s+an\s+)?hour|(?:to|-|–)\s*\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\b",
    re.IGNORECASE,
)


class CalendarClarificationResult(BaseModel):
    needs_clarification: bool = False
    missing_fields: list[str] = Field(default_factory=list)
    clarification_question: str = ""
    resolved_summary: str = "Meeting"
    resolved_duration_minutes: int = 30
    resolved_purpose: str | None = None
    user_opted_skip: bool = False


def _has_explicit_duration(user_texts: list[str], start_dt: datetime | None, end_dt: datetime | None) -> bool:
    combined = " ".join(user_texts)
    if _DURATION_PATTERNS.search(combined):
        return True
    if start_dt is not None and end_dt is not None:
        diff_mins = int((end_dt - start_dt).total_seconds() // 60)
        # If the model picked a non-standard duration (not 15/30/60), it likely came from user input.
        if diff_mins not in (0, 15, 30, 60):
            return True
    return False


def _has_explicit_title(summary: str, user_texts: list[str]) -> bool:
    cleaned = summary.strip()
    if cleaned.lower() not in _GENERIC_TITLES:
        return True
    # Even if generic, check if user explicitly wrote "title: ..." or "called ..."
    combined = " ".join(user_texts)
    return bool(re.search(r"\b(title|name|called|subject)\s*[:=]\s*\S+", combined, re.IGNORECASE))


def evaluate_calendar_request(
    *,
    user_message: str,
    recent_user_messages: list[str] | None = None,
    summary: str = "",
    start_dt: datetime | None = None,
    end_dt: datetime | None = None,
    description: str | None = None,
    default_duration_minutes: int = 30,
) -> CalendarClarificationResult:
    """Determine if a scheduling request needs clarification before staging.

    If the user explicitly says to skip/leave defaults, proceeds immediately with
    sensible defaults. Otherwise, asks only for missing required parameters
    (title/name, duration) and notes purpose is optional.
    """
    all_user_texts = [*(recent_user_messages or []), user_message]
    latest_skip = bool(_SKIP_PATTERNS.search(user_message))
    any_skip = latest_skip or any(_SKIP_PATTERNS.search(t) for t in all_user_texts)

    diff_mins = default_duration_minutes
    if start_dt is not None and end_dt is not None:
        computed = int((end_dt - start_dt).total_seconds() // 60)
        if computed > 0:
            diff_mins = computed

    has_title = _has_explicit_title(summary, all_user_texts)
    has_duration = _has_explicit_duration(all_user_texts, start_dt, end_dt)
    has_purpose = bool(description and description.strip())

    if any_skip:
        return CalendarClarificationResult(
            needs_clarification=False,
            missing_fields=[],
            clarification_question="",
            resolved_summary=summary.strip() if summary.strip() else "Meeting",
            resolved_duration_minutes=diff_mins if has_duration else default_duration_minutes,
            resolved_purpose=description.strip() if has_purpose else None,
            user_opted_skip=True,
        )

    missing: list[str] = []
    if not has_title:
        missing.append("title")
    if not has_duration:
        missing.append("duration")

    if not missing:
        return CalendarClarificationResult(
            needs_clarification=False,
            missing_fields=[],
            clarification_question="",
            resolved_summary=summary.strip(),
            resolved_duration_minutes=diff_mins,
            resolved_purpose=description.strip() if has_purpose else None,
            user_opted_skip=False,
        )

    prompts: list[str] = []
    if "title" in missing:
        prompts.append("1. **Event Title / Name** (what should I call it?)")
    if "duration" in missing:
        prompts.append("2. **Duration** (how long should it be, e.g. 30 mins or 1 hour?)")
    if not has_purpose:
        prompts.append("3. **Purpose / Agenda** *(optional)*")

    question = (
        "Before I stage this calendar event, could you clarify:\n\n"
        + "\n".join(prompts)
        + "\n\n*(You can also say **\"skip\"** or **\"leave it\"** to use defaults: **Meeting**, **30 mins**, no purpose.)*"
    )

    return CalendarClarificationResult(
        needs_clarification=True,
        missing_fields=missing,
        clarification_question=question,
        resolved_summary=summary.strip() or "Meeting",
        resolved_duration_minutes=diff_mins,
        resolved_purpose=description.strip() if has_purpose else None,
        user_opted_skip=False,
    )
