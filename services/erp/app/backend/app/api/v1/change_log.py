"""Read shapes for the change log, shared by its two views.

No router of its own, on purpose. The two views have genuinely different gates
and neither can be expressed as a router-level dependency:

  * the personnel view lives on the staff router, where the method rule would
    derive `view` from a GET — and this data needs `manage` (see below)
  * the rights view lives on the users router, which has no module gate at all
    and guards itself with `admin_user`

Putting both endpoints on a third router would mean re-implementing one of those
gates by hand. So each half stays where its authorisation already works, and
only the shapes and the query live here — the same reasoning that keeps `deps.py`
in this package without being a router.

**Why the personnel view needs `staff:manage` on a GET.** The registry derives
the level from the HTTP method precisely so nobody annotates 250 endpoints by
hand, and that default is right almost everywhere. It is wrong here: this table
holds the values that USED to be in a personnel file, so reading it is reading
class-4 PII with no offsetting reason for a view-only account to see it. The
endpoint therefore raises its own bar explicitly. Precedent for the shape is
`incoming_invoices.fill_contact_from_invoice`, which sits behind the Finance gate
and additionally demands `contacts:manage`.
"""
from datetime import datetime
from typing import Optional, Sequence

from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.change_log import ChangeLogEntry
from app.services.change_log import field_label

#: Hard cap on one page. The log grows one row per changed field, so on this
#: team it will stay small for years; the cap exists so a stale client cannot
#: ask for the whole table.
MAX_PAGE = 200


class ChangeLogEntryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    occurred_at: datetime
    #: Snapshotted at write time, so a purged account still reads as a person.
    actor_name: str
    actor_user_id: Optional[int]
    entity_type: str
    entity_id: int
    employee_id: Optional[int]
    field: str
    #: Human wording for `field` — "Bank account number", "Finance access".
    field_label: str
    #: The value BEFORE the change. Null means it was empty.
    old_value: Optional[str]
    #: True when `old_value` shows only the trailing digits, so the UI can say
    #: "•••• 1234 (masked)" instead of implying the stored value was that short.
    masked: bool


class ChangeLogPageOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[ChangeLogEntryOut]
    #: Total matching rows, so the UI can say "showing 50 of 214" rather than
    #: leaving the reader to guess whether the list ended or was cut.
    total: int


def to_out(entry: ChangeLogEntry) -> ChangeLogEntryOut:
    return ChangeLogEntryOut(
        id=entry.id,
        occurred_at=entry.occurred_at,
        actor_name=entry.actor_name,
        actor_user_id=entry.actor_user_id,
        entity_type=entry.entity_type,
        entity_id=entry.entity_id,
        employee_id=entry.employee_id,
        field=entry.field,
        field_label=field_label(entry.field),
        old_value=entry.old_value,
        masked=entry.masked,
    )


async def load_page(
    session: AsyncSession,
    *,
    conditions: Sequence,
    limit: int,
    offset: int,
) -> ChangeLogPageOut:
    """Newest first. `conditions` is the caller's authorisation expressed as SQL —
    every caller MUST pass at least one, which is why there is no default."""
    if not conditions:  # pragma: no cover - guarded by both call sites
        raise ValueError("the change log is never read unscoped")

    rows = (
        await session.exec(
            select(ChangeLogEntry)
            .where(*conditions)
            .order_by(ChangeLogEntry.occurred_at.desc(), ChangeLogEntry.id.desc())
            .offset(offset)
            .limit(min(limit, MAX_PAGE))
        )
    ).all()
    # Counted with the same conditions rather than with a cached number: the
    # total is what makes "showing 50 of 214" honest, and a total that came from
    # anywhere else would eventually disagree with the rows next to it.
    total_rows = (
        await session.exec(select(ChangeLogEntry.id).where(*conditions))
    ).all()
    return ChangeLogPageOut(entries=[to_out(r) for r in rows], total=len(total_rows))
