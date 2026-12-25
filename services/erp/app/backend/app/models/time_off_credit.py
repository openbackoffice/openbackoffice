from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

# Why the credit exists (Session 4h, D21). BCEA s18: public-holiday work is paid
# double OR normal pay plus paid time off; s16(3): Sunday work may likewise be
# compensated with paid time off by agreement. Both are converted at a flat
# 1 worked day = 1 credited day (D22) — always at or above the BCEA minimum
# (deliberately generous for the regular-Sunday case, where 0.5 would satisfy
# the Act). The money variants stay with the accountant; this table only records
# THAT the day was worked and what time credit it produced.
CREDIT_OCCASIONS = ["public_holiday", "sunday"]


class TimeOffCredit(SQLModel, table=True):
    """One worked public holiday/Sunday and the paid time off it earned.

    Deliberately NOT a leave-type quota (roadmap 4h): quotas forfeit at the
    employee's cycle end, credits expire per-credit — BCEA allows one month,
    extended to twelve by the written agreement in contract clause 4.1 (D23).
    Spending happens through a normal `time_off_in_lieu` leave request whose
    approval debits open credits earliest-expiry-first via TimeOffRedemption.

    Tenant binding: class 4 like the whole staff module — no tenant_id of its
    own, the employee's tenant is authoritative (same pattern as leave_requests).
    """
    __tablename__ = "time_off_credits"
    # One credit per employee per worked day: a second entry for the same date is
    # almost certainly a double capture — edit the existing one instead.
    __table_args__ = (
        UniqueConstraint("employee_id", "worked_on", name="uq_time_off_credit_employee_day"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)

    worked_on: date                          # the holiday/Sunday actually worked
    occasion: str                            # see CREDIT_OCCASIONS
    # Resolved server-side from the holidays library when occasion is
    # public_holiday — never client-supplied, so it cannot claim a day off that
    # wasn't one.
    holiday_name: Optional[str] = None

    # Flat 1:1 for a full day; part-day call-outs (a few hours of Airbnb
    # cleaning) are captured as fractions in 0.25 steps, capped at 1 per worked
    # day (D22 — the operator wants an hours-credit direction kept open).
    days: Decimal = Field(sa_column=Column(Numeric(4, 2), nullable=False))

    # Default worked_on + 12 months (contract clause 4.1); editable per credit
    # but never below the BCEA floor of one month after the worked day.
    expires_on: date

    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    # Admin-on-behalf is the only capture path — there is no attendance module,
    # one of the three ERP users records the worked day.
    created_by_user_id: int = Field(foreign_key="users.id")

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class TimeOffRedemption(SQLModel, table=True):
    """How much of one credit one approved leave request consumed.

    m:n with amounts: a request can drain several credits (earliest expiry
    first) and a credit can be nibbled by several half-day requests. Rows are
    written on approval and deleted when an approved request is cancelled —
    submitted requests reserve nothing (documented: cover is re-checked at
    approval time).
    """
    __tablename__ = "time_off_redemptions"
    __table_args__ = (
        UniqueConstraint(
            "credit_id", "leave_request_id",
            name="uq_time_off_redemption_credit_request",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    credit_id: int = Field(foreign_key="time_off_credits.id", index=True)
    leave_request_id: int = Field(foreign_key="leave_requests.id", index=True)

    days: Decimal = Field(sa_column=Column(Numeric(4, 2), nullable=False))

    created_at: datetime = Field(default_factory=datetime.utcnow)
