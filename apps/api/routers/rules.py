"""Assistant Rules & Settings router."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from apps.api.deps import get_current_principal, get_store
from apps.utils.db import EAStore
from apps.utils.rules_service import get_rules, update_rules
from apps.utils.schemas import AssistantRules, AssistantRulesUpdate, Principal

router = APIRouter(prefix="/api/v1/rules", tags=["rules"])


@router.get("", response_model=AssistantRules)
def read_rules(
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> AssistantRules:
    """Return assistant_rules for current principal."""
    return get_rules(store=store, principal_id=current_principal.id)


@router.put("", response_model=AssistantRules)
def save_rules(
    payload: AssistantRulesUpdate,
    current_principal: Principal = Depends(get_current_principal),
    store: EAStore = Depends(get_store),
) -> AssistantRules:
    """Update assistant_rules for current principal."""
    return update_rules(
        store=store,
        principal_id=current_principal.id,
        update=payload,
    )
