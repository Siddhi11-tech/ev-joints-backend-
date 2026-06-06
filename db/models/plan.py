from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, Numeric, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import Base

if TYPE_CHECKING:
    from .subscription import Subscription


class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    plan_type: Mapped[str] = mapped_column(String(50), nullable=False, default="subscription")
    early_access: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())

    prices: Mapped[List["PlanPrice"]] = relationship("PlanPrice", back_populates="plan", lazy="select")
    features: Mapped[List["PlanFeature"]] = relationship("PlanFeature", back_populates="plan", lazy="select")
    subscriptions: Mapped[List["Subscription"]] = relationship("Subscription", back_populates="plan", lazy="select")


class PlanPrice(Base):
    __tablename__ = "plan_prices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id", ondelete="CASCADE"), nullable=False)
    duration_type: Mapped[str] = mapped_column(String(50), nullable=False)
    price_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    plan: Mapped["Plan"] = relationship("Plan", back_populates="prices")
    credits: Mapped[List["PlanCredit"]] = relationship("PlanCredit", back_populates="plan_price", lazy="select")


class PlanCredit(Base):
    __tablename__ = "plan_credits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_price_id: Mapped[int] = mapped_column(Integer, ForeignKey("plan_prices.id", ondelete="CASCADE"), nullable=False)
    credit_type_id: Mapped[int] = mapped_column(Integer, nullable=False)
    no_of_credits: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    plan_price: Mapped["PlanPrice"] = relationship("PlanPrice", back_populates="credits")


class Feature(Base):
    __tablename__ = "features"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    name: Mapped[Optional[str]] = mapped_column(String(255))
    description: Mapped[Optional[str]] = mapped_column(Text)

    plan_features: Mapped[List["PlanFeature"]] = relationship("PlanFeature", back_populates="feature", lazy="select")


class PlanFeature(Base):
    __tablename__ = "plan_features"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id", ondelete="CASCADE"), nullable=False)
    feature_id: Mapped[int] = mapped_column(Integer, ForeignKey("features.id", ondelete="CASCADE"), nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    plan: Mapped["Plan"] = relationship("Plan", back_populates="features")
    feature: Mapped["Feature"] = relationship("Feature", back_populates="plan_features")
