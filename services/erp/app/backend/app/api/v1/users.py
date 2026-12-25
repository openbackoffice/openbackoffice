import logging
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query as PydQuery, UploadFile
from pydantic import BaseModel, ConfigDict, EmailStr, Field as PydField
from sqlalchemy import delete as sa_delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.instance import disabled_modules
from app.core.permissions import (
    LEVELS,
    MODULES,
    PRESET_DESCRIPTIONS,
    PRESET_LABELS,
    PRESETS,
    is_valid_level,
    is_valid_module,
    nav_hidden_default_for,
)
from app.core.security import (
    generate_reset_token,
    hash_password,
    hash_reset_token,
    password_strength_errors,
    verify_password,
)
from app.models.employee import Employee
from app.models.tenant import Tenant
from app.models.user import User
from app.models.user_permission import UserModulePermission, UserTenantPermission
from app.api.v1.change_log import MAX_PAGE, ChangeLogPageOut, load_page
from app.api.v1.deps import Permissions, admin_user, current_user, user_permissions
from app.api.v1.auth import UserOut
from app.models.change_log import ENTITY_PERMISSIONS, ChangeLogEntry
from app.services import (
    change_log,
    identity_sync,
    invitation_template,
    system_email,
    tenant_crm,
)
from app.services.email import INVITATION_EXPIRES_DAYS, send_invitation_email
from app.services.uploads import avatar_url, save_avatar
from app.services.user_profile import sync_user_to_crm
from app.services.user_purge import build_purge_plan, purge_user_references

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["users"])


class UserAdminOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    email: str
    name: str
    role: str
    default_tenant_id: Optional[int]
    is_active: bool
    avatar_url: Optional[str]
    created_at: datetime
    #: Whether this account has a second factor (SEC-2FA). The FACT only, and
    #: there is no endpoint anywhere that lets an admin change it: a reset button
    #: here would be one account that can strip every second factor in the
    #: system, reachable from outside once the tunnel opens (the operator 2026-08-07).
    #: The way back into a locked-out account is break-glass on the box.
    totp_enabled: bool = False


class UserCreate(BaseModel):
    """Creating a user and giving them rights is ONE step (the operator, 2026-07-25).

    The permission fields are optional: omitted, the account is created with no
    modules and only its own company (deny by default, D45). Supplied, they are
    applied in the same transaction — an admin should not have to create an
    account, find it in the list, and remember to come back for the rights.
    """

    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    name: str
    role: Literal["admin", "user"] = "user"
    default_tenant_id: int
    #: Optional since 24-PRE-2: with `send_invitation`, the new colleague sets
    #: their own and the admin never handles a password at all. Exactly one of
    #: the two must be supplied — an account with neither could not be signed
    #: into and nobody would be told why.
    password: Optional[str] = None
    #: Send a welcome mail with a set-your-password link instead of assigning a
    #: password here.
    send_invitation: bool = False
    role_preset: Optional[str] = None
    modules: Optional[dict[str, str]] = None
    tenant_ids: Optional[list[int]] = None
    #: Which company cards list this login as staff in the CRM (D169). NOT the
    #: same axis as `tenant_ids`: the operator holds rights at both companies and is
    #: listed only at tenant A, a colleague is listed at both. Rights answer "what may
    #: this login open", a listing answers "who works here".
    crm_staff_tenant_ids: Optional[list[int]] = None


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = None
    email: Optional[EmailStr] = None
    role: Optional[Literal["admin", "user"]] = None
    default_tenant_id: Optional[int] = None
    is_active: Optional[bool] = None


class SetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_password: str


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str
    new_password: str


class TenantSwitchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: int


class ProfileUpdateRequest(BaseModel):
    """Everything a user maintains about themself. Empty string clears a field.

    Name, email and role stay admin-only (Session 2.8 decision) — those are
    identity, not contact detail.

    Two homes, one form (D52, 2026-07-25): `job_title` and `phone` are columns
    on `users` because the mail signature renders from them, while the rest are
    written to the linked CRM person so the team directory and the contact list
    are the same records. `phone` goes to both — it is the one field the
    signature and the directory share, and keeping the signature reading its own
    column avoids a join on every outgoing mail.
    """
    model_config = ConfigDict(extra="forbid")
    job_title: Optional[str] = None
    phone: Optional[str] = None
    # Written to the linked person (services/user_profile.PROFILE_FIELDS).
    phone_secondary: Optional[str] = None
    secondary_email: Optional[str] = None
    birthday: Optional[date] = None
    show_birthday_in_calendar: Optional[bool] = None
    address: Optional[str] = None


class AppearanceUpdateRequest(BaseModel):
    """How this user wants the app painted (14-D).

    Separate from ProfileUpdateRequest on purpose: that form is contact detail
    and syncs to a CRM person (D52), while this is a rendering preference that
    belongs to nobody but the login. Sharing an endpoint would have meant the
    theme switch running the CRM sync on every click.

    Both fields are `Literal` rather than free strings/ints, so an unknown theme
    or a 500% scale is a 422 at the door instead of an unreadable screen that
    only a database edit can undo.
    """
    model_config = ConfigDict(extra="forbid")
    theme: Optional[Literal["dark", "light"]] = None
    text_scale: Optional[Literal[100, 115, 125, 150]] = None
    #: Inactivity logout in minutes; 0 means OFF (FB10 Teil 2b).
    #:
    #: Zero rather than null for "off", because null already means "this request
    #: does not touch the setting" everywhere else in this payload — the same
    #: reason `nav_order` uses an empty list for "back to default". Values below
    #: 15 are not offered: the tick runs once a minute, so anything shorter
    #: promises a precision the timer does not have.
    auto_logout_minutes: Optional[Literal[0, 15, 30, 60]] = None
    #: Sidebar order as nav paths (22-B feedback round). Deliberately NOT
    #: validated against a list of known paths: the frontend owns which entries
    #: exist, and a stale path costs nothing because ordering tolerates both
    #: unknown and missing entries. Capped so it cannot be used as storage.
    nav_order: Optional[list[str]] = PydField(default=None, max_length=40)
    #: Hidden sidebar entries as nav paths (FB6). Same reasoning as `nav_order`:
    #: unvalidated against a path list, capped so it cannot become storage.
    #:
    #: The null/empty distinction is load-bearing and therefore explicit: this
    #: endpoint cannot express "back to the role default" by sending `null`
    #: (a null field means "leave unchanged" everywhere in this schema), so the
    #: reset has its own flag below. Without it, a user who wanted the default
    #: back could only approximate it by hand — and would then be pinned to
    #: today's default forever.
    nav_hidden: Optional[list[str]] = PydField(default=None, max_length=40)
    #: True clears `nav_hidden` back to NULL — "follow my role's default again".
    nav_hidden_reset: bool = False


def _user_admin_out(u: User) -> UserAdminOut:
    return UserAdminOut(
        id=u.id, email=u.email, name=u.name, role=u.role,
        default_tenant_id=u.default_tenant_id, is_active=u.is_active,
        avatar_url=avatar_url(u.avatar_path), created_at=u.created_at,
        totp_enabled=u.totp_enabled_at is not None,
    )


def _user_out(u: User, perms: Permissions) -> UserOut:
    """Same shape as GET /auth/me, permissions included.

    The permissions are NOT optional here: the frontend replaces its whole user
    object with whatever these endpoints return, so leaving them out would strip
    a user of every module the moment they switch company or edit their profile.
    """
    return UserOut(
        id=u.id, email=u.email, name=u.name, role=u.role,
        default_tenant_id=u.default_tenant_id, avatar_url=avatar_url(u.avatar_path),
        job_title=u.job_title, phone=u.phone,
        modules=perms.modules,
        allowed_tenant_ids=sorted(perms.tenant_ids),
        modules_switched_off=disabled_modules(),
        employee_ids=list(perms.employee_ids),
        person_id=u.person_id,
        theme=u.theme,
        text_scale=u.text_scale,
        auto_logout_minutes=u.auto_logout_minutes,
        nav_order=u.nav_order,
        nav_hidden=u.nav_hidden,
        nav_hidden_default=nav_hidden_default_for(u.role_preset),
    )


# ── Self-service ─────────────────────────────────────────────────────────────
# Declared BEFORE the /{user_id}... admin routes on purpose: FastAPI/Starlette
# matches routes in registration order using plain string segments (the `int`
# type hint on user_id is validated only *after* a route already matched, it
# is not consulted during route selection) — if /{user_id}/password came first,
# a request to /users/me/password would match it with user_id="me" and hit the
# admin-only dependency instead. Same category of bug as the React-Router
# /new-vs-/:id lesson already in this project's history, backend-side this time.

@router.put("/me/password")
async def change_own_password(
    body: ChangePasswordRequest,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if not user.password_hash or not verify_password(body.current_password, user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    errors = password_strength_errors(body.new_password)
    if errors:
        raise HTTPException(400, f"Password needs: {', '.join(errors)}")

    user.password_hash = hash_password(body.new_password)
    user.refresh_token_hash = None  # force re-login on all sessions
    session.add(user)
    await session.commit()
    return {"ok": True}


@router.post("/me/avatar")
async def upload_own_avatar(
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    filename = await save_avatar(user.id, file, user.avatar_path)
    user.avatar_path = filename
    session.add(user)
    await session.commit()
    return {"avatar_url": avatar_url(filename)}


@router.patch("/me/profile", response_model=UserOut)
async def update_own_profile(
    body: ProfileUpdateRequest,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Update own contact details.

    `job_title`/`phone` stay on the user (the mail signature renders from them,
    services/mail_smtp.render_signature). Everything else lands on the CRM
    person behind this login, which is created on the first save — D52, so the
    team can look each other up in the same place they look up anyone else.
    """
    updates = {}
    for field, value in body.model_dump(exclude_unset=True).items():
        # Normalize empty/whitespace strings to NULL so the signature renderer
        # skips the line instead of printing blanks.
        cleaned = value.strip() if isinstance(value, str) else value
        updates[field] = cleaned if cleaned != "" else None

    for field in ("job_title", "phone"):
        if field in updates:
            setattr(user, field, updates[field])
    session.add(user)

    # `phone` is deliberately passed on as well: the signature reads the user
    # column, the directory reads the person, and a colleague looking up a
    # number should not find a stale one.
    person = await sync_user_to_crm(user, session, updates)
    # …and on to the personnel file, if this login has one (2026-08-07). This is
    # the leg the operator’s complaint was really about: someone moving house updates
    # their profile, and the address the employment contract prints comes out of
    # the staff record. Without this the document keeps the old one for years.
    await session.flush()  # a first-time person needs its id before the push
    await identity_sync.push_from_person(session, person, updates.keys())
    await session.commit()
    await session.refresh(user)
    logger.info("profile of user %s synced to person %s", user.id, person.id)
    return _user_out(user, perms)


@router.patch("/me/appearance", response_model=UserOut)
async def update_own_appearance(
    body: AppearanceUpdateRequest,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Set own theme and/or text scale.

    Returns the full user for the same reason `_user_out` documents: the
    frontend swaps its whole user object for whatever comes back, so a partial
    shape here would silently strip permissions.

    No module gate — appearance is available to every login, including the
    `/me`-only employee accounts from D47 who have no module at all.
    """
    if body.theme is not None:
        user.theme = body.theme
    if body.text_scale is not None:
        user.text_scale = body.text_scale
    if body.auto_logout_minutes is not None:
        user.auto_logout_minutes = body.auto_logout_minutes or None
    if body.nav_order is not None:
        # An empty list means "back to the default order", which reads more
        # naturally than requiring an explicit null.
        user.nav_order = body.nav_order or None
    if body.nav_hidden_reset:
        # Checked BEFORE `nav_hidden`, so a client that sends both gets the
        # reset — the more conservative of the two, and the one a person
        # pressing "use my role's default" means.
        user.nav_hidden = None
    elif body.nav_hidden is not None:
        # An empty list is KEPT here, unlike `nav_order` above: "I decided, show
        # everything" and "I never decided" are different states, and collapsing
        # them would silently re-apply the role default to somebody who had just
        # unhidden the last entry.
        user.nav_hidden = body.nav_hidden
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return _user_out(user, perms)


@router.patch("/me/tenant", response_model=UserOut)
async def switch_tenant(
    body: TenantSwitchRequest,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    if not await session.get(Tenant, body.tenant_id):
        raise HTTPException(404, "Tenant not found")
    # Session 12 keeps one invariant that the whole tenant axis rests on: the
    # ACTIVE company is always one the user may work in. The tenant-bound
    # modules (Finance lists, Staff, Bank) filter on default_tenant_id and would
    # otherwise serve a company the rights model says is off limits.
    if not perms.may_use_tenant(body.tenant_id):
        raise HTTPException(403, "You do not have access to this company")
    user.default_tenant_id = body.tenant_id
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return _user_out(user, perms)


# ── Permissions (Session 12) ────────────────────────────────────────────────
# Declared before the /{user_id} admin routes for the same route-matching reason
# documented above: /users/permission-registry must not be read as user_id.

class ModuleInfoOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str


class PresetInfoOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    label: str
    description: str
    modules: dict[str, str]


class PermissionRegistryOut(BaseModel):
    """The registry the ADMIN UI renders from. Same source as the backend gate
    (app/core/permissions.py), so the checkboxes can never drift from what the
    server actually enforces."""

    model_config = ConfigDict(extra="forbid")
    modules: list[ModuleInfoOut]
    levels: list[str]
    presets: list[PresetInfoOut]


class EmployeeLinkOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    employee_id: int
    tenant_id: int
    full_name: str
    position: Optional[str]
    #: FB6. The three places that RESOLVE the self-service area all filter on
    #: `is_active` (`permission_loading`, `_own_employee`, `my_staff_records`).
    #: This query deliberately does not — it answers a different question. The
    #: admin dialog asks "what is linked here", and hiding a link to a
    #: deactivated record would delete the one explanation for "My page is
    #: empty although I linked it". So it is reported instead of filtered.
    is_active: bool


class UserPermissionsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    role_preset: Optional[str]
    modules: dict[str, str]
    tenant_ids: list[int]
    default_tenant_id: Optional[int]
    #: Personnel records this login IS — drives the /me self-service area.
    employee_links: list[EmployeeLinkOut]
    #: Company cards that list this login as staff in the CRM (D169). Derived
    #: from the relationship rows, never stored twice.
    crm_staff_tenant_ids: list[int] = []
    #: Listings that were KEPT although unticked, because they carry dates or
    #: notes (see tenant_crm.remove_membership). Surfaced so the screen never
    #: claims a removal it did not perform.
    crm_staff_warnings: list[str] = []


class UserPermissionsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Label only; applying a preset in the UI pre-fills `modules`, it is not
    #: consulted when a request is checked.
    role_preset: Optional[str] = None
    modules: dict[str, str]
    tenant_ids: list[int]
    #: CRM staff listings (D169). Unlike the two axes above this one is
    #: OPTIONAL, and the difference is deliberate: omitted means "leave the
    #: listings alone", `[]` means "list them nowhere". Making it required would
    #: turn every rights edit from a caller that predates this field into a
    #: silent un-listing. Same `model_fields_set` reasoning as D138.
    crm_staff_tenant_ids: Optional[list[int]] = None


@router.get("/change-log", response_model=ChangeLogPageOut)
async def rights_change_log(
    user_id: Optional[int] = None,
    limit: int = PydQuery(default=50, ge=1, le=MAX_PAGE),
    offset: int = PydQuery(default=0, ge=0),
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Who changed whose rights, and what they were before.

    The entity type is FIXED, not a parameter, and that is the whole boundary:
    the same table also holds bank and pay history, and `role == "admin"` is not
    a general key in this app (architecture.md, section 4). An admin who does not
    hold Staff reads rights changes here and personnel changes nowhere. Making
    the filter a query parameter would have handed them the second half for the
    cost of typing it.

    Declared before the `/{user_id}/...` routes for the route-matching reason the
    self-service block above documents.
    """
    conditions = [ChangeLogEntry.entity_type == ENTITY_PERMISSIONS]
    if user_id is not None:
        conditions.append(ChangeLogEntry.entity_id == user_id)
    return await load_page(session, conditions=conditions, limit=limit, offset=offset)


@router.get("/permission-registry", response_model=PermissionRegistryOut)
async def permission_registry(admin: User = Depends(admin_user)):
    return PermissionRegistryOut(
        modules=[ModuleInfoOut(key=key, label=label) for key, label in MODULES.items()],
        levels=list(LEVELS),
        presets=[
            PresetInfoOut(
                key=key,
                label=PRESET_LABELS[key],
                description=PRESET_DESCRIPTIONS[key],
                modules=modules,
            )
            for key, modules in PRESETS.items()
        ],
    )


async def _permissions_out(
    target: User, session: AsyncSession, crm_staff_warnings: Optional[list[str]] = None
) -> UserPermissionsOut:
    module_rows = (await session.exec(
        select(UserModulePermission).where(UserModulePermission.user_id == target.id)
    )).all()
    tenant_rows = (await session.exec(
        select(UserTenantPermission).where(UserTenantPermission.user_id == target.id)
    )).all()
    employees = (await session.exec(
        select(Employee).where(Employee.user_account_id == target.id)
    )).all()
    return UserPermissionsOut(
        user_id=target.id,
        role_preset=target.role_preset,
        modules={r.module: r.level for r in module_rows if r.module in MODULES},
        tenant_ids=sorted(r.tenant_id for r in tenant_rows),
        default_tenant_id=target.default_tenant_id,
        employee_links=[
            EmployeeLinkOut(
                employee_id=e.id,
                tenant_id=e.tenant_id,
                full_name=f"{e.first_name} {e.last_name}".strip(),
                position=e.position,
                is_active=e.is_active,
            )
            for e in employees
        ],
        crm_staff_tenant_ids=await tenant_crm.user_staff_tenant_ids(session, target),
        crm_staff_warnings=crm_staff_warnings or [],
    )


async def _validate_permission_payload(
    session: AsyncSession,
    modules: dict[str, str],
    tenant_ids: list[int],
    role_preset: Optional[str],
) -> list[int]:
    """Shared by create-with-rights and the permission editor, so both reject the
    same payloads. Returns the de-duplicated, sorted company list."""
    for module, level in modules.items():
        if not is_valid_module(module):
            raise HTTPException(422, f"Unknown module: {module}")
        if not is_valid_level(level):
            raise HTTPException(422, f"Level must be one of: {', '.join(LEVELS)}")
    if role_preset is not None and role_preset not in PRESETS:
        raise HTTPException(422, f"Unknown preset: {role_preset}")

    resolved = sorted(set(tenant_ids))
    for tenant_id in resolved:
        if not await session.get(Tenant, tenant_id):
            raise HTTPException(404, f"Tenant not found: {tenant_id}")
    return resolved


@router.get("/{user_id}/permissions", response_model=UserPermissionsOut)
async def get_user_permissions(
    user_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    target = await session.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    return await _permissions_out(target, session)


@router.put("/{user_id}/permissions", response_model=UserPermissionsOut)
async def set_user_permissions(
    user_id: int,
    body: UserPermissionsUpdate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Replace both permission axes for one user.

    Full replacement, not a patch: the payload is exactly what the admin sees in
    the matrix, so "unchecked" has to mean "revoked". A partial update would make
    removing a right the one operation the UI cannot express.
    """
    target = await session.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.role == "service":
        raise HTTPException(
            400, "Service accounts are not managed here. Their access is the API token in Settings."
        )

    tenant_ids = await _validate_permission_payload(
        session, body.modules, body.tenant_ids, body.role_preset
    )

    # Read the OLD state before the delete/insert below wipes it (24-PRE-2).
    # Same session as the write: if the replacement rolls back, nothing changed
    # and there is nothing to have logged.
    old_modules = {
        r.module: r.level
        for r in (await session.exec(
            select(UserModulePermission).where(UserModulePermission.user_id == user_id)
        )).all()
    }
    old_tenant_ids = [
        r.tenant_id
        for r in (await session.exec(
            select(UserTenantPermission).where(UserTenantPermission.user_id == user_id)
        )).all()
    ]
    change_log.record_permission_changes(
        session,
        target=target,
        actor=admin,
        old_modules=old_modules,
        new_modules=body.modules,
        old_tenant_ids=old_tenant_ids,
        new_tenant_ids=tenant_ids,
        old_preset=target.role_preset,
        new_preset=body.role_preset,
    )

    await session.exec(
        sa_delete(UserModulePermission).where(UserModulePermission.user_id == user_id)
    )
    await session.exec(
        sa_delete(UserTenantPermission).where(UserTenantPermission.user_id == user_id)
    )
    for module, level in body.modules.items():
        session.add(UserModulePermission(user_id=user_id, module=module, level=level))
    for tenant_id in tenant_ids:
        session.add(UserTenantPermission(user_id=user_id, tenant_id=tenant_id))

    # Keep the active-company invariant: default_tenant_id must stay inside the
    # granted set, or the tenant-bound modules would serve a company this user
    # is no longer allowed in. Corrected rather than rejected — the admin's
    # intent is clear and an error here would be one they cannot act on.
    if target.default_tenant_id not in tenant_ids:
        target.default_tenant_id = tenant_ids[0] if tenant_ids else None
    target.role_preset = body.role_preset
    session.add(target)

    warnings: list[str] = []
    if body.crm_staff_tenant_ids is not None:
        for tenant_id in set(body.crm_staff_tenant_ids):
            if not await session.get(Tenant, tenant_id):
                raise HTTPException(404, f"Tenant not found: {tenant_id}")
        warnings = await tenant_crm.set_user_staff_tenants(
            session, target, body.crm_staff_tenant_ids, admin.id
        )

    await session.commit()
    await session.refresh(target)
    return await _permissions_out(target, session, warnings)


# ── Admin: user management ──────────────────────────────────────────────────

class UserBasicOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    name: str


@router.get("/selectable", response_model=list[UserBasicOut])
async def list_selectable_users(
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """Minimal id+name list of active, human users — any authenticated user may
    read it (needed to assign a task to a teammate). Service accounts excluded."""
    result = await session.exec(
        select(User).where(User.is_active == True, User.role != "service").order_by(User.name)  # noqa: E712
    )
    return [UserBasicOut(id=u.id, name=u.name) for u in result.all()]


@router.get("", response_model=list[UserAdminOut])
async def list_users(
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    result = await session.exec(select(User).order_by(User.name))
    return [_user_admin_out(u) for u in result.all()]


@router.post("", response_model=UserAdminOut, status_code=201)
async def create_user(
    body: UserCreate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    if body.send_invitation == bool(body.password):
        raise HTTPException(
            400,
            "Either set a password or send an invitation, not both and not neither",
        )
    if body.password:
        errors = password_strength_errors(body.password)
        if errors:
            raise HTTPException(400, f"Password needs: {', '.join(errors)}")
    if body.send_invitation:
        # Checked BEFORE the account exists. Creating a user whose invitation
        # then fails to send leaves a login nobody can use and nobody was told
        # about — and the admin's next move would be to create it again.
        email_config = await system_email.resolve(session)
        if not email_config.configured:
            raise HTTPException(
                400,
                "Cannot send an invitation: "
                + system_email.describe_unconfigured(email_config),
            )
    if not await session.get(Tenant, body.default_tenant_id):
        raise HTTPException(404, "Tenant not found")

    # Validate the rights BEFORE creating the account: a bad module key must not
    # leave a half-configured user behind.
    granting = body.modules is not None or body.tenant_ids is not None
    tenant_ids = await _validate_permission_payload(
        session,
        body.modules or {},
        body.tenant_ids if body.tenant_ids is not None else [body.default_tenant_id],
        body.role_preset,
    )
    if granting and body.default_tenant_id not in tenant_ids:
        raise HTTPException(
            400, "The default company must be one of the companies you grant"
        )

    user = User(
        email=body.email, name=body.name, role=body.role,
        default_tenant_id=body.default_tenant_id,
        # NULL until the invitation link is used. `auth.login` already refuses a
        # user without a hash, so an un-accepted invitation is simply an account
        # that cannot be signed into yet — no extra state to keep in step.
        password_hash=hash_password(body.password) if body.password else None,
        role_preset=body.role_preset,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "A user with this email already exists")
    await session.refresh(user)

    # Session 12, deny by default (D45): without explicit rights the account gets
    # NO modules and sees nothing but its own profile. The company it was created
    # for IS granted either way, so the active-company invariant holds from the
    # first login — being allowed into a company grants no data on its own, that
    # is what the module axis is for.
    for module, level in (body.modules or {}).items():
        session.add(UserModulePermission(user_id=user.id, module=module, level=level))
    for tenant_id in tenant_ids:
        session.add(UserTenantPermission(user_id=user.id, tenant_id=tenant_id))
    # Listing the new account as staff (D169). Runs after the account exists so
    # a bad tenant id cannot leave a half-created user behind — the ids were
    # already validated above for the rights axis, and these are checked here.
    if body.crm_staff_tenant_ids:
        for tenant_id in set(body.crm_staff_tenant_ids):
            if not await session.get(Tenant, tenant_id):
                raise HTTPException(404, f"Tenant not found: {tenant_id}")
        await tenant_crm.set_user_staff_tenants(
            session, user, body.crm_staff_tenant_ids, admin.id
        )
    await session.commit()

    if body.send_invitation:
        # Last, and outside the rights block on purpose: the account and its
        # permissions are committed before a single byte goes out, so a mail
        # server that hangs cannot leave a half-configured user behind. The
        # error is NOT swallowed the way the reset mail's is — an admin pressing
        # this button needs to hear that it failed.
        await issue_invitation(session, user, admin)
    return _user_admin_out(user)


async def issue_invitation(session: AsyncSession, target: User, admin: User) -> datetime:
    """Mint a set-your-password link and mail it. Returns the expiry.

    Public since FB6 (it was `_issue_invitation`): `staff.create_employee_login`
    offers the same invitation from the personnel record, and a second
    implementation there would be a second expiry rule and a second place to get
    the hashing wrong — which is the very thing this function's own docstring
    argues against one paragraph down.

    The SAME token as a password reset, with a longer clock (see
    services/email.INVITATION_EXPIRES_DAYS). Deliberately not a second token
    type: two credentials that both set a password mean two expiry rules, two
    revocation paths and two places to get the hashing wrong.

    A side effect worth knowing: issuing an invitation overwrites any reset
    token the account had outstanding. That is the correct direction — the
    newest link wins, and both do the same job.
    """
    token = generate_reset_token()
    target.password_reset_token_hash = hash_reset_token(token)
    target.password_reset_expires_at = datetime.utcnow() + timedelta(
        days=INVITATION_EXPIRES_DAYS
    )
    session.add(target)
    await session.commit()

    config = await system_email.resolve(session)
    # The prose is a record since 24-ONB. Resolved HERE, where the session is,
    # so services/email stays free of database access like every other sender.
    subject, body_html, _ = await invitation_template.resolve(session)
    try:
        send_invitation_email(
            target.email, target.name, admin.name, token, config,
            subject=subject, body_html=body_html,
        )
    except Exception as exc:
        logger.exception("Invitation to %s could not be sent", target.email)
        raise HTTPException(
            502,
            f"The account exists, but the invitation could not be sent: {exc}. "
            "Fix the system mailbox under Settings, Integrations and resend.",
        )
    logger.info("admin %s invited user %s (%s)", admin.id, target.id, target.email)
    return target.password_reset_expires_at


class InvitationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sent_to: str
    expires_at: datetime


@router.post("/{user_id}/invite", response_model=InvitationOut)
async def resend_invitation(
    user_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Send (or re-send) the set-your-password link.

    Needed as its own route because the link expires: an invitation sent before
    a holiday is dead when the person gets back, and without this the only way
    onwards would be for an admin to type a password for somebody else.
    """
    target = await session.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.role == "service":
        raise HTTPException(
            400, "Service accounts are not managed here. Their access is the API token in Settings."
        )
    if not target.is_active:
        raise HTTPException(400, "This account is deactivated — reactivate it first")

    expires_at = await issue_invitation(session, target, admin)
    return InvitationOut(sent_to=target.email, expires_at=expires_at)


@router.put("/{user_id}", response_model=UserAdminOut)
async def update_user(
    user_id: int,
    body: UserUpdate,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    target = await session.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.role == "service":
        raise HTTPException(400, "Service accounts are not managed here. Their access is the API token in Settings.")

    updates = body.model_dump(exclude_unset=True)
    if "default_tenant_id" in updates and updates["default_tenant_id"] is not None:
        new_default = updates["default_tenant_id"]
        if not await session.get(Tenant, new_default):
            raise HTTPException(404, "Tenant not found")
        # Same invariant as the self-service switch: an active company the user
        # is not permitted to work in would silently unlock the tenant-bound
        # modules for them. Rejected here (not corrected) because the admin
        # named this specific company and can grant it in the same screen.
        granted = (await session.exec(
            select(UserTenantPermission.tenant_id).where(
                UserTenantPermission.user_id == user_id
            )
        )).all()
        if new_default not in granted:
            raise HTTPException(
                400,
                "This user has no access to that company — grant it under "
                "Permissions first",
            )

    # Self-guard only: whoever calls this endpoint is, by definition, a currently-active
    # admin (the admin_user dependency just checked that), so as long as they can never
    # strip their own admin/active status, at least one active admin always remains —
    # a separate "N admins would remain" count for the non-self case would be unreachable
    # dead code (the actor themselves always counts as 1 unless they're the target).
    if target.id == admin.id:
        will_deactivate = updates.get("is_active") is False
        will_demote = updates.get("role") is not None and updates["role"] != "admin"
        if will_deactivate or will_demote:
            raise HTTPException(400, "You cannot deactivate or demote your own admin account")

    for field, value in updates.items():
        setattr(target, field, value)
    session.add(target)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "A user with this email already exists")
    await session.refresh(target)
    return _user_admin_out(target)


@router.put("/{user_id}/password", status_code=200)
async def admin_set_password(
    user_id: int,
    body: SetPasswordRequest,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    target = await session.get(User, user_id)
    if not target or target.role == "service":
        raise HTTPException(404, "User not found")
    errors = password_strength_errors(body.new_password)
    if errors:
        raise HTTPException(400, f"Password needs: {', '.join(errors)}")

    target.password_hash = hash_password(body.new_password)
    target.refresh_token_hash = None  # force re-login everywhere
    session.add(target)
    await session.commit()
    return {"ok": True}


# ── Purge (2026-07-25) ───────────────────────────────────────────────────────
# There has deliberately never been a user delete: a user id is stamped on
# invoices, leave decisions and notes, so a plain DELETE either fails on a
# foreign key or takes business records with it. The cost of that was test
# accounts piling up (five deactivated logins by Session 12). This pair of
# routes makes removal possible without either failure mode — see
# services/user_purge.py for the three buckets it sorts references into.


class PurgePlanOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: Audit stamps that would be set to NULL — the record survives, unattributed.
    clears: list[dict] = []
    #: Rows that exist only for this account and would be deleted with it.
    deletes: list[dict] = []
    #: References that cannot be cleared. Non-empty means the purge is refused.
    blockers: list[dict] = []
    blocked: bool


@router.get("/{user_id}/purge-preview", response_model=PurgePlanOut)
async def preview_purge(
    user_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """What deleting this account would touch. Read-only."""
    target = await session.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    plan = await build_purge_plan(user_id, session)
    return PurgePlanOut(
        clears=plan.clears, deletes=plan.deletes, blockers=plan.blockers, blocked=plan.blocked
    )


@router.delete("/{user_id}", status_code=204)
async def purge_user(
    user_id: int,
    admin: User = Depends(admin_user),
    session: AsyncSession = Depends(get_session),
):
    """Permanently delete a deactivated account.

    Deactivation first is a deliberate two-step: this is irreversible, and an
    account that is merely inactive can already do nothing, so there is never a
    reason to skip straight to deletion.
    """
    target = await session.get(User, user_id)
    if not target:
        raise HTTPException(404, "User not found")
    if target.id == admin.id:
        raise HTTPException(400, "You cannot delete your own account")
    if target.is_active:
        raise HTTPException(
            400, "Deactivate this account first. Deleting it cannot be undone."
        )
    if target.role == "service":
        # The the bot bridge account. Removing it silently breaks the bot; if it
        # ever has to go, it goes by hand with the bridge docs open.
        raise HTTPException(400, "Service accounts are not deleted from here")

    try:
        await purge_user_references(user_id, session)
    except ValueError:
        plan = await build_purge_plan(user_id, session)
        raise HTTPException(
            status_code=409,
            detail={
                "message": "This account still owns records that need an owner.",
                "blockers": plan.blockers,
            },
        )

    await session.delete(target)
    await session.commit()
    logger.info("admin %s purged user %s (%s)", admin.id, user_id, target.email)
