from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_db
from db.models.nudge import SubscriptionNudge
from models import NudgeConfigUpdate

router = APIRouter(tags=["nudges"])


def _model_to_card(nudge: SubscriptionNudge | None) -> dict | None:
    if nudge is None:
        return None
    return {
        "active":          nudge.is_active,
        "title":           nudge.title or "",
        "message":         nudge.message or "",
        "cta_text":        nudge.cta_label or "",
        "cta_action":      nudge.cta_action or "upgrade",
        "custom_url":      nudge.custom_url,
        "promote_plan_id": int(nudge.target_plan_id) if nudge.target_plan_id else None,
    }


async def _load_nudges(db: AsyncSession) -> dict[str, SubscriptionNudge]:
    result = await db.execute(
        select(SubscriptionNudge).where(SubscriptionNudge.nudge_type.in_(["cycle", "plan"]))
    )
    return {row.nudge_type: row for row in result.scalars().all()}


@router.get("/config")
async def get_nudge_config(db: AsyncSession = Depends(get_db)):
    nudge_map = await _load_nudges(db)
    return {
        "cycle_nudge": _model_to_card(nudge_map.get("cycle")),
        "plan_nudge":  _model_to_card(nudge_map.get("plan")),
    }


async def _upsert_nudge(db: AsyncSession, nudge_type: str, card) -> None:
    result = await db.execute(
        select(SubscriptionNudge).where(SubscriptionNudge.nudge_type == nudge_type)
    )
    nudge = result.scalar_one_or_none()
    plan_id_val = str(card.promote_plan_id) if card.promote_plan_id else None

    if nudge:
        nudge.is_active      = card.active
        nudge.title          = card.title
        nudge.message        = card.message
        nudge.cta_label      = card.cta_text
        nudge.cta_action     = card.cta_action
        nudge.custom_url     = card.custom_url
        nudge.target_plan_id = plan_id_val
    else:
        db.add(SubscriptionNudge(
            nudge_type         = nudge_type,
            is_active          = card.active,
            title              = card.title,
            message            = card.message,
            cta_label          = card.cta_text,
            cta_action         = card.cta_action,
            custom_url         = card.custom_url,
            target_plan_id     = plan_id_val,
            target_user_states = [],
        ))


@router.put("/config")
async def update_nudge_config(body: NudgeConfigUpdate, db: AsyncSession = Depends(get_db)):
    async with db.begin():
        if body.cycle_nudge is not None:
            await _upsert_nudge(db, "cycle", body.cycle_nudge)
        if body.plan_nudge is not None:
            await _upsert_nudge(db, "plan", body.plan_nudge)

    # Re-fetch after commit so the response reflects the persisted state
    nudge_map = await _load_nudges(db)
    return {
        "cycle_nudge": _model_to_card(nudge_map.get("cycle")),
        "plan_nudge":  _model_to_card(nudge_map.get("plan")),
    }
