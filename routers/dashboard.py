from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_db

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard/metrics")
async def get_dashboard_metrics(db: AsyncSession = Depends(get_db)):
    mrr = (await db.execute(text(
        """
        SELECT COALESCE(SUM(
            CASE pp.duration_type
                WHEN 'monthly'     THEN pp.price_inr
                WHEN 'quarterly'   THEN pp.price_inr / 3
                WHEN 'half_yearly' THEN pp.price_inr / 6
                WHEN 'yearly'      THEN pp.price_inr / 12
                ELSE 0
            END
        ), 0)
        FROM subscriptions s
        JOIN plan_prices pp ON pp.id = s.plan_price_id
        WHERE s.is_active = true AND s.is_trial = false
          AND s.plan_price_id IS NOT NULL
        """
    ))).scalar() or 0

    collected = (await db.execute(text(
        """
        SELECT COALESCE(SUM(p.amount_inr), 0)
        FROM payments p
        WHERE p.status = 'success'
          AND p.paid_at >= date_trunc('month', CURRENT_TIMESTAMP)
        """
    ))).scalar() or 0

    new_rev = (await db.execute(text(
        """
        SELECT COALESCE(SUM(p.amount_inr), 0)
        FROM payments p
        JOIN orders o ON o.id = p.order_id
        JOIN subscriptions s ON s.order_id = o.id
        WHERE p.status = 'success'
          AND p.paid_at >= date_trunc('month', CURRENT_TIMESTAMP)
          AND s.renewed_from_subscription_id IS NULL
          AND o.order_type = 'subscription'
        """
    ))).scalar() or 0

    ret_rev = (await db.execute(text(
        """
        SELECT COALESCE(SUM(p.amount_inr), 0)
        FROM payments p
        JOIN orders o ON o.id = p.order_id
        JOIN subscriptions s ON s.order_id = o.id
        WHERE p.status = 'success'
          AND p.paid_at >= date_trunc('month', CURRENT_TIMESTAMP)
          AND s.renewed_from_subscription_id IS NOT NULL
          AND o.order_type = 'subscription'
        """
    ))).scalar() or 0

    active_users = (await db.execute(text(
        "SELECT COUNT(*) FROM subscriptions WHERE is_active=true AND is_trial=false"
    ))).scalar() or 0

    trial_users = (await db.execute(text(
        "SELECT COUNT(*) FROM subscriptions WHERE is_active=true AND is_trial=true"
    ))).scalar() or 0

    return {
        "mrr":                float(mrr),
        "collected_this_month": float(collected),
        "new_revenue":        float(new_rev),
        "returning_revenue":  float(ret_rev),
        "active_users":       int(active_users),
        "trial_users":        int(trial_users),
    }


@router.get("/dashboard/chart")
async def get_dashboard_chart(
    period: str = Query(default="weekly"),
    db: AsyncSession = Depends(get_db),
):
    interval = "8 weeks" if period == "weekly" else "12 months"
    trunc    = "week"    if period == "weekly" else "month"
    fmt      = "DD Mon"  if period == "weekly" else "Mon YYYY"

    rows = (await db.execute(text(
        f"""
        SELECT
            TO_CHAR(date_trunc('{trunc}', p.paid_at), '{fmt}') AS week,
            COALESCE(SUM(p.amount_inr), 0) AS collected,
            COALESCE(SUM(CASE WHEN s.renewed_from_subscription_id IS NULL AND o.order_type='subscription'
                              THEN p.amount_inr ELSE 0 END), 0) AS new,
            COALESCE(SUM(CASE WHEN s.renewed_from_subscription_id IS NOT NULL AND o.order_type='subscription'
                              THEN p.amount_inr ELSE 0 END), 0) AS returning
        FROM payments p
        JOIN orders o ON o.id = p.order_id
        LEFT JOIN subscriptions s ON s.order_id = o.id
        WHERE p.status = 'success'
          AND p.paid_at >= CURRENT_TIMESTAMP - INTERVAL '{interval}'
        GROUP BY date_trunc('{trunc}', p.paid_at)
        ORDER BY date_trunc('{trunc}', p.paid_at)
        """
    ))).mappings().all()

    return [
        {
            "week":      r["week"],
            "mrr":       0,
            "collected": float(r["collected"]),
            "new":       float(r["new"]),
            "returning": float(r["returning"]),
        }
        for r in rows
    ]
