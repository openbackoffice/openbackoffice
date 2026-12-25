"""First run: the empty installation gets its first admin (NI-2 b).

    GET  /setup   public — {"needed": true} while no account exists, else false
    POST /setup   public — only while no account exists: admin, companies,
                  modules, time zone / currency / number format / holidays (b2)

Leitbild NI-0: whoever sets up a machine from the repo becomes the admin of a
fresh, empty installation and chooses what it is for. Until now the only way in
was a seed script that wrote two specific companies.

── Why this is safe to leave public ─────────────────────────────────────────

The route is open exactly while `users` is empty, and that is checked on the
server inside the same transaction that creates the account. Afterwards both
verbs answer as if setup were done (GET false, POST 409), for everyone, so it
is not a way to add a second admin to a running installation.

── Why a lock and not "count, then create" ──────────────────────────────────

Two browsers finishing the wizard in the same second would both count zero
users and both create an admin. `pg_advisory_xact_lock` serialises the two
transactions: the second waits until the first has committed, then counts one
and gets 409. The lock is released with the transaction, so there is nothing
to clean up. (The unique e-mail index alone would not do: two DIFFERENT
addresses would both succeed.)

── What is deliberately NOT here ────────────────────────────────────────────

No tokens are returned. The wizard signs in through the ordinary `/auth/login`
with the password it just sent, so there is one way to obtain a session, not
two. Company details (address, bank, logo) are not part of the payload either:
after signing in, the wizard shows the same Company settings form an admin uses
later, against the ordinary admin routes.

The installation ends "usable, unarmed" (N8): nothing here arms a channel.
"""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.instance import (
    RegionalIn,
    RegionalOptionsOut,
    apply_modules_cache,
    regional_options,
    save_modules,
)
from app import jurisdictions
from app.core import regional
from app.core.database import get_session
from app.core.instance import ALWAYS_ON_MODULES
from app.core.permissions import MODULES, PRESETS
from app.core.security import hash_password, password_strength_errors
from app.models.tenant import Tenant
from app.models.user import User
from app.models.user_permission import UserModulePermission
from app.services import tenant_admin

router = APIRouter(prefix="/setup", tags=["setup"])

#: Any constant works as long as nothing else takes the same advisory lock.
#: ASCII of "bf2setup" read as a big-endian int64.
SETUP_LOCK_KEY = 0x6266327365747570

#: The preset the first admin gets. `full_access` plus Marketing when the
#: installation runs it: PRESET_EXCLUDED keeps Marketing out of the broad
#: presets so that no SECOND person gains the power to mail every subscriber as
#: a side effect of a preset click. The installation's own first admin is the
#: person that rule protects the list for, not from.
FIRST_ADMIN_PRESET = "full_access"


class SetupModuleOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    always_on: bool


class SetupStatusOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    needed: bool
    #: The product's module registry, for the wizard's checkboxes, only
    #: while `needed`. It is the same list for every installation (it is in the
    #: repo), so it says nothing about THIS one; afterwards it is empty.
    modules: list[SetupModuleOut] = []
    #: NI-2 b2: what the regional step may offer — the product's lists, same
    #: reasoning as `modules`. None once the installation is set up.
    regional_options: Optional[RegionalOptionsOut] = None


class SetupAdminIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    email: EmailStr
    password: str = Field(max_length=256)


class SetupTenantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["company", "person"] = "company"
    display_name: str = Field(min_length=1, max_length=120)


class SetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    admin: SetupAdminIn
    #: What the wizard's profile step preselected from. Recorded nowhere: the
    #: profile only sets defaults (P), the module list below is the choice.
    profile: Literal["person", "company", "several"]
    tenants: list[SetupTenantIn] = Field(min_length=1, max_length=20)
    modules: list[str]
    #: NI-2 b2. Required: an installation that never chose would run on the
    #: neutral fallback (UTC, EUR) without anybody having decided that.
    regional: RegionalIn


class SetupOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    tenant_ids: list[int]
    modules: list[str]


async def _no_users(session: AsyncSession) -> bool:
    return (await session.exec(select(func.count()).select_from(User))).one() == 0


@router.get("", response_model=SetupStatusOut)
async def setup_status(session: AsyncSession = Depends(get_session)):
    """Yes or no — the login page asks this before anyone is signed in, so
    it must not describe the installation. The module registry rides along
    only while the answer is yes (see `SetupStatusOut.modules`)."""
    needed = await _no_users(session)
    # A read-only transaction, closed here rather than left to the teardown.
    await session.commit()
    modules = [
        SetupModuleOut(key=k, label=label, always_on=k in ALWAYS_ON_MODULES)
        for k, label in MODULES.items()
    ] if needed else []
    return SetupStatusOut(
        needed=needed, modules=modules,
        regional_options=regional_options() if needed else None,
    )


@router.post("", response_model=SetupOut, status_code=201)
async def run_setup(body: SetupIn, session: AsyncSession = Depends(get_session)):
    # Validation that needs no lock first, so a typo does not queue behind
    # another browser's transaction.
    errors = password_strength_errors(body.admin.password)
    if errors:
        raise HTTPException(400, f"Password needs: {', '.join(errors)}")
    unknown = sorted(set(body.modules) - set(MODULES))
    if unknown:
        raise HTTPException(422, f"Unknown module(s): {', '.join(unknown)}")
    regional_value = body.regional.to_value()

    await session.exec(select(func.pg_advisory_xact_lock(SETUP_LOCK_KEY)))
    if not await _no_users(session):
        await session.rollback()
        raise HTTPException(409, "This installation is already set up. Sign in instead.")

    admin = User(
        email=str(body.admin.email).strip(),
        name=body.admin.name.strip(),
        role="admin",
        role_preset=FIRST_ADMIN_PRESET,
        password_hash=hash_password(body.admin.password),
    )
    session.add(admin)
    await session.flush()

    tenant_ids: list[int] = []
    try:
        for spec in body.tenants:
            t = await tenant_admin.create(
                session, display_name=spec.display_name, kind=spec.kind, creator_id=admin.id,
            )
            tenant_ids.append(t.id)
    except tenant_admin.TenantRuleError as exc:
        await session.rollback()
        raise HTTPException(400, str(exc))
    admin.default_tenant_id = tenant_ids[0]
    # NI-4: the first-run proposal — a package for the installation's holiday
    # country, if one exists (ZA -> ZA). The details step that follows shows it
    # in Company settings, where the admin keeps or clears it.
    suggested = jurisdictions.suggest_for_holiday_country(regional_value.holiday_country)
    if suggested:
        for tid in tenant_ids:
            t = await session.get(Tenant, tid)
            t.jurisdiction = suggested
            session.add(t)

    rights = dict(PRESETS[FIRST_ADMIN_PRESET])
    if "marketing" in body.modules:
        rights["marketing"] = "manage"
    for module, level in rights.items():
        session.add(UserModulePermission(user_id=admin.id, module=module, level=level))

    await save_modules(session, body.modules, admin.id)
    await regional.save(session, regional_value, admin.id)
    await session.commit()
    apply_modules_cache(body.modules)
    regional.set_current(regional_value)
    return SetupOut(
        user_id=admin.id,
        tenant_ids=tenant_ids,
        modules=sorted(m for m in MODULES if m in set(body.modules) | ALWAYS_ON_MODULES),
    )
