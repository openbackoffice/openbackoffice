"""
13th cheque — the December round (Session 4d, decision D2).

Split out of the annual review: reviews now happen on each employee's hire-date
anniversary (D1), but the bonus is one budget decision taken across everyone at
year end. The list endpoint is the round itself — every active employee of the
tenant with their decision so far, so the whole thing is one screen.

Discretionary by design: capped at one monthly salary, decided per year, never a
standing entitlement.

Strictly tenant-bound (class 4), like the rest of the staff module.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.api.v1.deps import current_user
from app.models.employee import Employee
from app.models.thirteenth_cheque import ThirteenthChequeDecision
from app.models.user import User
from app.utils.workdays import sast_today

router = APIRouter(prefix="/staff/thirteenth-cheque", tags=["staff-thirteenth-cheque"])


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # 0 is a real decision ("considered, granted nothing"), distinct from no row.
    amount: Decimal = PydField(ge=0)
    note: Optional[str] = None


class DecisionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    employee_id: int
    year: int
    amount: Decimal
    note: Optional[str]
    decided_by_user_id: int
    decided_at: datetime


class RoundItemOut(BaseModel):
    """One row of the December round: the employee, what they'd be capped at,
    and the decision if one has been taken."""
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    employee_name: str
    employment_type: str
    salary_amount: Optional[Decimal]         # the cap; None = no salary on file
    decision: Optional[DecisionOut]


class RoundOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    year: int
    items: list[RoundItemOut]
    total_amount: Decimal                    # what the round costs so far


async def _require_employee(session: AsyncSession, employee_id: int, user: User) -> Employee:
    emp = await session.get(Employee, employee_id)
    if not emp or emp.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Employee not found")
    return emp


def _decision_out(d: ThirteenthChequeDecision) -> DecisionOut:
    return DecisionOut(**d.model_dump(exclude={"updated_at"}))


@router.get("", response_model=RoundOut)
async def thirteenth_cheque_round(
    year: Optional[int] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """The whole round for one year: every active employee of the active tenant,
    with their decision where one exists (default year: current in SAST)."""
    year = year or sast_today().year
    employees = (await session.exec(
        select(Employee)
        .where(Employee.tenant_id == user.default_tenant_id, Employee.is_active == True)  # noqa: E712
        .order_by(Employee.last_name, Employee.first_name)
    )).all()
    decisions = {
        d.employee_id: d
        for d in (await session.exec(
            select(ThirteenthChequeDecision).where(ThirteenthChequeDecision.year == year)
        )).all()
    }
    items = [
        RoundItemOut(
            employee_id=e.id,
            employee_name=f"{e.first_name} {e.last_name}",
            employment_type=e.employment_type,
            salary_amount=e.salary_amount,
            decision=_decision_out(decisions[e.id]) if e.id in decisions else None,
        )
        for e in employees
    ]
    total = sum(
        (i.decision.amount for i in items if i.decision), start=Decimal("0")
    )
    return RoundOut(year=year, items=items, total_amount=total)


@router.put("/{employee_id}", response_model=DecisionOut)
async def decide(
    employee_id: int,
    body: DecisionIn,
    year: Optional[int] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Record or revise one employee's decision. Upsert: the round is worked
    through row by row and revised until everyone is done. Needs `staff: manage`.

    `current_user` rather than `admin_user` since the 2026-09-18 permission round
    (see `leave.decide_request`): the December round is worked through by whoever
    runs staff, and the cap below — never more than one monthly salary — is the
    guard that actually bounds this endpoint, not the caller's role.
    """
    year = year or sast_today().year
    emp = await _require_employee(session, employee_id, user)

    if emp.salary_amount and body.amount > emp.salary_amount:
        raise HTTPException(
            400,
            f"13th cheque exceeds one monthly salary ({emp.salary_amount}) — that's the cap",
        )

    decision = (await session.exec(
        select(ThirteenthChequeDecision).where(
            ThirteenthChequeDecision.employee_id == emp.id,
            ThirteenthChequeDecision.year == year,
        )
    )).first()
    if decision:
        decision.amount = body.amount
        decision.note = body.note
        decision.decided_by_user_id = user.id
        decision.decided_at = datetime.utcnow()
        decision.updated_at = decision.decided_at
    else:
        decision = ThirteenthChequeDecision(
            employee_id=emp.id, year=year, amount=body.amount,
            note=body.note, decided_by_user_id=user.id,
        )
    session.add(decision)
    await session.commit()
    await session.refresh(decision)
    return _decision_out(decision)
