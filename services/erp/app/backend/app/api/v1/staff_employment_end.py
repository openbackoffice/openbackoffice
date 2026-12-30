"""End of employment (END-EMP-1): record it, correct it, undo it.

Strictly tenant-bound (class 4) like the rest of the staff module.
"""
from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import current_user
from app.api.v1.staff import EmployeeOut, _employee_out, _require_employee
from app.core.database import get_session
from app.core.timezone import business_today
from app.models.employee import TERMINATION_REASONS
from app.models.employee_document import EmployeeDocument
from app.models.tenant import Tenant
from app.models.user import User
from app.services import employee_updates, employment_end

router = APIRouter(prefix="/staff", tags=["staff-employment-end"])


class EmploymentEndIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    last_working_day: date
    #: Paid until, and the date on the certificate of service.
    employment_end_date: date
    reason: str                              # see TERMINATION_REASONS
    #: The signed agreement or letter. Filed as a document of the personnel
    #: file, so it shows on the Documents tab as well: one row, two surfaces.
    document_url: Optional[str] = None


class FinalLeaveOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    end_date: date
    #: False = no annual leave quota (casual, contractor): the rest is null.
    applies: bool
    cycle_start: Optional[date] = None
    entitled_days: Optional[Decimal] = None
    earned_days: Optional[Decimal] = None
    carry_over_days: Optional[Decimal] = None
    used_days: Optional[Decimal] = None
    outstanding_days: Optional[Decimal] = None
    approved_after_end: int = 0


@router.put("/employees/{employee_id}/employment-end", response_model=EmployeeOut)
async def set_employment_end(
    employee_id: int,
    body: EmploymentEndIn,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Set or correct the end. The record turns inactive the day after the
    employment ends, at once when that day has already passed."""
    emp = await _require_employee(session, employee_id, user)
    if body.reason not in TERMINATION_REASONS:
        raise HTTPException(400, f"reason must be one of {', '.join(TERMINATION_REASONS)}")
    if body.last_working_day > body.employment_end_date:
        raise HTTPException(400, "The last working day cannot be after the end of employment")
    if emp.hire_date and body.last_working_day < emp.hire_date:
        raise HTTPException(400, "The last working day cannot be before the hire date")
    url = (body.document_url or "").strip()
    # http(s) only, for the reason `add_document_link` gives.
    if url and not url.startswith(("https://", "http://")):
        raise HTTPException(400, "document_url must be an http(s) link")

    active = employment_end.active_with_end(emp, body.employment_end_date, business_today())
    await employee_updates.apply_employee_updates(session, emp, {
        "last_working_day": body.last_working_day,
        "employment_end_date": body.employment_end_date,
        "termination_reason": body.reason,
        "is_active": active,
    }, user)
    if url:
        session.add(EmployeeDocument(
            employee_id=emp.id, doc_type="termination",
            filename=f"End of employment {body.employment_end_date.isoformat()}",
            external_url=url, uploaded_by_user_id=user.id,
        ))
    await session.commit()
    await session.refresh(emp)
    return _employee_out(emp)


@router.delete("/employees/{employee_id}/employment-end", response_model=EmployeeOut)
async def undo_employment_end(
    employee_id: int,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Take the end back: the dates and the reason are cleared and the record is
    active again. A linked document stays in the file."""
    emp = await _require_employee(session, employee_id, user)
    if emp.employment_end_date is None:
        raise HTTPException(409, "No end of employment is recorded")
    await employee_updates.apply_employee_updates(session, emp, {
        "last_working_day": None,
        "employment_end_date": None,
        "termination_reason": None,
        "is_active": True,
    }, user)
    await session.commit()
    await session.refresh(emp)
    return _employee_out(emp)


@router.get("/employees/{employee_id}/final-leave", response_model=FinalLeaveOut)
async def get_final_leave(
    employee_id: int,
    end_date: date = Query(...),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Annual leave earned and not taken on `end_date`. A parameter rather than
    the stored date, so the dialog can show it before anything is saved."""
    emp = await _require_employee(session, employee_id, user)
    tenant = await session.get(Tenant, emp.tenant_id)
    final = await employment_end.final_leave(session, emp, tenant, end_date)
    if final is None:
        return FinalLeaveOut(end_date=end_date, applies=False)
    return FinalLeaveOut(
        end_date=end_date, applies=True, cycle_start=final.cycle_start,
        entitled_days=final.entitled, earned_days=final.earned,
        carry_over_days=final.carry_over, used_days=final.used,
        outstanding_days=final.outstanding, approved_after_end=final.approved_after_end,
    )
