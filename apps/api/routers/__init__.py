"""FastAPI router exports."""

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

__all__ = [
    "approvals",
    "audit",
    "auth",
    "brief",
    "calendar",
    "chat",
    "gmail",
    "health",
    "rules",
]
