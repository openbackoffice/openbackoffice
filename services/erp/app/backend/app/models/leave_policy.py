from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel


class LeavePolicy(SQLModel, table=True):
    """Per employee + leave type + LEAVE CYCLE: the entitlement and its usage.

    The cycle is the employee's own — it runs from hire_date, not from 1 January
    (Session 4d, BCEA-literal: "21 working days per leave cycle (12 months)").
    Session 4b/4c keyed this table on a calendar `year`, which contradicted the
    contract template; see docs/ROADMAP-STAFF-PHASE2.md.

    Rows are created lazily (on first check/approval or via the balance
    endpoint), seeded from LeaveType.default_days_per_cycle — and entitled_days
    stays editable per employee afterwards (the operator: quotas are contract-
    negotiable). Casuals / contractors never get rows: their absences are
    recorded but quota-exempt (everything is priced into the daily rate).

    entitled_days is the contractual BASE. It is not the same as what the
    employee may actually take right now: the sick 1/26 cap and the family
    4-month qualifying period are applied on top, on read, by leave_balance —
    they gate availability without rewriting the negotiated figure.
    """
    __tablename__ = "leave_policies"
    __table_args__ = (
        UniqueConstraint(
            "employee_id", "leave_type_id", "cycle_start",
            name="uq_leave_policy_employee_type_cycle",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    employee_id: int = Field(foreign_key="employees.id", index=True)
    leave_type_id: int = Field(foreign_key="leave_types.id")

    # Both inclusive, derived from employee.hire_date via services/leave_cycles.
    # Stored rather than recomputed so that a later hire_date correction cannot
    # silently re-bucket historic usage — it surfaces as a mismatch instead.
    cycle_start: date = Field(index=True)
    cycle_end: date

    entitled_days: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(5, 2), nullable=False))
    used_days: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(5, 2), nullable=False))
    # Default 0 = unused days FORFEIT at cycle end (the operator’s rule). A carry-over
    # is only ever granted as an explicit annual-review outcome, which writes it
    # here on the incoming cycle.
    carry_over_from_previous: Decimal = Field(default=Decimal("0"), sa_column=Column(Numeric(5, 2), nullable=False))

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
