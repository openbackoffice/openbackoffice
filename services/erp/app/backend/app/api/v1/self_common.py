"""
Token mechanics shared by every /self flow (moved here in Session 26).

These two functions were inline in `self_service.py` while there was one module
of magic-link routes. Session 26 added a second (the onboarding wizard, big
enough to deserve its own file), and the one thing that must not happen is two
copies of the rule that decides whether a link is alive: a link's state is the
whole authentication story on these routes, and a second implementation is a
second place for it to drift.

THE STATE ORDER IS LOAD-BEARING, not stylistic:

    revoked  ->  used  ->  expired  ->  employee still active?

`used` is checked before `expires_at`, so a CONSUMED link never becomes
"expired". That matters for what the context endpoint may say: a used link keeps
answering "already submitted", forever, and must therefore never carry data.

And the last step is why a deactivated employee kills their own links: the link
outlived its subject.
"""
from datetime import datetime
from typing import Optional

from fastapi import HTTPException
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.security import hash_reset_token
from app.models.employee import Employee
from app.models.staff_access_token import StaffAccessToken
from app.models.tenant import Tenant


async def resolve_token(
    session: AsyncSession, raw_token: str
) -> tuple[Optional[StaffAccessToken], str, Optional[Employee]]:
    """(token, state, employee). Unknown token -> 404 (opaque). A token whose
    employee has been deactivated counts as revoked — the link outlived its
    subject."""
    token = (await session.exec(
        select(StaffAccessToken).where(
            StaffAccessToken.token_hash == hash_reset_token(raw_token)
        )
    )).first()
    if not token:
        raise HTTPException(404, "This link is not valid")
    if token.revoked_at:
        return token, "revoked", None
    if token.used_at:
        return token, "used", None
    if datetime.utcnow() > token.expires_at:
        return token, "expired", None
    employee = await session.get(Employee, token.employee_id)
    if not employee or not employee.is_active:
        return token, "revoked", None
    return token, "active", employee


async def require_active_token(
    session: AsyncSession, raw_token: str, purpose: str
) -> tuple[StaffAccessToken, Employee, Tenant]:
    """The gate on every WRITE route. Dead link -> 410, wrong purpose -> 404.

    Order matters and is fixed: liveness first, then purpose. A caller holding a
    dead leave link that they point at an onboarding route gets 410 ("ask for a
    new one"), not 404 — the honest answer is that their link is finished, and
    the purpose of a link they legitimately hold is not a secret from them.
    """
    token, state, employee = await resolve_token(session, raw_token)
    if state != "active":
        # 410 Gone: the link existed but is no longer usable. The context GET is
        # the friendly path; writes just refuse.
        raise HTTPException(410, "This link is no longer active — please ask the office for a new one")
    if token.purpose != purpose:
        raise HTTPException(404, "This link is not valid")
    tenant = await session.get(Tenant, employee.tenant_id)
    if not tenant:
        raise HTTPException(404, "This link is not valid")
    return token, employee, tenant
