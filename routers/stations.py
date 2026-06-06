"""
Station Submissions API
Endpoints:
  GET   /stations/submissions
  PATCH /stations/submissions/{id}/status
  GET   /stations/submissions/export
  GET   /stations/charger-types
  GET   /stations/networks
"""
import csv
import io
import logging
from collections import defaultdict
from datetime import date as DateType
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.location import EVChargerType, EVConnector, Evse, LocationHours, RegularHours
from db.session import get_db

router = APIRouter(tags=["stations"])
log = logging.getLogger(__name__)

# ─── Constants ────────────────────────────────────────────────────────────────

_STATUS_MAP     = {"PENDING": "Pending", "APPROVED": "Approved", "REJECTED": "Rejected"}
_TYPE_MAP       = {"PUBLIC": "Public",   "PRIVATE": "Private"}
_VALID_STATUSES = {"PENDING", "APPROVED", "REJECTED"}

# ─── SQL fragments ────────────────────────────────────────────────────────────
#
# LATERAL join on location_metadata guarantees one row per location even when
# multiple metadata rows exist, eliminating duplicate-row issues.
# The `note` column doubles as:
#   - submission feedback  (status = PENDING or APPROVED)
#   - rejection reason     (status = REJECTED)

_BASE_SELECT = """
    SELECT
        l.id,
        l.location_id,
        l.name,
        l.type,
        l.address,
        l.latitude,
        l.longitude,
        l.images,
        l.approval_status,
        l.created_at,
        l.updated_at,
        l.network_id,
        n.name              AS network_name,
        n.is_active         AS network_is_active,
        TRIM(CONCAT(u.first_name, ' ', u.last_name)) AS user_name,
        u.user_id           AS user_uuid,
        u.mobile            AS user_mobile,
        lm.mobile           AS station_contact,
        lm.note             AS meta_note
    FROM locations l
    LEFT JOIN networks n ON n.id = l.network_id
    LEFT JOIN public."user" u ON u.id = l.created_by
    LEFT JOIN LATERAL (
        SELECT mobile, note
        FROM location_metadata
        WHERE location_id = l.id
        ORDER BY id
        LIMIT 1
    ) lm ON true
"""

# Count query excludes lm (search doesn't filter on metadata)
_BASE_COUNT = """
    SELECT COUNT(l.id)
    FROM locations l
    LEFT JOIN networks n ON n.id = l.network_id
    LEFT JOIN public."user" u ON u.id = l.created_by
"""


# ─── WHERE builder ────────────────────────────────────────────────────────────

def _build_where(
    status:    Optional[str],
    search:    Optional[str],
    from_date: Optional[str],
    to_date:   Optional[str],
) -> tuple[str, dict]:
    """
    Build a safe WHERE clause for SQLAlchemy text() queries.

    Status  — cast enum column to text so PostgreSQL text-vs-enum comparison works.
    Dates   — parse to Python date objects; asyncpg sends them as PostgreSQL date type,
              avoiding any string/timestamp coercion issues.
    """
    conditions: list[str] = []
    params: dict = {}

    if status:
        normalized = status.upper().strip()
        if normalized in _VALID_STATUSES:
            conditions.append("l.approval_status::text = :status")
            params["status"] = normalized
            log.debug("[stations] status filter: %s", normalized)
        else:
            log.warning("[stations] unknown status ignored: %r", status)

    if search:
        conditions.append(
            "(l.name ILIKE :search"
            " OR l.address ILIKE :search"
            " OR l.location_id ILIKE :search"
            " OR n.name ILIKE :search"
            " OR TRIM(CONCAT(u.first_name, ' ', u.last_name)) ILIKE :search)"
        )
        params["search"] = f"%{search}%"

    if from_date:
        try:
            parsed: DateType = datetime.strptime(from_date, "%Y-%m-%d").date()
            conditions.append("l.created_at::date >= :from_date")
            params["from_date"] = parsed
            log.debug("[stations] from_date: %s", parsed)
        except (ValueError, TypeError):
            log.warning("[stations] invalid from_date ignored: %r", from_date)

    if to_date:
        try:
            parsed = datetime.strptime(to_date, "%Y-%m-%d").date()
            conditions.append("l.created_at::date <= :to_date")
            params["to_date"] = parsed
            log.debug("[stations] to_date: %s", parsed)
        except (ValueError, TypeError):
            log.warning("[stations] invalid to_date ignored: %r", to_date)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
    return where, params


# ─── Location metadata helpers ────────────────────────────────────────────────

async def _upsert_location_note(db: AsyncSession, location_id: int, note: str) -> None:
    """Write rejection reason into the first location_metadata row (or insert one)."""
    existing_id = await db.scalar(
        text("""
            SELECT id FROM location_metadata
            WHERE location_id = :loc_id
            ORDER BY id LIMIT 1
        """),
        {"loc_id": location_id},
    )
    if existing_id:
        await db.execute(
            text("""
                UPDATE location_metadata
                SET note = :note, updated_at = NOW()
                WHERE id = :id
            """),
            {"note": note, "id": existing_id},
        )
    else:
        # mobile + updated_at are both NOT NULL with no default — set explicitly.
        # created_at has a CURRENT_TIMESTAMP default so it is omitted.
        await db.execute(
            text("""
                INSERT INTO location_metadata (location_id, mobile, note, is_disabled, updated_at)
                VALUES (:loc_id, '', :note, false, NOW())
            """),
            {"loc_id": location_id, "note": note},
        )


async def _clear_location_note(db: AsyncSession, location_id: int) -> None:
    """Clear rejection reason from location_metadata when a station is approved."""
    await db.execute(
        text("""
            UPDATE location_metadata
            SET note = NULL, updated_at = NOW()
            WHERE location_id = :loc_id
        """),
        {"loc_id": location_id},
    )


# Sentinel so callers can distinguish "not provided" from "set to null/empty"
_UNSET = object()


async def _upsert_location_metadata(
    db: AsyncSession,
    location_id: int,
    *,
    mobile: Any = _UNSET,
    note: Any = _UNSET,
) -> None:
    """
    Upsert selective columns of the (first) location_metadata row for a location.
    Only fields explicitly passed (not _UNSET) are written. Used to persist the
    charging station number (mobile) and feedback (note) from the edit form.
    """
    existing_id = await db.scalar(
        text("SELECT id FROM location_metadata WHERE location_id = :loc_id ORDER BY id LIMIT 1"),
        {"loc_id": location_id},
    )

    if existing_id:
        sets: list[str] = []
        params: dict = {"id": existing_id}
        if mobile is not _UNSET:
            sets.append("mobile = :mobile")
            params["mobile"] = mobile or ""
        if note is not _UNSET:
            sets.append("note = :note")
            params["note"] = note
        if not sets:
            return
        sets.append("updated_at = NOW()")
        await db.execute(
            text(f"UPDATE location_metadata SET {', '.join(sets)} WHERE id = :id"),
            params,
        )
    else:
        # mobile + updated_at are NOT NULL with no default — set explicitly.
        await db.execute(
            text("""
                INSERT INTO location_metadata (location_id, mobile, note, is_disabled, updated_at)
                VALUES (:loc_id, :mobile, :note, false, NOW())
            """),
            {
                "loc_id": location_id,
                "mobile": (mobile or "") if mobile is not _UNSET else "",
                "note":   note if note is not _UNSET else None,
            },
        )


# ─── Data helpers ─────────────────────────────────────────────────────────────

def _format_hours(rows: list) -> Optional[str]:
    if not rows:
        return None
    first = rows[0]
    if first["twenty_four_seven"]:
        return "24/7"
    begin = first["period_begin"]
    end   = first["period_end"]
    if begin and end:
        return f"{begin.strftime('%H:%M')} - {end.strftime('%H:%M')}"
    return None


async def _fetch_connectors(db: AsyncSession, location_ids: list[int]) -> dict[int, list]:
    if not location_ids:
        return {}
    rows = (await db.execute(
        select(
            Evse.location_id,
            EVChargerType.id.label("charger_type_id"),
            EVChargerType.name.label("connector_name"),
            EVChargerType.type.label("connector_type"),
            EVConnector.no_of_connectors,
            EVConnector.max_power,
            EVConnector.price_per_kwh,
        )
        .select_from(Evse)
        .join(EVConnector, EVConnector.evse_id == Evse.id)
        .join(EVChargerType, EVChargerType.id == EVConnector.charger_type_id)
        .where(
            Evse.location_id.in_(location_ids),
            Evse.is_active == True,
            EVConnector.is_active == True,
        )
    )).mappings().all()

    result: dict[int, list] = defaultdict(list)
    for r in rows:
        result[r["location_id"]].append({
            "name":          r["connector_name"] or "-",
            "count":         r["no_of_connectors"],
            "type":          r["connector_type"] or "-",
            "chargerTypeId": r["charger_type_id"],
            "powerRating":   str(int(r["max_power"])) if r["max_power"] else "",
            "tariff":        str(r["price_per_kwh"]) if r["price_per_kwh"] else "",
        })
    return result


async def _fetch_hours(db: AsyncSession, location_ids: list[int]) -> dict[int, Optional[str]]:
    if not location_ids:
        return {}
    rows = (await db.execute(
        select(
            LocationHours.location_id,
            LocationHours.twenty_four_seven,
            RegularHours.period_begin,
            RegularHours.period_end,
        )
        .select_from(LocationHours)
        .outerjoin(RegularHours, RegularHours.location_hours_id == LocationHours.id)
        .where(LocationHours.location_id.in_(location_ids))
        .order_by(LocationHours.location_id, RegularHours.period_begin)
    )).mappings().all()

    grouped: dict[int, list] = defaultdict(list)
    for r in rows:
        grouped[r["location_id"]].append(r)

    return {loc_id: _format_hours(hrs) for loc_id, hrs in grouped.items()}


def _shape_row(row, connectors: list, hours: Optional[str]) -> dict[str, Any]:
    status      = row["approval_status"]
    is_approved = (status == "APPROVED")
    is_rejected = (status == "REJECTED")
    # Customer phone = the submitting user's mobile.
    # Charging station number = the station's own number saved in location_metadata.mobile.
    # These are distinct values and must not be conflated.
    customer_phone           = row["user_mobile"]
    charging_station_number  = row["station_contact"]
    contact                  = charging_station_number or customer_phone  # legacy field

    # location_metadata.note is dual-purpose:
    #   REJECTED  → rejection reason  (statusReason/reason); feedback is suppressed
    #   otherwise → submission feedback; no statusReason
    meta_note = row["meta_note"]
    if is_rejected:
        status_reason       = meta_note
        submission_feedback = ""
    else:
        status_reason       = None
        submission_feedback = meta_note or ""

    # approvalDate: surface updated_at for both APPROVED and REJECTED
    approval_date = (
        row["updated_at"].isoformat()
        if (is_approved or is_rejected) and row["updated_at"]
        else None
    )

    return {
        "id":               row["id"],
        "stationName":      row["name"],
        "stationNumber":    row["location_id"],
        "userName":         row["user_name"] or None,
        "userId":           row["user_uuid"] or None,
        "addedByType":      "-",
        "networkName":      row["network_name"] or "",
        "networkId":        row["network_id"],
        "networkStatus":    1 if row["network_is_active"] else 0,
        "usageType":        _TYPE_MAP.get(row["type"], "Public"),
        "stationType":      row["type"],
        "latitude":         float(row["latitude"]),
        "longitude":        float(row["longitude"]),
        "contactNumber":    contact,                   # legacy (customer phone column)
        "customerPhone":    customer_phone,            # user.mobile
        "chargingStationNumber": charging_station_number,  # location_metadata.mobile (DB-saved)
        "status":           _STATUS_MAP.get(status, "Pending"),
        "submissionDate":   row["created_at"].isoformat(),
        "approvalDate":     approval_date,
        "operationalHours": hours,
        "photos":           list(row["images"] or []),
        "connectors":       connectors,
        "eVolts":           0,
        "feedback":         submission_feedback,
        "stationAddress":   row["address"],
        "statusReason":     status_reason,
        "reason":           status_reason,
    }


# ─── GET /stations/submissions ────────────────────────────────────────────────

@router.get("/submissions")
async def list_station_submissions(
    page:      int           = Query(default=1, ge=1),
    limit:     int           = Query(default=10, ge=1, le=100),
    status:    Optional[str] = Query(default=None, description="PENDING | APPROVED | REJECTED"),
    search:    Optional[str] = Query(default=None),
    from_date: Optional[str] = Query(default=None, alias="from"),
    to_date:   Optional[str] = Query(default=None, alias="to"),
    db: AsyncSession = Depends(get_db),
):
    log.info(
        "[stations] list page=%d limit=%d status=%r search=%r from=%r to=%r",
        page, limit, status, search, from_date, to_date,
    )

    where, params = _build_where(status, search, from_date, to_date)
    offset = (page - 1) * limit

    rows = (await db.execute(
        text(f"{_BASE_SELECT} {where} ORDER BY l.created_at DESC LIMIT :limit OFFSET :offset"),
        {**params, "limit": limit, "offset": offset},
    )).mappings().all()

    total = (await db.execute(
        text(f"{_BASE_COUNT} {where}"),
        params,
    )).scalar() or 0

    log.info("[stations] %d rows returned (total=%d)", len(rows), total)

    if not rows:
        return {"data": [], "pagination": {"total": int(total), "page": page, "limit": limit}}

    location_ids   = [r["id"] for r in rows]
    connectors_map = await _fetch_connectors(db, location_ids)
    hours_map      = await _fetch_hours(db, location_ids)

    return {
        "data": [
            _shape_row(row, connectors_map.get(row["id"], []), hours_map.get(row["id"]))
            for row in rows
        ],
        "pagination": {"total": int(total), "page": page, "limit": limit},
    }


# ─── PATCH /stations/submissions/{id}/status ─────────────────────────────────

class StatusUpdate(BaseModel):
    status: str               # "APPROVED" | "REJECTED"
    reason: Optional[str] = None   # rejection reason (REJECTED only)


@router.patch("/submissions/{location_id}/status")
async def update_submission_status(
    location_id: int,
    body: StatusUpdate,
    db: AsyncSession = Depends(get_db),
):
    new_status = body.status.upper().strip()
    if new_status not in _VALID_STATUSES:
        raise HTTPException(
            400,
            f"Invalid status '{body.status}'. Must be one of: {', '.join(sorted(_VALID_STATUSES))}",
        )

    log.info("[stations] status update id=%d → %s reason=%r", location_id, new_status, body.reason)

    async with db.begin():
        existing = await db.scalar(
            text("SELECT id FROM locations WHERE id = :id"),
            {"id": location_id},
        )
        if not existing:
            raise HTTPException(404, f"Location {location_id} not found")

        # CAST required: asyncpg sends :new_status as text; PostgreSQL won't
        # implicitly coerce text → ApprovalStatus enum in the UPDATE target.
        await db.execute(
            text("""
                UPDATE locations
                SET    approval_status = CAST(:new_status AS "ApprovalStatus"),
                       updated_at     = NOW()
                WHERE  id = :id
            """),
            {"new_status": new_status, "id": location_id},
        )

        if new_status == "REJECTED" and body.reason and body.reason.strip():
            await _upsert_location_note(db, location_id, body.reason.strip())
        elif new_status == "APPROVED":
            # Clear rejection reason on approval so it doesn't reappear
            await _clear_location_note(db, location_id)

    log.info("[stations] committed: id=%d status=%s", location_id, new_status)
    return {
        "success": True,
        "id":      location_id,
        "status":  _STATUS_MAP[new_status],
        "reason":  body.reason if new_status == "REJECTED" else None,
    }


# ─── PATCH /stations/submissions/{id} (edit station fields) ───────────────────

class StationFieldsUpdate(BaseModel):
    station_name:            Optional[str]   = None
    network_id:             Optional[int]   = None
    usage_type:             Optional[str]   = None   # "Public" | "Private"
    latitude:               Optional[float] = None
    longitude:              Optional[float] = None
    charging_station_number: Optional[str]  = None   # -> location_metadata.mobile
    feedback:               Optional[str]   = None   # -> location_metadata.note


@router.patch("/submissions/{location_id}")
async def update_station_fields(
    location_id: int,
    body: StationFieldsUpdate,
    db: AsyncSession = Depends(get_db),
):
    """
    Persist edits to an existing station's core fields, plus the charging station
    number (location_metadata.mobile) and feedback (location_metadata.note).

    NOT handled here (need dedicated multi-table sync): connectors and operational
    hours. Those are left untouched.
    """
    log.info("[stations] field update id=%d payload=%s", location_id, body.model_dump(exclude_none=True))

    async with db.begin():
        existing = await db.scalar(
            text("SELECT approval_status::text FROM locations WHERE id = :id"),
            {"id": location_id},
        )
        if existing is None:
            raise HTTPException(404, f"Location {location_id} not found")

        # ── locations table fields ──
        sets: list[str] = []
        params: dict = {"id": location_id}

        if body.station_name is not None:
            sets.append("name = :name")
            params["name"] = body.station_name
        if body.network_id is not None:
            # Validate FK target to avoid a RESTRICT violation surfacing as 500
            net_ok = await db.scalar(
                text("SELECT 1 FROM networks WHERE id = :nid"), {"nid": body.network_id}
            )
            if not net_ok:
                raise HTTPException(400, f"network_id {body.network_id} does not exist")
            sets.append("network_id = :network_id")
            params["network_id"] = body.network_id
        if body.usage_type is not None:
            ut = body.usage_type.strip().upper()
            if ut not in {"PUBLIC", "PRIVATE"}:
                raise HTTPException(400, f"Invalid usage_type '{body.usage_type}'")
            sets.append('type = CAST(:utype AS "LocationType")')
            params["utype"] = ut
        if body.latitude is not None:
            sets.append("latitude = :lat")
            params["lat"] = body.latitude
        if body.longitude is not None:
            sets.append("longitude = :lng")
            params["lng"] = body.longitude

        if sets:
            sets.append("updated_at = NOW()")
            await db.execute(
                text(f"UPDATE locations SET {', '.join(sets)} WHERE id = :id"),
                params,
            )

        # ── location_metadata: charging station number (+ feedback) ──
        # Don't overwrite a rejection reason stored in `note` for REJECTED rows.
        upsert_kwargs: dict = {}
        if body.charging_station_number is not None:
            upsert_kwargs["mobile"] = body.charging_station_number.strip()
        if body.feedback is not None and existing != "REJECTED":
            upsert_kwargs["note"] = body.feedback.strip() or None
        if upsert_kwargs:
            await _upsert_location_metadata(db, location_id, **upsert_kwargs)

    log.info("[stations] field update committed: id=%d", location_id)
    return {"success": True, "id": location_id}


# ─── GET /stations/charger-types ─────────────────────────────────────────────

@router.get("/charger-types")
async def get_charger_types(db: AsyncSession = Depends(get_db)):
    """All active charger types — used to populate the connector name dropdown."""
    rows = (await db.execute(
        select(EVChargerType.id, EVChargerType.name, EVChargerType.type)
        .where(EVChargerType.is_active == True)
        .order_by(EVChargerType.name)
    )).mappings().all()

    return [
        {"id": r["id"], "name": r["name"], "type": r["type"] or "AC"}
        for r in rows
    ]


# ─── GET /stations/networks ───────────────────────────────────────────────────

@router.get("/networks")
async def get_active_networks(db: AsyncSession = Depends(get_db)):
    """Active networks with contact mobile — used for network selector and contact auto-fill."""
    rows = (await db.execute(
        text("""
            SELECT id, name, COALESCE(mobile, '') AS mobile
            FROM networks
            WHERE is_active = true
            ORDER BY name
        """)
    )).mappings().all()

    return [
        {"id": r["id"], "name": r["name"], "mobile": r["mobile"]}
        for r in rows
    ]


# ─── GET /stations/submissions/export ────────────────────────────────────────

@router.get("/submissions/export")
async def export_station_submissions(
    status:    Optional[str] = Query(default=None),
    search:    Optional[str] = Query(default=None),
    from_date: Optional[str] = Query(default=None, alias="from"),
    to_date:   Optional[str] = Query(default=None, alias="to"),
    db: AsyncSession = Depends(get_db),
):
    where, params = _build_where(status, search, from_date, to_date)
    rows = (await db.execute(
        text(f"{_BASE_SELECT} {where} ORDER BY l.created_at DESC"),
        params,
    )).mappings().all()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "ID", "Station Name", "Station UUID", "Network", "Usage Type",
        "Address", "Latitude", "Longitude",
        "Customer Name", "Contact Number",
        "Status", "Submission Date", "Action Date",
        "Feedback / Rejection Reason",
    ])
    for r in rows:
        status_val = r["approval_status"]
        is_rejected = (status_val == "REJECTED")
        note = r["meta_note"] or ""
        writer.writerow([
            r["id"],
            r["name"],
            r["location_id"],
            r["network_name"] or "",
            _TYPE_MAP.get(r["type"], r["type"]),
            r["address"],
            r["latitude"],
            r["longitude"],
            r["user_name"] or "",
            r["station_contact"] or r["user_mobile"] or "",
            _STATUS_MAP.get(status_val, status_val),
            r["created_at"].strftime("%d %b %Y %H:%M") if r["created_at"] else "",
            (r["updated_at"].strftime("%d %b %Y %H:%M")
             if (status_val in {"APPROVED", "REJECTED"}) and r["updated_at"] else ""),
            note,
        ])

    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=station-submissions.csv"},
    )
