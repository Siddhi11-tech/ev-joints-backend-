import csv
import io
from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_db

router = APIRouter(tags=["accounting"])


# ─── Mobile masking ───────────────────────────────────────────────────────────

def _mask_mobile(mobile: Optional[str]) -> str:
    """Returns 98XXXXXXXX format — first 2 digits visible, rest replaced with X."""
    if not mobile:
        return "-"
    m = mobile.strip()
    if m.startswith("+91") and len(m) >= 13:
        m = m[3:]
    elif m.startswith("91") and len(m) == 12:
        m = m[2:]
    elif m.startswith("+") and len(m) > 10:
        m = m[1:]
    if len(m) < 3:
        return m
    return m[:2] + "X" * (len(m) - 2)


# ─── SQL fragments ────────────────────────────────────────────────────────────

INVOICE_STATUS_SQL = """
    CASE
        WHEN i.status = 'refunded'                              THEN 'refunded'
        WHEN p.status = 'success' AND i.status = 'issued'       THEN 'processed'
        WHEN p.status = 'failed'  OR o.status  = 'failed'       THEN 'failed'
        WHEN p.status = 'initiated'                             THEN 'pending'
        ELSE 'pending'
    END
"""

BASE_FROM = """
    FROM invoices i
    JOIN  orders   o  ON o.id  = i.order_id
    JOIN  payments p  ON p.id  = i.payment_id
    LEFT JOIN plans   pl ON pl.id = o.plan_id
    LEFT JOIN topups  t  ON t.id  = o.topup_id
    LEFT JOIN public."user" u ON u.user_id = i.user_id
"""

BASE_SELECT = (
    "SELECT\n"
    "    i.invoice_number                                                    AS invoice_id,\n"
    "    i.user_id,\n"
    "    COALESCE(TRIM(CONCAT(u.first_name, ' ', u.last_name)), i.user_id)  AS user_name,\n"
    "    COALESCE(u.email, '')                                               AS user_email,\n"
    "    u.mobile                                                            AS user_mobile,\n"
    "    COALESCE(pl.name, t.name, 'Unknown')                               AS plan_name,\n"
    "    i.subtotal                                                          AS amount_inr,\n"
    "    (i.cgst + i.sgst)                                                   AS gst_amount,\n"
    "    CASE WHEN i.cgst > 0 THEN 'cgst_sgst' ELSE 'igst' END              AS gst_type,\n"
    "    i.total                                                             AS total_inr,\n"
    "    p.gateway                                                           AS payment_method,\n"
    f"    {INVOICE_STATUS_SQL.strip()}                                        AS status,\n"
    "    i.issued_at                                                         AS created_at\n"
)

BASE_INVOICE_QUERY = BASE_SELECT + BASE_FROM


# ─── WHERE builder ────────────────────────────────────────────────────────────

def _build_invoice_where(
    status: Optional[str],
    user_id: Optional[str],
    from_: Optional[str],
    to_: Optional[str],
    include_refunds: bool = True,
    search: Optional[str] = None,
) -> tuple[str, dict]:
    """Returns (WHERE clause string, named-params dict) for SQLAlchemy text()."""
    conditions: list[str] = []
    params: dict = {}

    if status:
        if status == "processed":
            conditions.append("(p.status = 'success' AND i.status = 'issued')")
        elif status == "refunded":
            conditions.append("i.status = 'refunded'")
        elif status == "failed":
            conditions.append("(p.status = 'failed' OR o.status = 'failed')")
        elif status == "pending":
            conditions.append("p.status = 'initiated'")

    if not include_refunds:
        conditions.append("i.status != 'refunded'")

    # :search is reused 3× in the same condition — valid with named params
    if search:
        conditions.append(
            "(i.user_id ILIKE :search"
            " OR LOWER(u.email) LIKE LOWER(:search)"
            " OR LOWER(CONCAT(u.first_name, ' ', u.last_name)) LIKE LOWER(:search))"
        )
        params["search"] = f"%{search}%"
    elif user_id:
        conditions.append("i.user_id = :user_id")
        params["user_id"] = user_id

    if from_:
        conditions.append("i.issued_at::date >= :from_date::date")
        params["from_date"] = from_
    if to_:
        conditions.append("i.issued_at::date <= :to_date::date")
        params["to_date"] = to_

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    return where, params


# ─── GET /accounting/payouts ─────────────────────────────────────────────────

@router.get("/payouts")
async def get_payouts(db: AsyncSession = Depends(get_db)):
    summary = (await db.execute(text("""
        SELECT
            COALESCE(SUM(i.subtotal),                                    0) AS gross_revenue,
            COALESCE(SUM(i.cgst + i.sgst),                               0) AS total_gst,
            COALESCE(SUM(i.total),                                       0) AS net_collected,
            COALESCE(SUM(CASE WHEN i.cgst > 0 THEN i.cgst + i.sgst ELSE 0 END), 0) AS cgst_sgst_total,
            COALESCE(SUM(CASE WHEN i.cgst = 0 THEN i.cgst + i.sgst ELSE 0 END), 0) AS igst_total,
            COUNT(i.id)                                                      AS transaction_count
        FROM invoices i
        JOIN payments p ON p.id = i.payment_id
        JOIN orders   o ON o.id = i.order_id
        WHERE p.status = 'success' AND i.status = 'issued'
    """))).mappings().first()

    method_rows = (await db.execute(text("""
        SELECT p.gateway AS method, SUM(i.total) AS total
        FROM invoices i
        JOIN payments p ON p.id = i.payment_id
        WHERE p.status = 'success' AND i.status = 'issued'
        GROUP BY p.gateway
        ORDER BY SUM(i.total) DESC
    """))).mappings().all()

    return {
        "gross_revenue":     float(summary["gross_revenue"]),
        "total_gst":         float(summary["total_gst"]),
        "net_collected":     float(summary["net_collected"]),
        "cgst_sgst_total":   float(summary["cgst_sgst_total"]),
        "igst_total":        float(summary["igst_total"]),
        "transaction_count": int(summary["transaction_count"]),
        "by_method": [
            {"method": r["method"], "total": float(r["total"])}
            for r in method_rows
        ],
    }


# ─── GET /accounting/invoices ─────────────────────────────────────────────────

@router.get("/invoices")
async def get_invoices(
    status:  Optional[str] = Query(default=None),
    from_:   Optional[str] = Query(default=None, alias="from"),
    to_:     Optional[str] = Query(default=None, alias="to"),
    user_id: Optional[str] = Query(default=None),
    search:  Optional[str] = Query(default=None),
    page:    int           = Query(default=1, ge=1),
    limit:   int           = Query(default=25, le=100),
    db: AsyncSession = Depends(get_db),
):
    where, params = _build_invoice_where(status, user_id, from_, to_, search=search)

    offset = (page - 1) * limit
    rows = (await db.execute(
        text(f"{BASE_INVOICE_QUERY} {where} ORDER BY i.issued_at DESC LIMIT :limit OFFSET :offset"),
        {**params, "limit": limit, "offset": offset},
    )).mappings().all()

    total = (await db.execute(
        text(f"SELECT COUNT(*) {BASE_FROM} {where}"),
        params,
    )).scalar() or 0

    return {
        "items": [
            {
                "invoice_id":     r["invoice_id"],
                "user_id":        r["user_id"],
                "user_name":      r["user_name"],
                "email":          r["user_email"],
                "mobile":         _mask_mobile(r["user_mobile"]),
                "plan_name":      r["plan_name"],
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
        "total": int(total),
    }


# ─── GET /accounting/invoices/export ─────────────────────────────────────────

@router.get("/invoices/export")
async def export_invoices(
    format:          str           = Query(default="csv"),
    status:          Optional[str] = Query(default=None),
    from_:           Optional[str] = Query(default=None, alias="from"),
    to_:             Optional[str] = Query(default=None, alias="to"),
    user_id:         Optional[str] = Query(default=None),
    search:          Optional[str] = Query(default=None),
    include_refunds: bool          = Query(default=True),
    db: AsyncSession = Depends(get_db),
):
    where, params = _build_invoice_where(status, user_id, from_, to_, include_refunds, search)
    rows = (await db.execute(
        text(f"{BASE_INVOICE_QUERY} {where} ORDER BY i.issued_at ASC"),
        params,
    )).mappings().all()

    if format == "tally_csv":
        return _tally_csv_response(rows, from_, to_)
    return _standard_csv_response(rows)


# ─── CSV helpers ──────────────────────────────────────────────────────────────

def _standard_csv_response(rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Invoice #", "Date", "Customer Name", "Email", "Mobile",
        "Plan / Item", "Amount (excl GST)", "GST Amount", "GST Type",
        "Total (incl GST)", "Payment Method", "Status",
    ])
    for r in rows:
        dt = r["created_at"].strftime("%d %b %Y") if r["created_at"] else ""
        writer.writerow([
            r["invoice_id"], dt,
            r["user_name"], r["user_email"], _mask_mobile(r["user_mobile"]),
            r["plan_name"],
            f"{float(r['amount_inr']):.2f}",
            f"{float(r['gst_amount']):.2f}",
            r["gst_type"].upper().replace("_", "+"),
            f"{float(r['total_inr']):.2f}",
            r["payment_method"], r["status"],
        ])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=invoices.csv"},
    )


def _tally_csv_response(rows, from_: Optional[str], to_: Optional[str]):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "Date", "Voucher Type", "Voucher No.", "Party Name", "Email",
        "Narration", "Pre-GST Amount", "CGST %", "CGST Amount",
        "SGST %", "SGST Amount", "IGST %", "IGST Amount", "Total Amount",
    ])
    for r in rows:
        dt     = r["created_at"].strftime("%d-%m-%Y") if r["created_at"] else ""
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
            dt, v_type, v_no,
            r["user_name"], r["user_email"],
            r["plan_name"],
            f"{amount:.2f}", cgst_p, cgst_a, sgst_p, sgst_a,
            igst_p, igst_a, f"{total:.2f}",
        ])
    buf.seek(0)
    fname_range = f"{from_ or 'all'}-to-{to_ or 'all'}"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=tally-{fname_range}.csv"},
    )
