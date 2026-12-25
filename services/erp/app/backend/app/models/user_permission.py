from typing import Optional

from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

# Session 12 (RBAC). Two narrow join tables instead of one JSONB blob on `users`:
# permissions are the thing an auditor asks about ("which users may open
# Finance?"), and that question should be a WHERE clause, not a JSON scan.
#
# Both tables are deliberately additive — a MISSING row means "no", never
# "inherit". That is what makes the deny-by-default fallback (D45) hold: a user
# nobody has configured yet simply has no rows and therefore sees nothing but
# their own profile.
#
# Declared with __table_args__ here (not only in the migration) because the test
# DB builds its schema from the models via SQLModel.metadata.create_all(), not
# via Alembic — a constraint that lives only in the migration is not enforced in
# tests (see architecture.md, test-strategy note).


class UserModulePermission(SQLModel, table=True):
    """One row per (user, module) the user may open. `level` is view|manage."""

    __tablename__ = "user_module_permissions"
    __table_args__ = (
        UniqueConstraint("user_id", "module", name="uq_user_module_permission"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    module: str  # key from app.core.permissions.MODULES
    level: str = Field(default="view")  # 'view' | 'manage'


class UserTenantPermission(SQLModel, table=True):
    """One row per company a user may work in.

    Kept separate from the module rows on purpose (D44): a POS operator is
    "module POS" x "company tenant B", two orthogonal facts. Modelling it as one
    user x tenant x module matrix would triple the admin UI and force every
    cross-tenant module (CRM, Tasks, Dashboard, Mail, Rentals) to carry a
    special case.
    """

    __tablename__ = "user_tenant_permissions"
    __table_args__ = (
        UniqueConstraint("user_id", "tenant_id", name="uq_user_tenant_permission"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
