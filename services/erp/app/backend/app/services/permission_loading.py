"""Build a `Permissions` for a user from the database.

Extracted from `app/api/v1/deps.py` in Session 23-A. Until now every caller was
a request and the FastAPI dependency was the only entry point; the weekly digest
is the first thing that needs a user's rights **outside a request** — it runs on
the scheduler, walks a list of accounts, and has to filter each one's feed the
same way that user's own browser would.

It lives in services rather than in `app/core/permissions.py` because it touches
models, and rather than in `app/api` because a background job importing from the
API layer is how layers stop meaning anything. `deps.user_permissions` now
delegates here, so there is exactly one definition of what a user's rights are.
"""
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.instance import module_enabled
from app.core.permissions import MODULES, SERVICE_ROLE, Permissions
from app.models.employee import Employee
from app.models.user import User
from app.models.user_permission import UserModulePermission, UserTenantPermission


async def load_permissions(
    session: AsyncSession, user: User, *, is_read_only: bool = False
) -> Permissions:
    """Both axes for one account.

    `is_read_only` is a property of the CREDENTIAL, not of the user (Session 20:
    a personal API token carries its holder's identity but never their write
    rights), so it is passed in rather than looked up. A background job holds no
    credential and leaves it False — which changes nothing, because the digest
    only ever reads.
    """
    module_rows = await session.exec(
        select(UserModulePermission).where(UserModulePermission.user_id == user.id)
    )
    tenant_rows = await session.exec(
        select(UserTenantPermission).where(UserTenantPermission.user_id == user.id)
    )
    employee_rows = await session.exec(
        # `is_active` belongs here, not only at the two places in `me.py` that
        # already filtered on it (FB6/B2). Without it a login linked to a
        # deactivated record got `employee_ids` non-empty — so the sidebar
        # rendered "My page", the redirect sent the account there, and the page
        # itself said "Nothing here yet", because `_own_employee` and
        # `my_staff_records` DO check. One condition, three readers: the entry
        # exists exactly when the page has something to show.
        select(Employee.id).where(
            Employee.user_account_id == user.id,
            Employee.is_active == True,  # noqa: E712 — SQL, not Python truthiness
        )
    )
    return Permissions(
        user_id=user.id,
        is_admin=user.role == "admin",
        # Unknown keys (a module removed by a later session, rows left behind)
        # are dropped rather than trusted — the registry is the authority.
        # NI-2 b: so are modules this installation has switched off (N3). The
        # rows stay in the table; they are simply not handed out while the
        # module is off, for admins exactly as for everyone else. Cut HERE and
        # not in `Permissions.has()`, which is frozen and built per request:
        # this way `perms.modules` itself — what `/auth/me` sends the menu — is
        # already the cut list, and no reader can see the uncut one.
        modules={
            r.module: r.level for r in module_rows.all()
            if r.module in MODULES and module_enabled(r.module)
        },
        tenant_ids=frozenset(r.tenant_id for r in tenant_rows.all()),
        # "My page" is Staff's self-area: with Staff switched off (NI-2 b) the
        # link to an employee record opens nothing, so the menu entry and the
        # post-login redirect that read this field disappear with it.
        employee_ids=(
            tuple(sorted(employee_rows.all())) if module_enabled("staff") else ()
        ),
        is_service=user.role == SERVICE_ROLE,
        is_read_only=is_read_only,
    )
