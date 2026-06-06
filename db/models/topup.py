from decimal import Decimal
from typing import List, Optional

from sqlalchemy import Boolean, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import Base


class CreditType(Base):
    __tablename__ = "credit_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)


class Topup(Base):
    __tablename__ = "topups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    price_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=0)
    plan_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("plans.id"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    credits: Mapped[List["TopupCredit"]] = relationship("TopupCredit", back_populates="topup", lazy="select")


class TopupCredit(Base):
    __tablename__ = "topup_credits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    topup_id: Mapped[int] = mapped_column(Integer, ForeignKey("topups.id", ondelete="CASCADE"), nullable=False)
    credit_type_id: Mapped[int] = mapped_column(Integer, ForeignKey("credit_types.id"), nullable=False)
    no_of_credits: Mapped[int] = mapped_column(Integer, nullable=False)

    topup: Mapped["Topup"] = relationship("Topup", back_populates="credits")
    credit_type: Mapped["CreditType"] = relationship("CreditType", lazy="select")
