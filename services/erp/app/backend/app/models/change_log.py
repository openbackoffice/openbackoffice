"""Who changed what, on the three things where "who changed it" is a real
question (Session 24-PRE-2).

Deliberately NOT a general-purpose audit framework. Three groups only:

  * personnel PII — bank details, ID number, pay
  * contract terms — the money and dates on an employment_contracts version
  * rights — module and company grants, and `users.role_preset`

Everything else in this app already has its own trail where it matters: invoices
keep `invoice_revisions`, notes are append-only, leave decisions record the
approver. A framework that logged all of it would mostly log noise, and the
noise is what makes a log go unread.

**The load-bearing rule: an entry stores the OLD value, never the new one.** The
new value is already in the row it was written to, so storing it again is a
second copy of the same secret — and for bank details and ID numbers a second
copy is the whole cost of the feature. Reconstruction still works: entry N's old
value plus entry N+1's old value plus the live row is the full chain.

**Account-like numbers are masked** (D172, the operator’s choice): `bank_account_number`
and `id_number` land here as `••••1234`. That keeps the signal the log exists
for — somebody quietly redirected a salary to a DIFFERENT account — while
declining to become the second plaintext home of every bank account the company
has ever held. Pay is not masked: an old salary is not a credential, and "was it
raised or lowered" is unanswerable without the figure.

**This table is class-4 material itself.** It holds personnel PII in a row that
outlives the edit, so the per-employee view hangs on `staff:manage` (checked
explicitly — the router-level gate would derive `view` from the HTTP method) and
the rights view hangs on `admin_user`. `role == "admin"` is NOT a general key
here either: the admin overview shows the RIGHTS entries only, never the
personnel ones.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer
from sqlmodel import Field, SQLModel

#: `entity_type` values. Kept as plain strings rather than an enum for the same
#: reason the rest of this codebase does: an enum in Postgres needs a migration
#: to gain a member, and the set of things worth logging will grow.
ENTITY_EMPLOYEE = "employee"
ENTITY_CONTRACT = "employment_contract"
ENTITY_PERMISSIONS = "user_permissions"

ENTITY_TYPES = (ENTITY_EMPLOYEE, ENTITY_CONTRACT, ENTITY_PERMISSIONS)

#: Which entity types are personnel material (the `staff:manage` side) and which
#: are rights (the `admin_user` side). The split is what keeps an admin without
#: staff rights from reading bank history through the settings screen.
PERSONNEL_ENTITY_TYPES = (ENTITY_EMPLOYEE, ENTITY_CONTRACT)


class ChangeLogEntry(SQLModel, table=True):
    """One row per FIELD that changed, not per request.

    Per field rather than per edit because that is the shape every question
    takes: "when did Elton's bank account change" is a WHERE on `field`, while a
    per-request JSON blob would need scanning. It also means an edit that
    touches one tracked field and six untracked ones leaves exactly one row.
    """

    __tablename__ = "change_log_entries"

    id: Optional[int] = Field(default=None, primary_key=True)
    occurred_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    #: Who did it. Nullable so `user_purge` can clear it as an ordinary audit
    #: stamp (services/user_purge.py bucket 2) — the entry survives the account.
    actor_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    #: Name at the time, snapshotted for exactly the case above: once the stamp
    #: is cleared the row still reads as a person rather than as a blank. Same
    #: reasoning as `channel_posts.author_kind` (22-A) — an audit row that can
    #: become anonymous is an audit row that stops being evidence.
    actor_name: str

    entity_type: str = Field(index=True)  # see ENTITY_TYPES
    #: employee id / contract id / the USER whose rights changed.
    entity_id: int = Field(index=True)
    #: The employee this entry is ABOUT, so the personnel-file view is one WHERE
    #: clause even for contract rows. NULL for rights entries.
    #:
    #: ON DELETE CASCADE is declared HERE as well as in the migration, not only
    #: there: the test suite builds its schema from `SQLModel.metadata`, so a
    #: delete rule that lives only in Alembic is a rule the tests never exercise
    #: (the D120 finding). A hard-deleted personnel file taking its own change
    #: history with it is the right direction for class-4 PII, and it keeps
    #: `staff.delete_employee` from acquiring another foreign-key failure.
    employee_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("employees.id", ondelete="CASCADE"),
            nullable=True,
            index=True,
        ),
    )
    #: NULL for rights entries: a module grant belongs to no single company.
    #: For personnel entries this is the employee's company, which is what makes
    #: the tenant-isolation test on this table meaningful.
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)

    #: Column name for personnel/contract entries; `module.finance`,
    #: `companies` or `role_preset` for rights entries.
    field: str
    #: The value BEFORE the change, rendered as text. NULL means "was empty" —
    #: distinct from the empty string, which never gets written.
    old_value: Optional[str] = None
    #: True when `old_value` shows only the last digits (see module docstring),
    #: so the UI can say so instead of implying the stored value was that short.
    masked: bool = Field(default=False)
