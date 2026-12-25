from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class ThirteenthChequeDecision(SQLModel, table=True):
    """The discretionary year-end bonus (SA: "13th cheque"), decided in December
    for every employee at once — one row per employee per CALENDAR year.

    Split out of AnnualReview in Session 4d (decision D2). Session 4b had it as a
    review outcome, which worked only while reviews were calendar-yearly. Reviews
    now happen on each employee's hire-date anniversary (D1), so an employee
    hired in March would have had their bonus decided nine months after their
    review — and someone hired in December would have had no review to hang it
    on at all. The two decisions have different rhythms and belong apart:
    the review is a conversation about one person, the bonus is one budget round
    across everyone.

    Discretionary is the whole point (4b): it is capped at one monthly salary and
    granted per year — never a standing entitlement. The employment contract must
    word it as voluntary for the same reason (Session 4e, clause 5.1).
    """
    __tablename__ = "thirteenth_cheque_decisions"
    __table_args__ = (
        UniqueConstraint("employee_id", "year", name="uq_thirteenth_cheque_employee_year"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)
    year: int = Field(index=True)

    # 0 is a real, recordable decision ("considered, granted nothing") and is
    # deliberately distinct from "no row yet" (not decided).
    amount: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(12, 2), nullable=False))
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    decided_by_user_id: int = Field(foreign_key="users.id")
    decided_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
