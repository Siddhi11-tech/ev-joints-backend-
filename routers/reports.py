import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_db

router = APIRouter(tags=["reports"])

REVENUE_ROW_SQL = """
    SELECT
        i.invoice_number                                               AS invoice_id,
        i.user_id,
        COALESCE(pl.name, t.name, 'Unknown')                           AS plan_name,
        COALESCE(o.duration_type, '')                                  AS plan_type,
        i.subtotal                                                     AS amount_inr,
        (i.cgst + i.sgst)                                              AS gst_amount,
        CASE WHEN i.cgst > 0 THEN 'cgst_sgst' ELSE 'igst' END         AS gst_type,
        i.total                                                        AS total_inr,
        p.gateway                                                      AS payment_method,
        CASE
            WHEN i.status = 'refunded'                          THEN 'refunded'
            WHEN p.status = 'success' AND i.status = 'issued'   THEN 'processed'
            WHEN p.status = 'failed'  OR o.status = 'failed'    THEN 'failed'
            ELSE 'pending'
        END                                                            AS status,
        i.issued_at                                                    AS created_at
    FROM invoices i
    JOIN orders   o  ON o.id  = i.order_id
    JOIN payments p  ON p.id  = i.payment_id
    LEFT JOIN plans  pl ON pl.id = o.plan_id
    LEFT JOIN topups t  ON t.id  = o.topup_id
"""


def _build_where(
    from_: Optional[str],
    to_: Optional[str],
    plan_id: Optional[str],
    plan_type: Optional[str],
    status: Optional[str],
) -> tuple[str, dict]:
    """Returns (WHERE clause string, named-params dict) for SQLAlchemy text()."""
    conditions: list[str] = []
    params: dict = {}

    if from_:
        conditions.append("i.issued_at::date >= :from_date::date")
        params["from_date"] = from_
    if to_:
        conditions.append("i.issued_at::date <= :to_date::date")
        params["to_date"] = to_
    if plan_id:
        conditions.append("o.plan_id = :plan_id")
        params["plan_id"] = int(plan_id)
    if plan_type:
        conditions.append("o.duration_type = :plan_type")
        params["plan_type"] = plan_type
    if status:
        if status == "processed":
            conditions.append("(p.status='success' AND i.status='issued')")
        elif status == "refunded":
            conditions.append("i.status='refunded'")
        elif status == "failed":
            conditions.append("(p.status='failed' OR o.status='failed')")
        elif status == "pending":
            conditions.append("p.status='initiated'")

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    return where, params


@router.get("/revenue")
async def get_revenue_report(
    from_:     Optional[str] = Query(default=None, alias="from"),
    to_:       Optional[str] = Query(default=None, alias="to"),
    plan_id:   Optional[str] = Query(default=None),
    plan_type: Optional[str] = Query(default=None),
    status:    Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    where, params = _build_where(from_, to_, plan_id, plan_type, status)

    rows = (await db.execute(
        text(f"{REVENUE_ROW_SQL} {where} ORDER BY i.issued_at DESC"),
        params,
    )).mappings().all()

    summary_row = (await db.execute(
        text(f"""
        SELECT
            COALESCE(SUM(i.subtotal),0)                                           AS total_revenue,
            COALESCE(SUM(CASE WHEN p.status='success' THEN i.total ELSE 0 END),0) AS total_collected,
            COALESCE(SUM(CASE WHEN i.status='refunded' THEN i.total ELSE 0 END),0) AS total_refunded,
            COUNT(i.id)                                                           AS transaction_count,
            COUNT(CASE WHEN s.renewed_from_subscription_id IS NULL
                       AND o.order_type='subscription' THEN 1 END)                AS new_subscribers,
            COUNT(CASE WHEN s2.status='cancelled' THEN 1 END)                    AS churned
        FROM invoices i
        JOIN orders o ON o.id=i.order_id
        JOIN payments p ON p.id=i.payment_id
        LEFT JOIN subscriptions s  ON s.order_id=o.id
        LEFT JOIN subscriptions s2 ON s2.order_id=o.id AND s2.status='cancelled'
        {where}
        """),
        params,
    )).mappings().first()

    # Chart: 8-week rolling window, combined with any date filters already present
    chart_where = where
    chart_params = dict(params)
    if not chart_where:
        chart_where = "WHERE p.paid_at >= CURRENT_TIMESTAMP - INTERVAL '8 weeks'"
    elif "paid_at" not in chart_where:
        chart_where = chart_where + " AND p.paid_at >= CURRENT_TIMESTAMP - INTERVAL '8 weeks'"

    chart_rows = (await db.execute(
        text(f"""
        SELECT
            TO_CHAR(date_trunc('week', p.paid_at), 'DD Mon') AS week,
            COALESCE(SUM(p.amount_inr), 0)                   AS collected,
            COALESCE(SUM(CASE WHEN s.renewed_from_subscription_id IS NULL
                              AND o.order_type='subscription' THEN p.amount_inr ELSE 0 END),0) AS new,
            COALESCE(SUM(CASE WHEN s.renewed_from_subscription_id IS NOT NULL
                              AND o.order_type='subscription' THEN p.amount_inr ELSE 0 END),0) AS returning
        FROM payments p
        JOIN orders o ON o.id=p.order_id
        LEFT JOIN subscriptions s ON s.order_id=o.id
        LEFT JOIN invoices i ON i.payment_id=p.id
        LEFT JOIN plans pl ON pl.id=o.plan_id
        LEFT JOIN topups t ON t.id=o.topup_id
        {chart_where}
          AND p.status = 'success'
        GROUP BY date_trunc('week', p.paid_at)
        ORDER BY date_trunc('week', p.paid_at)
        """),
        chart_params,
    )).mappings().all()

    return {
        "summary": {
            "total_revenue":     float(summary_row["total_revenue"]),
            "total_collected":   float(summary_row["total_collected"]),
            "total_refunded":    float(summary_row["total_refunded"]),
            "transaction_count": int(summary_row["transaction_count"]),
            "new_subscribers":   int(summary_row["new_subscribers"]),
            "churned":           int(summary_row["churned"]),
        },
        "rows": [
            {
                "invoice_id":     r["invoice_id"],
                "user_id":        r["user_id"],
                "plan_name":      r["plan_name"],
                "plan_type":      r["plan_type"],
                "amount_inr":     float(r["amount_inr"]),
                "gst_amount":     float(r["gst_amount"]),
                "gst_type":       r["gst_type"],
                "total_inr":      float(r["total_inr"]),
                "payment_method": r["payment_method"],
                "status":         r["status"],
                "created_at":     r["created_at"].isoformat(),
            }
            for r in rows
        ],
        "chart": [
            {
                "week":      r["week"],
                "mrr":       0,
                "collected": float(r["collected"]),
                "new":       float(r["new"]),
                "returning": float(r["returning"]),
            }
            for r in chart_rows
        ],
    }


@router.get("/revenue/export")
async def export_revenue(
    format:    str           = Query(default="csv"),
    from_:     Optional[str] = Query(default=None, alias="from"),
    to_:       Optional[str] = Query(default=None, alias="to"),
    plan_id:   Optional[str] = Query(default=None),
    plan_type: Optional[str] = Query(default=None),
    status:    Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    where, params = _build_where(from_, to_, plan_id, plan_type, status)
    rows = (await db.execute(
        text(f"{REVENUE_ROW_SQL} {where} ORDER BY i.issued_at ASC"),
        params,
    )).mappings().all()

    buf = io.StringIO()
    writer = csv.writer(buf)

    if format == "tally_csv":
        writer.writerow([
            "Date", "Voucher Type", "Voucher No.", "Party Ledger", "Plan / Item",
            "Pre-GST Amount", "CGST %", "CGST Amount", "SGST %", "SGST Amount",
            "IGST %", "IGST Amount", "Total Amount",
        ])
        for r in rows:
            dt = r["created_at"].strftime("%d-%m-%Y") if r["created_at"] else ""
            amount = float(r["amount_inr"])
            total  = float(r["total_inr"])
            gst    = float(r["gst_amount"])
            if r["gst_type"] == "cgst_sgst":
                half = gst / 2
                cgst_p, cgst_a = 9, f"{half:.2f}"
                sgst_p, sgst_a = 9, f"{half:.2f}"
                igst_p, igst_a = 0, "0.00"
            else:
                cgst_p, cgst_a = 0, "0.00"
                sgst_p, sgst_a = 0, "0.00"
                igst_p, igst_a = 18, f"{gst:.2f}"
            v_type = "Credit Note" if r["status"] == "refunded" else "Sales"
            v_no   = ("CN-" + r["invoice_id"].replace("INV-", "")) if r["status"] == "refunded" else r["invoice_id"]
            writer.writerow([
                dt, v_type, v_no, r["user_id"], r["plan_name"],
                f"{amount:.2f}", cgst_p, cgst_a, sgst_p, sgst_a,
                igst_p, igst_a, f"{total:.2f}",
            ])
        fname = f"revenue-tally-{from_ or 'all'}-to-{to_ or 'all'}.csv"
    else:
        writer.writerow([
            "Invoice #", "Date", "User ID", "Plan", "Billing Cycle",
            "Amount (excl GST)", "GST Amount", "GST Type",
            "Total (incl GST)", "Payment Method", "Status",
        ])
        for r in rows:
            dt = r["created_at"].strftime("%d %b %Y") if r["created_at"] else ""
            writer.writerow([
                r["invoice_id"], dt, r["user_id"], r["plan_name"], r["plan_type"],
                f"{float(r['amount_inr']):.2f}",
                f"{float(r['gst_amount']):.2f}",
                r["gst_type"].upper().replace("_", "+"),
                f"{float(r['total_inr']):.2f}",
                r["payment_method"], r["status"],
            ])
        fname = f"revenue-{from_ or 'all'}-to-{to_ or 'all'}.csv"

    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )
