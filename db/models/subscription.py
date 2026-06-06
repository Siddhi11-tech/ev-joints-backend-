from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import Base

if TYPE_CHECKING:
    from .plan import Plan, PlanPrice


class TrialConfiguration(Base):
    __tablename__ = "trial_configuration"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class TrialGrant(Base):
    __tablename__ = "trial_grants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trial_configuration_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trial_configuration.id"), nullable=False
    )
    plan_id: Mapped[int] = mapped_column(Integer, nullable=False)
    credit_type_id: Mapped[int] = mapped_column(Integer, nullable=False)
    no_of_credits: Mapped[int] = mapped_column(Integer, nullable=False)


class Subscription(Base):
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, ForeignKey("plans.id"), nullable=False)
    plan_price_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("plan_prices.id"))
    order_id: Mapped[Optional[int]] = mapped_column(Integer)
    trial_configuration_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("trial_configuration.id")
    )
    duration_type: Mapped[str] = mapped_column(String(50), nullable=False)
    start_date: Mapped[Optional[date]] = mapped_column(Date)
    end_date: Mapped[Optional[date]] = mapped_column(Date)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_trial: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="active")
    renewed_from_subscription_id: Mapped[Optional[int]] = mapped_column(Integer)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())

    plan: Mapped["Plan"] = relationship("Plan", back_populates="subscriptions")
    plan_price: Mapped[Optional["PlanPrice"]] = relationship("PlanPrice", lazy="select")
