"""
Unauthenticated kiosk endpoint (Session 4b — the operator’s QR-code idea).

A QR code in each coffee room points staff (already on the LAN WLAN) at a tiny
form: name, kind of request, note. Submissions land in a review INBOX — they
never write into the leave workflow directly, because anyone on the WLAN could
submit under any name. A human reviews each item and creates the real request
on-behalf. The tenant is carried in the QR URL (one code per site).

Hardening for an auth-less endpoint: strict field length caps, extra='forbid',
enum-checked kind, and a deliberately opaque response — it never reveals
whether the name matched an employee (no staff-list enumeration from the LAN).
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.employee import Employee
from app.models.staff_inbox import KIOSK_REQUEST_KINDS, StaffInboxItem
from app.models.tenant import Tenant

router = APIRouter(prefix="/public", tags=["public"])

# The last public route without a bucket of its own (fixed 24-PRE-2). Every
# other one got one in 16-B when the limiter was extracted; this one was written
# earlier and simply never came back into view.
#
# It needs one more than the read-only routes do, because it WRITES: each POST
# creates an inbox row, so an unthrottled script on the WLAN can fill the triage
# queue faster than a human can clear it and bury the real requests. The opaque
# response makes that worse rather than better — nothing about a flood looks
# different from ordinary use.
#
# 10/minute per address, deliberately tighter than the receipt link's 60: a
# person fills this form once and walks away, and unlike a till receipt there is
# no wifi NAT full of guests loading it at the same moment.
rate_limit = FixedWindowRateLimiter(
    max_requests=10,
    window_seconds=60,
    message="Too many submissions — please wait a minute and try again",
)


class KioskSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = PydField(min_length=2, max_length=120)
    request_kind: str
    note: Optional[str] = PydField(default=None, max_length=2000)


class KioskReceipt(BaseModel):
    """Opaque on purpose: no employee match info, no record id."""
    model_config = ConfigDict(extra="forbid")
    received: bool


@router.post(
    "/staff-inbox/{tenant_name}",
    response_model=KioskReceipt,
    status_code=201,
    dependencies=[Depends(rate_limit)],
)
async def kiosk_submit(
    tenant_name: str,
    body: KioskSubmission,
    session: AsyncSession = Depends(get_session),
):
    tenant = (await session.exec(
        select(Tenant).where(Tenant.name == tenant_name)
    )).first()
    if not tenant:
        raise HTTPException(404, "Unknown site")
    if body.request_kind not in KIOSK_REQUEST_KINDS:
        raise HTTPException(400, f"Invalid request_kind. Allowed: {KIOSK_REQUEST_KINDS}")

    # Name-match SUGGESTION only — set when exactly one active employee of this
    # tenant matches the typed name; ambiguity leaves it for human review.
    normalized = " ".join(body.name.split()).lower()
    matches = (await session.exec(
        select(Employee).where(
            Employee.tenant_id == tenant.id,
            Employee.is_active == True,  # noqa: E712
            func.lower(Employee.first_name + " " + Employee.last_name) == normalized,
        )
    )).all()

    item = StaffInboxItem(
        tenant_id=tenant.id,
        submitted_name=body.name.strip(),
        request_kind=body.request_kind,
        note=body.note,
        matched_employee_id=matches[0].id if len(matches) == 1 else None,
    )
    session.add(item)
    await session.commit()
    return KioskReceipt(received=True)
