from pydantic import BaseModel
from typing import Any, Dict, List, Optional


# ─── Plans ────────────────────────────────────────────────────────────────────

class PlanCreate(BaseModel):
    model_config = {"extra": "allow"}
    name: str
    plan_type: str = "subscription"
    trips_included: int = 0
    price_inr: float = 0
    is_active: bool = True
    early_access: bool = False


class PlanUpdate(BaseModel):
    model_config = {"extra": "allow"}
    name: Optional[str] = None
    plan_type: Optional[str] = None
    trips_included: Optional[int] = None
    price_inr: Optional[float] = None
    is_active: Optional[bool] = None
    early_access: Optional[bool] = None


# ─── User / Subscription ─────────────────────────────────────────────────────

class AddTripsRequest(BaseModel):
    credits: int


class BulkGrantRequest(BaseModel):
    plan_id: int
    credits: int
    reason: str


class StartTrialRequest(BaseModel):
    user_id: str
    trial_configuration_id: int = 1


class AssignPlanRequest(BaseModel):
    user_id: str
    plan_id: int
    billing_cycle: Optional[str] = "monthly"


class ActivatePlanRequest(BaseModel):
    user_id: str
    plan_id: int
    payment_id: Optional[str] = None
    amount_inr: Optional[float] = None


# ─── Topups ───────────────────────────────────────────────────────────────────

class AddonUpdate(BaseModel):
    price_inr: Optional[float] = None
    is_active: Optional[bool] = None
    name: Optional[str] = None
    description: Optional[str] = None
    credits: Optional[Dict[str, int]] = None


# ─── Settings ─────────────────────────────────────────────────────────────────

class SettingsUpdate(BaseModel):
    enabled: bool


# ─── Nudges ───────────────────────────────────────────────────────────────────

class NudgeCard(BaseModel):
    active: bool = False
    title: str = ""
    message: str = ""
    cta_text: str = ""
    cta_action: str = "upgrade"
    custom_url: Optional[str] = None
    promote_plan_id: Optional[int] = None


class NudgeConfigUpdate(BaseModel):
    cycle_nudge: Optional[NudgeCard] = None
    plan_nudge: Optional[NudgeCard] = None


# ─── Notifications ────────────────────────────────────────────────────────────

class PushNotificationRequest(BaseModel):
    user_id: str
    title: str
    body: str
    data: Optional[Dict[str, str]] = None
