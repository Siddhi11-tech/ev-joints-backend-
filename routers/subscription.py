import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.plan import Feature
from db.models.user import User
from db.session import get_db
from models import (
    AddTripsRequest, AddonUpdate, AssignPlanRequest, ActivatePlanRequest,
    BulkGrantRequest, PlanCreate, PlanUpdate, SettingsUpdate, StartTrialRequest,
)

router = APIRouter(tags=["subscription"])

FEATURE_CODES = [
    "tp_basic", "tp_fastest", "tp_minimal_detour", "tp_lowest_cost",
    "tp_comfort_stop", "tp_reliability", "tp_amenity_routing",
    "ti_km_estimation", "ti_battery_estimation", "ti_charging_time_cost",
    "ti_toll_cost", "ti_round_trip", "ti_multi_stop", "ti_offline_access",
    "ti_carplay", "ti_live_charger", "ti_web_access",
    "ri_elevation_adjusted", "ri_wind_aware", "ri_regen_factors", "ri_weather_adjusted",
    "ci_realtime_availability", "ci_reliability_score",
    "cf_left_right_toggle", "cf_km_network_toggle", "cf_price_filter",
    "cf_availability_filter", "cf_amenity_layer",
    "early_access",
]

# ─── SQL constant: plan + price + trips sub-selects (reused in create/update/get) ──

_PLAN_PRICE_TRIPS_SQL = """
    SELECT p.id, p.name, p.plan_type, p.early_access, p.is_active,
        COALESCE(
            (SELECT pp.price_inr FROM plan_prices pp
             WHERE pp.plan_id = p.id AND pp.duration_type = 'monthly' LIMIT 1),
            0
        ) AS price_inr,
        COALESCE(
            (SELECT pc.no_of_credits FROM plan_credits pc
             JOIN plan_prices pp ON pp.id = pc.plan_price_id
             WHERE pp.plan_id = p.id AND pp.duration_type = 'monthly'
               AND pc.credit_type_id = 1
             LIMIT 1),
            0
        ) AS trips_included
    FROM plans p WHERE p.id = :plan_id
"""


# ─── Helpers ─────────────────────────────────────────────────────────────────

async def _fetch_plan_features(db: AsyncSession, plan_id: int) -> Dict[str, bool]:
    rows = (await db.execute(
        text("""
        SELECT f.code, pf.is_enabled
        FROM plan_features pf
        JOIN features f ON f.id = pf.feature_id
        WHERE pf.plan_id = :plan_id
        """),
        {"plan_id": plan_id},
    )).mappings().all()
    flags: Dict[str, bool] = {r["code"]: r["is_enabled"] for r in rows}
    for code in FEATURE_CODES:
        flags.setdefault(code, False)
    return flags


async def _build_plan_response(db: AsyncSession, row) -> Dict[str, Any]:
    flags = await _fetch_plan_features(db, row["id"])
    return {
        "id":           row["id"],
        "name":         row["name"],
        "plan_type":    row["plan_type"],
        "early_access": row["early_access"],
        "is_active":    row["is_active"],
        "price_inr":    float(row["price_inr"] or 0),
        "trips_included": int(row["trips_included"] or 0),
        **flags,
    }


async def _upsert_credit_balance(
    db: AsyncSession,
    user_id: str,
    credit_type_id: int,
    delta: int,
    plan_scope_id: Optional[int],
) -> None:
    if plan_scope_id is not None:
        # ON CONFLICT requires a unique constraint on (user_id, credit_type_id, plan_scope_id)
        await db.execute(text("""
            INSERT INTO user_credit_balances (user_id, credit_type_id, balance, plan_scope_id)
            VALUES (:user_id, :credit_type_id, :balance, :plan_scope_id)
            ON CONFLICT (user_id, credit_type_id, plan_scope_id)
            DO UPDATE SET balance = user_credit_balances.balance + :balance, updated_at = NOW()
        """), {"user_id": user_id, "credit_type_id": credit_type_id,
               "balance": delta, "plan_scope_id": plan_scope_id})
    else:
        existing = await db.scalar(
            text("""
            SELECT id FROM user_credit_balances
            WHERE user_id=:user_id AND credit_type_id=:credit_type_id AND plan_scope_id IS NULL
            """),
            {"user_id": user_id, "credit_type_id": credit_type_id},
        )
        if existing:
            await db.execute(text("""
                UPDATE user_credit_balances
                SET balance = balance + :delta, updated_at = NOW()
                WHERE user_id=:user_id AND credit_type_id=:credit_type_id AND plan_scope_id IS NULL
            """), {"delta": delta, "user_id": user_id, "credit_type_id": credit_type_id})
        else:
            await db.execute(text("""
                INSERT INTO user_credit_balances (user_id, credit_type_id, balance, plan_scope_id)
                VALUES (:user_id, :credit_type_id, :balance, NULL)
            """), {"user_id": user_id, "credit_type_id": credit_type_id, "balance": delta})


# ─── Plans ────────────────────────────────────────────────────────────────────

@router.get("/plans")
async def get_plans(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(text("""
        SELECT
            p.id, p.name, p.plan_type, p.early_access, p.is_active,
            COALESCE(
                (SELECT pp.price_inr FROM plan_prices pp
                 WHERE pp.plan_id = p.id AND pp.duration_type = 'monthly' AND pp.is_active = true
                 LIMIT 1),
                (SELECT pp.price_inr FROM plan_prices pp
                 WHERE pp.plan_id = p.id AND pp.is_active = true ORDER BY pp.id LIMIT 1),
                0
            ) AS price_inr,
            COALESCE(
                (SELECT pc.no_of_credits FROM plan_credits pc
                 JOIN plan_prices pp ON pp.id = pc.plan_price_id
                 WHERE pp.plan_id = p.id AND pp.duration_type = 'monthly'
                   AND pp.is_active = true AND pc.credit_type_id = 1
                 LIMIT 1),
                (SELECT pc.no_of_credits FROM plan_credits pc
                 JOIN plan_prices pp ON pp.id = pc.plan_price_id
                 WHERE pp.plan_id = p.id AND pp.is_active = true AND pc.credit_type_id = 1
                 ORDER BY pp.id LIMIT 1),
                0
            ) AS trips_included
        FROM plans p
        ORDER BY p.id
    """))).mappings().all()
    return [await _build_plan_response(db, row) for row in rows]


@router.post("/plans")
async def create_plan(body: PlanCreate, db: AsyncSession = Depends(get_db)):
    extra = body.model_extra or {}
    async with db.begin():
        plan_id = await db.scalar(text("""
            INSERT INTO plans (name, plan_type, early_access, is_active)
            VALUES (:name, :plan_type, :early_access, :is_active)
            RETURNING id
        """), {"name": body.name, "plan_type": body.plan_type,
               "early_access": body.early_access, "is_active": body.is_active})

        price_id = await db.scalar(text("""
            INSERT INTO plan_prices (plan_id, duration_type, price_inr, is_active)
            VALUES (:plan_id, 'monthly', :price_inr, true)
            RETURNING id
        """), {"plan_id": plan_id, "price_inr": body.price_inr})

        if body.trips_included > 0:
            await db.execute(text("""
                INSERT INTO plan_credits (plan_price_id, credit_type_id, no_of_credits)
                VALUES (:price_id, 1, :trips)
            """), {"price_id": price_id, "trips": body.trips_included})

        # Use ORM .in_() for the feature code list (avoids asyncpg-specific ANY($1) array binding)
        feature_rows = (await db.execute(
            select(Feature.id, Feature.code).where(Feature.code.in_(FEATURE_CODES))
        )).all()
        for f in feature_rows:
            is_enabled = bool(extra.get(f.code, False))
            if f.code == "early_access":
                is_enabled = body.early_access
            await db.execute(text("""
                INSERT INTO plan_features (plan_id, feature_id, is_enabled)
                VALUES (:plan_id, :feature_id, :is_enabled)
            """), {"plan_id": plan_id, "feature_id": f.id, "is_enabled": is_enabled})

    row = (await db.execute(text(_PLAN_PRICE_TRIPS_SQL), {"plan_id": plan_id})).mappings().first()
    return await _build_plan_response(db, row)


@router.put("/plans/{plan_id}")
async def update_plan(plan_id: int, body: PlanUpdate, db: AsyncSession = Depends(get_db)):
    extra = body.model_extra or {}
    async with db.begin():
        existing = await db.scalar(text("SELECT id FROM plans WHERE id=:id"), {"id": plan_id})
        if not existing:
            raise HTTPException(404, "Plan not found")

        set_parts: Dict[str, Any] = {}
        for field in ("name", "plan_type", "is_active", "early_access"):
            v = getattr(body, field)
            if v is not None:
                set_parts[field] = v
        if set_parts:
            set_clause = ", ".join(f"{k} = :{k}" for k in set_parts)
            await db.execute(
                text(f"UPDATE plans SET {set_clause} WHERE id = :plan_id"),
                {**set_parts, "plan_id": plan_id},
            )

        feature_rows = (await db.execute(
            select(Feature.id, Feature.code).where(Feature.code.in_(FEATURE_CODES))
        )).all()
        for f in feature_rows:
            if f.code in extra:
                await db.execute(text("""
                    UPDATE plan_features SET is_enabled=:enabled
                    WHERE plan_id=:plan_id AND feature_id=:feature_id
                """), {"enabled": bool(extra[f.code]), "plan_id": plan_id, "feature_id": f.id})

        if body.price_inr is not None:
            await db.execute(text("""
                UPDATE plan_prices SET price_inr=:price
                WHERE plan_id=:plan_id AND duration_type='monthly'
            """), {"price": body.price_inr, "plan_id": plan_id})

        if body.trips_included is not None:
            await db.execute(text("""
                UPDATE plan_credits SET no_of_credits=:trips
                WHERE plan_price_id IN (
                    SELECT id FROM plan_prices WHERE plan_id=:plan_id AND duration_type='monthly'
                ) AND credit_type_id=1
            """), {"trips": body.trips_included, "plan_id": plan_id})

    row = (await db.execute(text(_PLAN_PRICE_TRIPS_SQL), {"plan_id": plan_id})).mappings().first()
    return await _build_plan_response(db, row)


# ─── Mobile lookup ────────────────────────────────────────────────────────────

def _normalise_mobile(raw: str) -> list[str]:
    m = raw.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    variants: list[str] = [m]
    if m.startswith("+"):
        m = m[1:]
        variants.append(m)
    if len(m) == 12 and m.startswith("91"):
        local = m[2:]
        variants.extend([local, "+91" + local])
    elif len(m) == 10 and m.isdigit():
        variants.extend(["91" + m, "+91" + m])
    return list(dict.fromkeys(variants))


@router.get("/user/lookup")
async def lookup_user_by_mobile(
    mobile: str = Query(..., description="10-digit mobile number"),
    db: AsyncSession = Depends(get_db),
):
    stripped = mobile.strip().replace(" ", "").replace("-", "")
    local = stripped
    if local.startswith("+91") and len(local) == 13:
        local = local[3:]
    elif local.startswith("91") and len(local) == 12:
        local = local[2:]

    if not (len(local) == 10 and local.isdigit() and local[0] in "6789"):
        raise HTTPException(
            400,
            "Invalid mobile number. Please enter a 10-digit Indian mobile number "
            "(starting with 6, 7, 8, or 9). Country code (+91) is optional.",
        )

    variants = _normalise_mobile(stripped)

    # ORM .in_() avoids asyncpg-specific ANY($1) array binding
    row = (await db.execute(
        select(
            User.user_id,
            func.trim(func.concat(User.first_name, " ", User.last_name)).label("full_name"),
            User.email,
            User.mobile,
        )
        .where(User.mobile.in_(variants), User.is_active == True)
        .order_by(User.created_at.desc())
        .limit(1)
    )).mappings().first()

    if not row:
        raise HTTPException(
            404,
            f"No active user found with mobile number {local}. "
            "Please verify the number and try again.",
        )

    return {
        "user_id": row["user_id"],
        "name":    row["full_name"] or "Unknown",
        "email":   row["email"] or "",
        "mobile":  row["mobile"] or local,
    }


# ─── User plan ────────────────────────────────────────────────────────────────

@router.get("/user/{user_id}")
async def get_user_plan(user_id: str, db: AsyncSession = Depends(get_db)):
    row = (await db.execute(text("""
        SELECT
            s.user_id, s.duration_type, s.start_date, s.end_date, s.is_trial, s.status,
            p.id AS plan_id, p.name AS plan_name, p.plan_type AS plan_category,
            COALESCE(
                (SELECT pc.no_of_credits FROM plan_credits pc
                 WHERE pc.plan_price_id = s.plan_price_id AND pc.credit_type_id = 1 LIMIT 1),
                (SELECT pc.no_of_credits FROM plan_credits pc
                 JOIN plan_prices pp ON pp.id = pc.plan_price_id
                 WHERE pp.plan_id = p.id AND pc.credit_type_id = 1
                 ORDER BY pp.id LIMIT 1),
                0
            ) AS trips_included,
            COALESCE(
                (SELECT SUM(ucb.balance) FROM user_credit_balances ucb
                 WHERE ucb.user_id = s.user_id AND ucb.credit_type_id = 1),
                0
            ) AS lifetime_trip_balance
        FROM subscriptions s
        JOIN plans p ON p.id = s.plan_id
        WHERE s.user_id = :user_id AND s.is_active = true
        ORDER BY s.created_at DESC
        LIMIT 1
    """), {"user_id": user_id})).mappings().first()

    if not row:
        raise HTTPException(404, f"No active subscription found for user {user_id!r}")

    flags = await _fetch_plan_features(db, row["plan_id"])
    return {
        "user_id":              row["user_id"],
        "plan_name":            row["plan_name"],
        "plan_type":            row["duration_type"],
        "trips_included":       int(row["trips_included"] or 0),
        "lifetime_trip_balance": int(row["lifetime_trip_balance"] or 0),
        "end_date":             row["end_date"].isoformat() if row["end_date"] else None,
        "is_trial":             row["is_trial"],
        "status":               row["status"],
        **flags,
    }


# ─── User usage ───────────────────────────────────────────────────────────────

@router.get("/user/{user_id}/usage")
async def get_user_usage(user_id: str, db: AsyncSession = Depends(get_db)):
    sub = (await db.execute(text("""
        SELECT s.start_date, p.name AS plan_name, s.duration_type,
               COALESCE(
                   (SELECT pc.no_of_credits FROM plan_credits pc
                    WHERE pc.plan_price_id = s.plan_price_id AND pc.credit_type_id = 1 LIMIT 1),
                   0
               ) AS trips_included
        FROM subscriptions s
        JOIN plans p ON p.id = s.plan_id
        WHERE s.user_id = :user_id AND s.is_active = true
        ORDER BY s.created_at DESC LIMIT 1
    """), {"user_id": user_id})).mappings().first()

    balances = (await db.execute(text("""
        SELECT credit_type_id, SUM(balance) AS balance
        FROM user_credit_balances
        WHERE user_id=:user_id
        GROUP BY credit_type_id
    """), {"user_id": user_id})).mappings().all()
    balance_map = {r["credit_type_id"]: int(r["balance"] or 0) for r in balances}

    cycle_start = sub["start_date"] if sub else date.today().replace(day=1)
    used_this_month = (await db.execute(text("""
        SELECT COUNT(*) FROM credit_ledger
        WHERE user_id=:user_id AND credit_type_id=1 AND event_type='trip_debit'
          AND created_at >= :cycle_start::timestamp
    """), {"user_id": user_id, "cycle_start": cycle_start})).scalar() or 0

    total_used = (await db.execute(text("""
        SELECT COALESCE(ABS(SUM(delta)), 0)
        FROM credit_ledger
        WHERE user_id=:user_id AND credit_type_id=1 AND event_type='trip_debit'
    """), {"user_id": user_id})).scalar() or 0

    recent_rows = (await db.execute(text("""
        SELECT COALESCE(notes, reference_id::text, '') AS trip_id, created_at
        FROM credit_ledger
        WHERE user_id=:user_id AND credit_type_id=1 AND event_type='trip_debit'
        ORDER BY created_at DESC LIMIT 5
    """), {"user_id": user_id})).mappings().all()

    return {
        "user_id":               user_id,
        "plan_name":             sub["plan_name"] if sub else None,
        "plan_type":             sub["duration_type"] if sub else None,
        "trips_included":        int(sub["trips_included"] or 0) if sub else 0,
        "lifetime_trip_balance": balance_map.get(1, 0),
        "used_this_month":       int(used_this_month),
        "total_used":            int(total_used),
        "recent_trips": [
            {"trip_id": r["trip_id"], "created_at": r["created_at"].isoformat()}
            for r in recent_rows
        ],
    }


# ─── Add trip credits ─────────────────────────────────────────────────────────

@router.post("/user/{user_id}/add-trips")
async def add_trip_credits(user_id: str, body: AddTripsRequest, db: AsyncSession = Depends(get_db)):
    if body.credits <= 0:
        raise HTTPException(400, "credits must be positive")
    async with db.begin():
        sub = (await db.execute(text("""
            SELECT plan_id FROM subscriptions
            WHERE user_id=:user_id AND is_active=true
            ORDER BY created_at DESC LIMIT 1
        """), {"user_id": user_id})).mappings().first()
        plan_scope_id = sub["plan_id"] if sub else None

        await _upsert_credit_balance(db, user_id, 1, body.credits, plan_scope_id)

        await db.execute(text("""
            INSERT INTO credit_ledger
                (user_id, credit_type_id, plan_scope_id, delta, event_type, reference_type, notes)
            VALUES (:user_id, 1, :plan_scope_id, :delta, 'admin_grant', 'admin', 'Admin trip grant')
        """), {"user_id": user_id, "plan_scope_id": plan_scope_id, "delta": body.credits})

        await db.execute(text("""
            INSERT INTO admin_grants (user_id, credit_type_id, no_of_credits, plan_scope_id)
            VALUES (:user_id, 1, :credits, :plan_scope_id)
        """), {"user_id": user_id, "credits": body.credits, "plan_scope_id": plan_scope_id})

    return {"success": True}


# ─── Reset user ───────────────────────────────────────────────────────────────

@router.post("/user/{user_id}/reset")
async def reset_user(user_id: str, db: AsyncSession = Depends(get_db)):
    async with db.begin():
        bal_rows = (await db.execute(text("""
            SELECT credit_type_id, balance
            FROM user_credit_balances
            WHERE user_id=:user_id AND balance > 0
        """), {"user_id": user_id})).mappings().all()

        for b in bal_rows:
            await db.execute(text("""
                INSERT INTO credit_ledger
                    (user_id, credit_type_id, delta, event_type, notes)
                VALUES (:user_id, :credit_type_id, :delta, 'reset', 'admin_reset')
            """), {"user_id": user_id, "credit_type_id": b["credit_type_id"], "delta": -b["balance"]})

        await db.execute(text("""
            UPDATE user_credit_balances
            SET balance=0, updated_at=NOW()
            WHERE user_id=:user_id
        """), {"user_id": user_id})

        await db.execute(text("""
            UPDATE subscriptions
            SET status='cancelled', is_active=false, cancelled_at=NOW()
            WHERE user_id=:user_id AND is_active=true
        """), {"user_id": user_id})

    return {"success": True}


# ─── Trial status ─────────────────────────────────────────────────────────────

@router.get("/user/{user_id}/trial-status")
async def get_trial_status(user_id: str, db: AsyncSession = Depends(get_db)):
    trial_subs = (await db.execute(text("""
        SELECT s.id, s.plan_id, s.start_date, s.end_date, s.is_active, s.status,
               COALESCE(tc.duration_days, 5) AS duration_days,
               p.name AS plan_name
        FROM subscriptions s
        LEFT JOIN trial_configuration tc ON tc.id = s.trial_configuration_id
        LEFT JOIN plans p ON p.id = s.plan_id
        WHERE s.user_id = :user_id AND s.is_trial = true
        ORDER BY s.created_at ASC
    """), {"user_id": user_id})).mappings().all()

    if not trial_subs:
        return {"window": None, "active_trial": None, "tried_plan_ids": []}

    first = trial_subs[0]
    started = first["start_date"]
    expires = started + timedelta(days=int(first["duration_days"]))
    window = {
        "started_at": started.isoformat(),
        "expires_at": expires.isoformat(),
        "is_expired": date.today() > expires,
    }

    active = next((s for s in reversed(list(trial_subs)) if s["is_active"]), None)
    active_trial = None
    if active:
        bal = (await db.execute(text("""
            SELECT SUM(balance) AS balance
            FROM user_credit_balances
            WHERE user_id=:user_id AND credit_type_id=1 AND plan_scope_id=:plan_scope_id
        """), {"user_id": user_id, "plan_scope_id": active["plan_id"]})).mappings().first()
        trips_remaining = int(bal["balance"] or 0) if bal else 0

        tg = (await db.execute(text("""
            SELECT tg.no_of_credits FROM trial_grants tg
            JOIN subscriptions s ON s.trial_configuration_id = tg.trial_configuration_id
            WHERE s.id=:sub_id AND tg.credit_type_id=1
        """), {"sub_id": active["id"]})).mappings().first()
        total_trips = int(tg["no_of_credits"]) if tg else 0

        days_left = max(0, (active["end_date"] - date.today()).days) if active["end_date"] else 0
        active_trial = {
            "plan_id":      active["plan_id"],
            "plan_name":    active["plan_name"],
            "trips_remaining": trips_remaining,
            "total_trips":  total_trips,
            "days_remaining": days_left,
            "status_label": "Trial active" if active["is_active"] else "Trial ended",
            "body_message": f"{trips_remaining} of {total_trips} trips remaining · {days_left} days left",
        }

    tried_plan_ids = list({s["plan_id"] for s in trial_subs})
    return {"window": window, "active_trial": active_trial, "tried_plan_ids": tried_plan_ids}


# ─── Reset trial window ───────────────────────────────────────────────────────

@router.delete("/user/{user_id}/trial-window")
async def reset_trial_window(user_id: str, db: AsyncSession = Depends(get_db)):
    async with db.begin():
        await db.execute(text("""
            UPDATE subscriptions
            SET status='cancelled', is_active=false, cancelled_at=NOW()
            WHERE user_id=:user_id AND is_trial=true AND is_active=true
        """), {"user_id": user_id})
    return {"success": True}


# ─── Start trial ─────────────────────────────────────────────────────────────

@router.post("/trial/start")
async def start_trial(body: StartTrialRequest, db: AsyncSession = Depends(get_db)):
    async with db.begin():
        existing = await db.scalar(text("""
            SELECT id FROM subscriptions
            WHERE user_id=:user_id AND is_trial=true AND is_active=true
        """), {"user_id": body.user_id})
        if existing:
            raise HTTPException(400, "User already has an active trial")

        config = (await db.execute(text("""
            SELECT * FROM trial_configuration
            WHERE id=:id AND is_active=true
        """), {"id": body.trial_configuration_id})).mappings().first()
        if not config:
            raise HTTPException(404, "Trial configuration not found or inactive")

        grants = (await db.execute(text("""
            SELECT * FROM trial_grants WHERE trial_configuration_id=:id
        """), {"id": body.trial_configuration_id})).mappings().all()
        if not grants:
            raise HTTPException(404, "No credit grants configured for this trial")

        plan_id = grants[0]["plan_id"]
        start_d = date.today()
        end_d   = start_d + timedelta(days=int(config["duration_days"]))

        sub_id = await db.scalar(text("""
            INSERT INTO subscriptions
                (user_id, plan_id, trial_configuration_id, duration_type,
                 start_date, end_date, is_trial, is_active, status)
            VALUES (:user_id, :plan_id, :trial_config_id, 'trial',
                    :start_d, :end_d, true, true, 'active')
            RETURNING id
        """), {
            "user_id": body.user_id, "plan_id": plan_id,
            "trial_config_id": body.trial_configuration_id,
            "start_d": start_d, "end_d": end_d,
        })

        for g in grants:
            await _upsert_credit_balance(db, body.user_id, g["credit_type_id"], g["no_of_credits"], plan_id)
            await db.execute(text("""
                INSERT INTO credit_ledger
                    (user_id, credit_type_id, plan_scope_id, delta, event_type, reference_type, reference_id)
                VALUES (:user_id, :credit_type_id, :plan_scope_id, :delta,
                        'subscription_credit', 'subscription', :sub_id)
            """), {
                "user_id": body.user_id, "credit_type_id": g["credit_type_id"],
                "plan_scope_id": plan_id, "delta": g["no_of_credits"], "sub_id": sub_id,
            })

    return {"success": True}


# ─── Bulk grant trips ─────────────────────────────────────────────────────────

@router.post("/grants/bulk")
async def bulk_grant_trips(body: BulkGrantRequest, db: AsyncSession = Depends(get_db)):
    if body.credits <= 0:
        raise HTTPException(400, "credits must be positive")
    async with db.begin():
        subscribers = (await db.execute(text("""
            SELECT DISTINCT user_id FROM subscriptions
            WHERE plan_id=:plan_id AND is_active=true
        """), {"plan_id": body.plan_id})).mappings().all()

        for sub in subscribers:
            uid = sub["user_id"]
            await _upsert_credit_balance(db, uid, 1, body.credits, body.plan_id)
            await db.execute(text("""
                INSERT INTO credit_ledger
                    (user_id, credit_type_id, plan_scope_id, delta, event_type, notes)
                VALUES (:user_id, 1, :plan_scope_id, :delta, 'admin_grant', :reason)
            """), {"user_id": uid, "plan_scope_id": body.plan_id,
                   "delta": body.credits, "reason": body.reason})
            await db.execute(text("""
                INSERT INTO admin_grants (user_id, credit_type_id, no_of_credits, plan_scope_id, notes)
                VALUES (:user_id, 1, :credits, :plan_scope_id, :reason)
            """), {"user_id": uid, "credits": body.credits,
                   "plan_scope_id": body.plan_id, "reason": body.reason})

    return {"success": True, "affected": len(subscribers)}


# ─── Assign plan ─────────────────────────────────────────────────────────────

@router.post("/assign")
async def assign_plan(body: AssignPlanRequest, db: AsyncSession = Depends(get_db)):
    async with db.begin():
        price = (await db.execute(text("""
            SELECT id, price_inr FROM plan_prices
            WHERE plan_id=:plan_id AND duration_type=:duration_type AND is_active=true
            LIMIT 1
        """), {"plan_id": body.plan_id, "duration_type": body.billing_cycle or "monthly"})).mappings().first()

        await db.execute(text("""
            UPDATE subscriptions
            SET is_active=false, status='cancelled', cancelled_at=NOW()
            WHERE user_id=:user_id AND is_active=true
        """), {"user_id": body.user_id})

        await db.execute(text("""
            INSERT INTO subscriptions
                (user_id, plan_id, plan_price_id, duration_type, start_date, is_active, status)
            VALUES (:user_id, :plan_id, :plan_price_id, :duration_type, :start_d, true, 'active')
        """), {
            "user_id": body.user_id, "plan_id": body.plan_id,
            "plan_price_id": price["id"] if price else None,
            "duration_type": body.billing_cycle or "monthly",
            "start_d": date.today(),
        })

    return {"success": True}


# ─── Activate plan (webhook-style) ───────────────────────────────────────────

@router.post("/activate-plan")
async def activate_plan(body: ActivatePlanRequest, db: AsyncSession = Depends(get_db)):
    async with db.begin():
        price_id = await db.scalar(text("""
            SELECT id FROM plan_prices
            WHERE plan_id=:plan_id AND duration_type='monthly' AND is_active=true
            LIMIT 1
        """), {"plan_id": body.plan_id})

        await db.execute(text("""
            UPDATE subscriptions
            SET is_active=false, status='cancelled', cancelled_at=NOW()
            WHERE user_id=:user_id AND is_active=true AND is_trial=false
        """), {"user_id": body.user_id})

        sub_id = await db.scalar(text("""
            INSERT INTO subscriptions
                (user_id, plan_id, plan_price_id, duration_type, start_date, is_active, status)
            VALUES (:user_id, :plan_id, :plan_price_id, 'monthly', :start_d, true, 'active')
            RETURNING id
        """), {
            "user_id": body.user_id, "plan_id": body.plan_id,
            "plan_price_id": price_id, "start_d": date.today(),
        })

        if price_id:
            credits = (await db.execute(text("""
                SELECT credit_type_id, no_of_credits
                FROM plan_credits WHERE plan_price_id=:price_id
            """), {"price_id": price_id})).mappings().all()

            for c in credits:
                await _upsert_credit_balance(db, body.user_id, c["credit_type_id"],
                                             c["no_of_credits"], body.plan_id)
                await db.execute(text("""
                    INSERT INTO credit_ledger
                        (user_id, credit_type_id, plan_scope_id, delta,
                         event_type, reference_type, reference_id)
                    VALUES (:user_id, :credit_type_id, :plan_scope_id, :delta,
                            'subscription_credit', 'subscription', :sub_id)
                """), {
                    "user_id": body.user_id, "credit_type_id": c["credit_type_id"],
                    "plan_scope_id": body.plan_id, "delta": c["no_of_credits"], "sub_id": sub_id,
                })

    return {"success": True}


# ─── Addons / Topups ─────────────────────────────────────────────────────────

@router.get("/addons")
async def get_all_addons(db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(text("""
        SELECT t.id, t.name, t.description, t.price_inr, t.plan_id, t.is_active,
               pl.name AS plan_name
        FROM topups t
        LEFT JOIN plans pl ON pl.id = t.plan_id
        ORDER BY t.id
    """))).mappings().all()

    credit_rows = (await db.execute(text("""
        SELECT tc.topup_id, ct.name AS credit_name, tc.no_of_credits
        FROM topup_credits tc
        JOIN credit_types ct ON ct.id = tc.credit_type_id
    """))).mappings().all()

    credit_map: Dict[int, Dict[str, int]] = {}
    for cr in credit_rows:
        credit_map.setdefault(cr["topup_id"], {})[cr["credit_name"]] = cr["no_of_credits"]

    return [
        {
            "id":          r["id"],
            "name":        r["name"],
            "description": r["description"] or "",
            "price_inr":   float(r["price_inr"]),
            "credits":     credit_map.get(r["id"], {}),
            "plan_id":     r["plan_id"],
            "plan_name":   r["plan_name"],
            "is_active":   r["is_active"],
        }
        for r in rows
    ]


@router.put("/topups/{topup_id}")
async def update_addon(topup_id: int, body: AddonUpdate, db: AsyncSession = Depends(get_db)):
    existing = await db.scalar(text("SELECT id FROM topups WHERE id=:id"), {"id": topup_id})
    if not existing:
        raise HTTPException(404, "Topup not found")

    set_parts: Dict[str, Any] = {}
    for field in ("price_inr", "is_active", "name", "description"):
        v = getattr(body, field)
        if v is not None:
            set_parts[field] = v
    if set_parts:
        set_clause = ", ".join(f"{k} = :{k}" for k in set_parts)
        async with db.begin():
            await db.execute(
                text(f"UPDATE topups SET {set_clause} WHERE id = :topup_id"),
                {**set_parts, "topup_id": topup_id},
            )

    row = (await db.execute(text("""
        SELECT t.*, pl.name AS plan_name
        FROM topups t LEFT JOIN plans pl ON pl.id=t.plan_id
        WHERE t.id=:topup_id
    """), {"topup_id": topup_id})).mappings().first()

    credit_rows = (await db.execute(text("""
        SELECT ct.name, tc.no_of_credits
        FROM topup_credits tc JOIN credit_types ct ON ct.id=tc.credit_type_id
        WHERE tc.topup_id=:topup_id
    """), {"topup_id": topup_id})).mappings().all()

    return {
        "id":          row["id"],
        "name":        row["name"],
        "description": row["description"] or "",
        "price_inr":   float(row["price_inr"]),
        "credits":     {r["name"]: r["no_of_credits"] for r in credit_rows},
        "plan_id":     row["plan_id"],
        "plan_name":   row["plan_name"],
        "is_active":   row["is_active"],
    }


# ─── Subscription kill-switch settings ───────────────────────────────────────

@router.get("/settings")
async def get_settings(db: AsyncSession = Depends(get_db)):
    row = (await db.execute(text(
        "SELECT value FROM app_configs WHERE key='subscription_enabled'"
    ))).mappings().first()
    enabled = row["value"].lower() == "true" if row else True
    return {"enabled": enabled}


@router.post("/settings")
async def set_settings(body: SettingsUpdate, db: AsyncSession = Depends(get_db)):
    val = "true" if body.enabled else "false"
    async with db.begin():
        existing = await db.scalar(
            text("SELECT id FROM app_configs WHERE key='subscription_enabled'")
        )
        if existing:
            await db.execute(text("""
                UPDATE app_configs SET value=:val, updated_at=NOW()
                WHERE key='subscription_enabled'
            """), {"val": val})
        else:
            await db.execute(text("""
                INSERT INTO app_configs (key, value, updated_at)
                VALUES ('subscription_enabled', :val, NOW())
            """), {"val": val})
    return {"success": True}
