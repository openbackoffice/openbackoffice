"""
The trash: rows a person deleted, kept whole so they can be put back (FB10).

WHY AN ARCHIVE TABLE AND NOT A `deleted_at` FLAG
------------------------------------------------
The obvious shape is a nullable `deleted_at` on `tasks` plus `WHERE deleted_at
IS NULL` everywhere. Measured before choosing: `select(Task)` appears at **17
places across 10 files** — the board, the cockpit, the calendar aggregator, the
notification feed, the KB export, the the bot bridge, the invoice send flow.
Every one of them would have to grow a filter, and the one that did not would
show deleted tasks somewhere nobody thought to look. That is the same failure
mode as a forgotten `tenant_id` filter, which CLAUDE.md calls the most expensive
class of bug in this project.

Moving the row OUT keeps the invariant that already holds: a row in `tasks` is a
live task. Nothing that reads tasks changes at all, so nothing can forget.

The price, stated honestly: the row loses its identity as a row while it is in
here — no foreign key can point at it, and anything that did point at it was
already broken by the delete. Restoring is therefore a re-INSERT, not a flag
flip, and it has to cope with the world having moved on (see services/trash.py).

WHY GENERIC
Tasks are what bit the operator, and tasks are all that writes here today. But the
shape costs nothing extra: `table_name` + a JSON payload holds any row, so the
next delete path that deserves a way back does not need a second table and a
second screen.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel


class DeletedRow(SQLModel, table=True):
    __tablename__ = "deleted_rows"
    __table_args__ = (
        # The trash is read newest-first and purged oldest-first.
        Index("ix_deleted_rows_deleted_at", "deleted_at"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)

    #: Which table the payload came from. A plain string, not an enum: the
    #: restore path validates it against a registry in services/trash.py, and a
    #: value nobody handles any more should still be READABLE here rather than
    #: fail to load.
    table_name: str = Field(index=True)

    #: The id the row had. Kept for the audit trail and as the preferred id on
    #: restore — but not a promise: the sequence may have handed it out since.
    original_id: int

    #: The whole row, JSON-mode dumped (dates as ISO strings, Decimals as
    #: strings), which is what SQLModel's own `model_dump(mode="json")` gives
    #: and what `Task(**payload)` accepts back.
    payload: dict = Field(sa_column=Column(JSONB, nullable=False))

    #: For scoping the trash view. NULL is legitimate — tasks may belong to no
    #: company (D138) — so the query has to use the nullable-tolerant scope
    #: helper, exactly like `tasks` itself.
    tenant_id: Optional[int] = Field(default=None, index=True)

    #: Who threw it away, and who may therefore see it in the trash. NOT a
    #: foreign key: a user can be deleted too, and that must not take the
    #: history of what they deleted with it.
    deleted_by_user_id: Optional[int] = Field(default=None, index=True)
    #: A copy of the title/label at deletion time, so the trash list can be
    #: rendered without unpacking every payload.
    label: str

    deleted_at: datetime = Field(default_factory=datetime.utcnow)
