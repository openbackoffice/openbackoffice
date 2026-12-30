"""Recording changes to personnel PII, contract terms and rights.

The three call sites are `staff.update_employee`, `staff.update_contract` and
`users.set_user_permissions`. Each hands over the state BEFORE the write and the
patch that is about to be applied; this module decides which fields are worth a
row, renders the old value, and adds the entries to the CALLER's session.

**Same session, deliberately** — the opposite choice to `ai_usage_log`, which
opens its own (D144). The reasoning is not inconsistency, it is that the two
record different kinds of thing: a token cost is a fact about the outside world
that survives whatever failed around it, while a change entry describes a write.
If the write rolls back, the change did not happen and neither should its log
line. A change log with entries for edits that never landed is worse than none —
it would make an investigator chase an edit nobody made.
"""
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, Optional

from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.permissions import MODULES
from app.models.change_log import (
    ENTITY_CONTRACT,
    ENTITY_EMPLOYEE,
    ENTITY_PERMISSIONS,
    ChangeLogEntry,
)
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.user import User

logger = logging.getLogger(__name__)

#: Personnel fields worth a row. The bank block, the ID number and the three pay
#: figures — the set the operator named, and the set where "who changed this, and from
#: what" is a question with money behind it. Everything else on an employee
#: (address, phone, marital status) changes for boring reasons and would bury
#: these under noise.
TRACKED_EMPLOYEE_FIELDS: tuple[str, ...] = (
    "bank_name",
    "bank_account_number",
    "bank_branch_code",
    "bank_account_holder",
    "id_number",
    "salary_amount",
    "hourly_rate",
    "daily_rate",
    "last_working_day",
    "employment_end_date",
    "termination_reason",
)

#: Contract terms. `duties` is in because a change to what someone is required
#: to do is a change to the contract; `content_pdf_path` is out because it points
#: at a document rather than stating a term.
TRACKED_CONTRACT_FIELDS: tuple[str, ...] = (
    "start_date",
    "end_date",
    "contract_type",
    "reports_to",
    "department",
    "duties",
    "summer_hours",
    "winter_hours",
    "thirteenth_cheque_eligible",
    "salary_amount",
    "hourly_rate",
    "daily_rate",
    "signed_at",
)

#: Fields whose old value is reduced to its last digits (D172). These are the
#: two that would otherwise make this table a permanent second home for every
#: bank account and ID number the company has ever recorded. The masked form
#: still answers the question the log exists for: it changed, and it changed to
#: a different one.
MASKED_FIELDS: frozenset[str] = frozenset({"bank_account_number", "id_number"})

#: How many trailing characters survive masking. Four is the convention every
#: bank statement and card receipt already uses, so it reads as a redaction
#: rather than as a truncated value.
MASK_KEEP = 4


#: Wording for the reader. Only the fields whose column name is not already a
#: sentence need an entry; anything missing falls back to a title-cased column
#: name, which reads correctly for `start_date` and `department` and saves this
#: dict from having to be exhaustive to be right.
FIELD_LABELS: dict[str, str] = {
    "bank_account_number": "Bank account number",
    "bank_branch_code": "Branch code",
    "bank_account_holder": "Account holder",
    "id_number": "ID / passport number",
    "salary_amount": "Monthly salary",
    "hourly_rate": "Hourly rate",
    "daily_rate": "Daily rate",
    "thirteenth_cheque_eligible": "13th cheque eligible",
    "signed_at": "Signed on",
    "employment_end_date": "End of employment",
    "termination_reason": "Reason for leaving",
    "companies": "Companies",
    "role_preset": "Role preset",
}


def field_label(field: str) -> str:
    """Human wording for a stored `field` value."""
    if field in FIELD_LABELS:
        return FIELD_LABELS[field]
    if field.startswith("module."):
        key = field.split(".", 1)[1]
        return f"{MODULES.get(key, key.title())} access"
    return field.replace("_", " ").capitalize()


def mask_value(raw: str) -> str:
    """`••••1234`. A value too short to mask usefully is hidden entirely —
    showing the last four of a five-character number reveals the number."""
    stripped = raw.strip()
    if len(stripped) <= MASK_KEEP + 1:
        return "•" * len(stripped)
    return "•" * (len(stripped) - MASK_KEEP) + stripped[-MASK_KEEP:]


def render_value(value: Any) -> Optional[str]:
    """Old value as text. Returns None for "was empty" so the reader can say so.

    An empty list and an empty string both count as empty: a contract whose
    duties were never filled in did not "have []" before, it had nothing.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, Decimal):
        # `normalize()` would turn 1200.00 into 1.2E+3. Plain str keeps the
        # scale the column stored, which is what a person expects to read.
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        rendered = "; ".join(str(v) for v in value)
        return rendered or None
    text = str(value).strip()
    return text or None


def _values_differ(before: Any, after: Any) -> bool:
    """Compare on the RENDERED form, not the raw one.

    Decimal("1200") and Decimal("1200.00") are unequal as objects and identical
    as facts, and a PUT that round-trips a form field would otherwise log a
    salary "change" from 1200.00 to 1200.00 every time somebody saved the page.
    """
    return render_value(before) != render_value(after)


def _entry(
    *,
    actor: User,
    entity_type: str,
    entity_id: int,
    field: str,
    old_raw: Any,
    employee_id: Optional[int] = None,
    tenant_id: Optional[int] = None,
) -> ChangeLogEntry:
    rendered = render_value(old_raw)
    masked = False
    if rendered is not None and field in MASKED_FIELDS:
        rendered = mask_value(rendered)
        masked = True
    return ChangeLogEntry(
        actor_user_id=actor.id,
        actor_name=actor.name,
        entity_type=entity_type,
        entity_id=entity_id,
        employee_id=employee_id,
        tenant_id=tenant_id,
        field=field,
        old_value=rendered,
        masked=masked,
    )


def record_employee_changes(
    session: AsyncSession,
    *,
    employee: Employee,
    updates: dict[str, Any],
    actor: User,
) -> int:
    """Call BEFORE applying `updates` to `employee` — it reads the old values off
    the object. Returns how many entries were added."""
    entries = [
        _entry(
            actor=actor,
            entity_type=ENTITY_EMPLOYEE,
            entity_id=employee.id,
            employee_id=employee.id,
            tenant_id=employee.tenant_id,
            field=field,
            old_raw=getattr(employee, field),
        )
        for field in TRACKED_EMPLOYEE_FIELDS
        if field in updates and _values_differ(getattr(employee, field), updates[field])
    ]
    for entry in entries:
        session.add(entry)
    return len(entries)


def record_contract_changes(
    session: AsyncSession,
    *,
    contract: EmploymentContract,
    tenant_id: int,
    updates: dict[str, Any],
    actor: User,
) -> int:
    """Call BEFORE applying `updates` to `contract`.

    `tenant_id` is passed in rather than read off the contract because a
    contract has no company of its own — it inherits the employee's, and the
    caller has already loaded that employee to authorise the request.
    """
    entries = [
        _entry(
            actor=actor,
            entity_type=ENTITY_CONTRACT,
            entity_id=contract.id,
            employee_id=contract.employee_id,
            tenant_id=tenant_id,
            field=field,
            old_raw=getattr(contract, field),
        )
        for field in TRACKED_CONTRACT_FIELDS
        if field in updates and _values_differ(getattr(contract, field), updates[field])
    ]
    for entry in entries:
        session.add(entry)
    return len(entries)


def record_permission_changes(
    session: AsyncSession,
    *,
    target: User,
    actor: User,
    old_modules: dict[str, str],
    new_modules: dict[str, str],
    old_tenant_ids: Iterable[int],
    new_tenant_ids: Iterable[int],
    old_preset: Optional[str],
    new_preset: Optional[str],
) -> int:
    """One row per module whose level changed, plus one for the company set and
    one for the preset label.

    Companies are ONE row rather than one per company on purpose: the payload is
    a full replacement (`set_user_permissions` documents why), so the meaningful
    fact is which set it used to be, not which individual ids moved. Modules get
    a row each because a level is per module and "Finance went from manage to
    view" is the sentence somebody actually needs.

    `tenant_id` stays NULL on all of these: a grant is about a login, not about
    a company's data, which is also why this half of the log is the only half an
    admin without staff rights may read.
    """
    entries: list[ChangeLogEntry] = []

    def add(field: str, old_raw: Any) -> None:
        entries.append(
            _entry(
                actor=actor,
                entity_type=ENTITY_PERMISSIONS,
                entity_id=target.id,
                field=field,
                old_raw=old_raw,
            )
        )

    # Iterate the registry, not the union of the two dicts: a stale row for a
    # module that no longer exists (a key renamed in a later session) is not a
    # change anybody made, and reporting it would be noise on every save.
    for module in MODULES:
        before = old_modules.get(module)
        after = new_modules.get(module)
        if before != after:
            add(f"module.{module}", before)

    before_tenants = sorted(set(old_tenant_ids))
    after_tenants = sorted(set(new_tenant_ids))
    if before_tenants != after_tenants:
        add("companies", before_tenants or None)

    if (old_preset or None) != (new_preset or None):
        add("role_preset", old_preset)

    for entry in entries:
        session.add(entry)
    return len(entries)
