from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, UniqueConstraint
from sqlmodel import Field, SQLModel

# Codes are fixed (workflow logic keys off them, e.g. peak-season block lists,
# the annual-review carry-over always targets "annual", and the BCEA accrual
# rules key off "sick"/"family_responsibility"); display names + day counts are
# per-tenant editable. BCEA-defaults live in the seed endpoint, not here.
LEAVE_TYPE_CODES = [
    "annual", "sick", "family_responsibility", "personal", "unpaid", "other",
    "time_off_in_lieu",
]

# How entitlement accrues (Session 4d, decisions D3/D7). Replaces 4b's
# tracked_yearly bool, which could not express the sick cycle: it only knew
# "yearly quota" vs "not checked at all", so sick leave was recorded but never
# checked. The cycle always starts on the employee's hire_date, never on 1 Jan.
# credit_based (Session 4h) has no cycle at all: taking it spends time-off
# credits earned by working public holidays/Sundays (BCEA s16/s18), each with
# its own expiry — see models/time_off_credit.py.
ACCRUAL_CYCLE_12 = "cycle_12_months"    # annual, family, personal, other
ACCRUAL_CYCLE_36 = "cycle_36_months"    # sick only (BCEA s22): one 30-day pot
ACCRUAL_UNTRACKED = "untracked"         # unpaid: no quota by definition
ACCRUAL_CREDIT_BASED = "credit_based"   # time_off_in_lieu: spends earned credits
ACCRUAL_MODES = [ACCRUAL_CYCLE_12, ACCRUAL_CYCLE_36, ACCRUAL_UNTRACKED, ACCRUAL_CREDIT_BASED]


class LeaveType(SQLModel, table=True):
    __tablename__ = "leave_types"
    # One row per tenant+code: quotas may differ between tenant A and tenant B.
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_leave_type_tenant_code"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    code: str                                # see LEAVE_TYPE_CODES
    name_display: str

    # The contractual base entitlement per CYCLE, seeded into each new
    # LeavePolicy and editable per employee afterwards. Nullable: sick derives
    # its default from the tenant's working days (6 x days/week -> 30 or 36,
    # assumption A3) instead of carrying a fixed figure, and unpaid has no quota.
    default_days_per_cycle: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(5, 2), nullable=True)
    )
    allow_negative_balance: bool = Field(default=False)
    accrual_mode: str = Field(default=ACCRUAL_CYCLE_12)   # see ACCRUAL_MODES

    created_at: datetime = Field(default_factory=datetime.utcnow)
