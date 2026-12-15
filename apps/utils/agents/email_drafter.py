"""Email Drafting & Editorial Agent using predefined templates and Gemini polishing."""

from __future__ import annotations

import re
from typing import Any

from google.genai import types
from pydantic import BaseModel

from apps.utils.db import DEFAULT_REPLY_TEMPLATES
from apps.utils.logging import get_logger
from apps.utils.schemas import AssistantRules

logger = get_logger(__name__)

_CONFIRM_RE = re.compile(
    r"\b(confirm|confirmation)\b.*\b(meeting|call|appointment|schedule|scheduled|\d{1,2}(?::\d{2})?\s*(?:am|pm))\b",
    re.IGNORECASE,
)
_FOLLOWUP_RE = re.compile(r"\b(follow[- ]?up|checking in|status update)\b", re.IGNORECASE)
_TIME_EXTRACT_RE = re.compile(
    r"(\b\d{1,2}(?:[:\s]\d{2})?\s*(?:am|pm)\b(?:\s+today|\s+tomorrow)?|\btoday at \d{1,2}(?:[:\s]\d{2})?\s*(?:am|pm)?\b|\btomorrow at \d{1,2}(?:[:\s]\d{2})?\s*(?:am|pm)?\b)",
    re.IGNORECASE,
)


class EmailDraftAgentResult(BaseModel):
    template_key: str
    subject: str
    polished_body: str


def _select_template_key(raw_body: str, subject: str, requested_template: str = "") -> str:
    if requested_template and requested_template in DEFAULT_REPLY_TEMPLATES:
        return requested_template
    combined = f"{subject} {raw_body}"
    if _CONFIRM_RE.search(combined):
        return "meeting_confirmation"
    if _FOLLOWUP_RE.search(combined):
        return "follow_up"
    return "general"


def _strip_wrapping_salutation_signature(text: str) -> str:
    lines = [line.rstrip() for line in text.strip().splitlines()]
    while lines and re.match(r"^(hi|hello|dear)\b", lines[0].strip(), re.IGNORECASE):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    # Remove trailing sign-off if Gemini accidentally included one
    for idx in range(len(lines) - 1, -1, -1):
        if re.match(r"^(best regards|regards|sincerely|thanks|thank you)[,]?$", lines[idx].strip(), re.IGNORECASE):
            lines = lines[:idx]
            break
    return "\n".join(lines).strip()


def _fallback_template_body(
    *,
    template_key: str,
    raw_body: str,
    subject: str,
    templates: dict[str, str],
) -> str:
    tpl = str(templates.get(template_key) or "").strip()
    if template_key == "meeting_confirmation" and tpl:
        match = _TIME_EXTRACT_RE.search(f"{raw_body} {subject}")
        if not match:
            return raw_body.strip()
        meeting_time = match.group(1).strip()
        # Normalize "3 30pm" / "3:30pm" -> "3:30 PM"
        meeting_time = re.sub(r"\b(\d{1,2})\s+(\d{2})\s*(am|pm)\b", r"\1:\2 \3", meeting_time, flags=re.IGNORECASE)
        meeting_time = re.sub(r"\b(am|pm)\b", lambda m: m.group(1).upper(), meeting_time, flags=re.IGNORECASE)
        if "today" not in meeting_time.lower() and "today" in f"{raw_body} {subject}".lower():
            meeting_time = f"{meeting_time} today"
        return tpl.format(meeting_time=meeting_time)
    if template_key == "follow_up" and tpl:
        topic = subject.strip() or raw_body.strip() or "our previous discussion"
        return tpl.format(topic=topic)
    return raw_body.strip()


def draft_and_polish_email(
    *,
    raw_body: str,
    subject: str,
    recipient_email: str,
    rules: AssistantRules,
    template_name: str = "",
    gemini_client: Any | None = None,
    gemini_model: str = "gemini-2.5-flash",
) -> EmailDraftAgentResult:
    """Edit and polish an email body using the principal's predefined templates."""
    templates = {**DEFAULT_REPLY_TEMPLATES, **(rules.reply_templates or {})}
    template_key = _select_template_key(raw_body, subject, template_name)
    template_hint = str(templates.get(template_key) or "")

    polished = ""
    if gemini_client is not None:
        prompt = (
            "You are an Executive Email Editorial Agent.\n"
            "Rewrite and polish the user's draft/instruction into a crisp, polite, grammatically correct email body.\n"
            "Rules:\n"
            "- Follow the structure and tone of the selected predefined template below.\n"
            "- Preserve all factual details (times, dates, topics, recipients).\n"
            "- Output ONLY the body paragraphs (NO salutation like 'Hi ...,' and NO signature like 'Best regards, ...').\n\n"
            f"Recipient: {recipient_email}\n"
            f"Subject: {subject}\n"
            f"Selected Template ({template_key}): {template_hint}\n"
            f"User Draft/Instruction: {raw_body}\n"
        )
        try:
            resp = gemini_client.models.generate_content(
                model=gemini_model,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.2),
            )
            candidate_text = getattr(resp, "text", None) or ""
            cleaned = _strip_wrapping_salutation_signature(candidate_text)
            if cleaned:
                polished = cleaned
        except Exception as exc:
            logger.warning("EmailDraftingAgent Gemini polish failed, using template fallback: %s", exc)

    if not polished:
        polished = _fallback_template_body(
            template_key=template_key,
            raw_body=raw_body,
            subject=subject,
            templates=templates,
        )

    return EmailDraftAgentResult(
        template_key=template_key,
        subject=subject.strip() or "Message from Executive Office",
        polished_body=polished,
    )
