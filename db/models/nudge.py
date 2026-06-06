from datetime import datetime
from typing import Any, Optional

from sqlalchemy import Boolean, DateTime, Integer, JSON, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class SubscriptionNudge(Base):
    __tablename__ = "subscription_nudges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nudge_type: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    title: Mapped[Optional[str]] = mapped_column(Text)
    message: Mapped[Optional[str]] = mapped_column(Text)
    cta_label: Mapped[Optional[str]] = mapped_column(String(255))
    cta_action: Mapped[str] = mapped_column(String(50), nullable=False, default="upgrade")
    custom_url: Mapped[Optional[str]] = mapped_column(Text)
    target_plan_id: Mapped[Optional[str]] = mapped_column(String(50))
    target_user_states: Mapped[Optional[Any]] = mapped_column(JSON, default=list)
    updated_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    created_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), server_default=func.now())
