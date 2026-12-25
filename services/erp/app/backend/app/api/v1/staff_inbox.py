"""
Authenticated management side of the kiosk inbox (see api/v1/public.py for the
unauthenticated submission endpoint). Users triage items: link the right
employee, work them (typically by creating an on-behalf leave request), and
mark them done/dismissed. Since the 4f feedback round this page also hosts the
leave-approval queue — one consolidated "what needs a human" inbox.

Strictly tenant-bound (class 4), like the rest of the staff module — with ONE
documented exception: GET /summary reports for both tenants (decision the operator
2026-07-19, D17). Same reasoning as the cross-tenant absence layer from 4d: the
team helps out across companies, so "something is waiting at tenant B" must be
visible without switching.

D61 (2026-07-26) widened that exception from counts to counts PLUS the names of
the people who are waiting. the operator asked for it after using the dashboard tile:
a bare number told him nothing actionable. What still does not travel is the
substance of D17 — the leave type, the dates and the note stay inside the staff
module, because that is where the health information is. Everything else with
content remains tenant-scoped.
"""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.api.v1.deps import Permissions, current_user, user_permissions
from app.models.employee import Employee
from app.models.leave_request import LeaveRequest
from app.models.staff_inbox import INBOX_STATUSES, StaffInboxItem
from app.models.tenant import Tenant
from app.models.user import User

router = APIRouter(prefix="/staff/inbox", tags=["staff-inbox"])


class InboxItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Optional[str] = None
    matched_employee_id: Optional[int] = None


class InboxItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    submitted_name: str
    request_kind: str
    note: Optional[str]
    matched_employee_id: Optional[int]
    matched_employee_name: Optional[str]
    status: str
    resolved_by_user_id: Optional[int]
    resolved_at: Optional[datetime]
    created_at: datetime


async def _item_out(session: AsyncSession, item: StaffInboxItem) -> InboxItemOut:
    name = None
    if item.matched_employee_id:
        emp = await session.get(Employee, item.matched_employee_id)
        name = f"{emp.first_name} {emp.last_name}" if emp else None
    return InboxItemOut(**item.model_dump(), matched_employee_name=name)


class InboxSummaryPerson(BaseModel):
    """Who is waiting, not what for.

    D61 (the operator 2026-07-26) widens D17: the dashboard tile showed a bare number
    and told nobody anything, so it now names the people with something pending
    for BOTH companies. What travels is deliberately the minimum that makes the
    tile useful: a name, which company, and whether it is an approval or a kiosk
    report. NOT the leave type, the dates or the note — health information stays
    inside the staff module, which was the actual substance of D17.
    """
    model_config = ConfigDict(extra="forbid")
    name: str
    kind: str                        # "approval" | "kiosk"
    employee_id: Optional[int]       # absent for an untriaged kiosk submission
    tenant_id: int


class InboxSummaryTenant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int
    display_name: str
    pending_approvals: int   # submitted leave requests waiting for a decision
    new_kiosk_items: int     # untriaged kiosk submissions
    people: list[InboxSummaryPerson] = []


class InboxSummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenants: list[InboxSummaryTenant]


@router.get("/summary", response_model=InboxSummaryOut)
async def inbox_summary(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Per-company pending counts for BOTH tenants — the notification badge
    (staff nav + dashboard tile). Documented cross-tenant exception D17: numbers
    and company names only, nothing enumerable. Declared before /{item_id}-style
    routes purely by convention; methods don't collide.

    Session 12: "both tenants" now means both tenants the caller holds. The
    exception was about the ACTIVE-company filter, not about company rights."""
    tenants = [
        t
        for t in (await session.exec(select(Tenant).order_by(Tenant.display_name))).all()
        if perms.may_use_tenant(t.id)
    ]
    out = []
    for t in tenants:
        approvals = (await session.exec(
            select(func.count()).select_from(LeaveRequest)
            .join(Employee, LeaveRequest.employee_id == Employee.id)  # type: ignore[arg-type]
            .where(Employee.tenant_id == t.id, LeaveRequest.status == "submitted")
        )).one()
        kiosk = (await session.exec(
            select(func.count()).select_from(StaffInboxItem)
            .where(StaffInboxItem.tenant_id == t.id, StaffInboxItem.status == "new")
        )).one()

        # Names of the people behind those counts (D61). Only pending rows are
        # listed, so the tile never enumerates the workforce; it shows who is
        # actually waiting on someone.
        people: list[InboxSummaryPerson] = []
        waiting = (await session.exec(
            select(Employee.id, Employee.first_name, Employee.last_name)
            .join(LeaveRequest, LeaveRequest.employee_id == Employee.id)  # type: ignore[arg-type]
            .where(Employee.tenant_id == t.id, LeaveRequest.status == "submitted")
            .distinct()
        )).all()
        for emp_id, first, last in waiting:
            people.append(InboxSummaryPerson(
                name=f"{first} {last}".strip(), kind="approval",
                employee_id=emp_id, tenant_id=t.id,
            ))

        kiosk_rows = (await session.exec(
            select(StaffInboxItem.submitted_name, StaffInboxItem.matched_employee_id)
            .where(StaffInboxItem.tenant_id == t.id, StaffInboxItem.status == "new")
        )).all()
        for submitted_name, matched_id in kiosk_rows:
            people.append(InboxSummaryPerson(
                name=submitted_name, kind="kiosk",
                employee_id=matched_id, tenant_id=t.id,
            ))

        out.append(InboxSummaryTenant(
            tenant_id=t.id, display_name=t.display_name,
            pending_approvals=approvals, new_kiosk_items=kiosk, people=people,
        ))
    return InboxSummaryOut(tenants=out)


@router.get("", response_model=list[InboxItemOut])
async def list_inbox(
    status: Optional[str] = Query(default=None),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if status and status not in INBOX_STATUSES:
        raise HTTPException(400, f"Invalid status. Allowed: {INBOX_STATUSES}")
    query = select(StaffInboxItem).where(StaffInboxItem.tenant_id == user.default_tenant_id)
    if status:
        query = query.where(StaffInboxItem.status == status)
    result = await session.exec(query.order_by(StaffInboxItem.created_at.desc()))
    return [await _item_out(session, i) for i in result.all()]


@router.patch("/{item_id}", response_model=InboxItemOut)
async def update_inbox_item(
    item_id: int,
    body: InboxItemUpdate,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    item = await session.get(StaffInboxItem, item_id)
    if not item or item.tenant_id != user.default_tenant_id:
        raise HTTPException(404, "Inbox item not found")
    updates = body.model_dump(exclude_unset=True)
    if "status" in updates:
        if updates["status"] not in INBOX_STATUSES:
            raise HTTPException(400, f"Invalid status. Allowed: {INBOX_STATUSES}")
        if updates["status"] in ("done", "dismissed"):
            item.resolved_by_user_id = user.id
            item.resolved_at = datetime.utcnow()
        else:
            item.resolved_by_user_id = None
            item.resolved_at = None
    if "matched_employee_id" in updates and updates["matched_employee_id"] is not None:
        emp = await session.get(Employee, updates["matched_employee_id"])
        if not emp or emp.tenant_id != user.default_tenant_id:
            raise HTTPException(404, "Employee not found")
    for field, value in updates.items():
        setattr(item, field, value)
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return await _item_out(session, item)
