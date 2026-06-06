from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class EVChargerType(Base):
    """EV connector charger types (charger_types table). Distinct from subscription CreditType."""
    __tablename__ = "charger_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[Optional[str]] = mapped_column(Text)  # ChargerType enum: AC / DC
    min_power: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    max_power: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Evse(Base):
    __tablename__ = "evses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    evse_id: Mapped[str] = mapped_column(Text, nullable=False)
    uid: Mapped[str] = mapped_column(Text, nullable=False)
    location_id: Mapped[int] = mapped_column(Integer, ForeignKey("locations.id"), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class EVConnector(Base):
    """EV charging connectors (connectors table). Distinct from subscription topup_credits."""
    __tablename__ = "connectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    connector_id: Mapped[str] = mapped_column(Text, nullable=False)
    charger_type_id: Mapped[int] = mapped_column(Integer, ForeignKey("charger_types.id"), nullable=False)
    price_per_kwh: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    max_power: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    max_voltage: Mapped[Optional[float]] = mapped_column(Float)
    max_amperage: Mapped[Optional[float]] = mapped_column(Float)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    no_of_connectors: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    evse_id: Mapped[int] = mapped_column(Integer, ForeignKey("evses.id"), nullable=False)


class LocationHours(Base):
    __tablename__ = "location_hours"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    location_id: Mapped[int] = mapped_column(Integer, ForeignKey("locations.id"), nullable=False)
    twenty_four_seven: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class RegularHours(Base):
    __tablename__ = "regular_hours"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    location_hours_id: Mapped[int] = mapped_column(Integer, ForeignKey("location_hours.id"), nullable=False)
    weekday: Mapped[str] = mapped_column(Text, nullable=False)
    period_begin: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class LocationMetadata(Base):
    __tablename__ = "location_metadata"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    location_id: Mapped[int] = mapped_column(Integer, ForeignKey("locations.id"), nullable=False)
    mobile: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[Optional[str]] = mapped_column(Text)
    is_disabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
