"""What the ERP chases on a stay whose balance is still open (RENT-FIN-3).

Scope sync 2026-12-03 (the operator): NightsBridge sends the guest a card link that
lives three days. When it ran out and nothing came, the guest gets ONE more
invitation from us, and the third one is personal:

    reminder   the NightsBridge link plus 4 days, no payment (without a link:
               26 days before arrival). the operator makes a fresh card link in
               NightsBridge and sends the prepared reminder from the booking.
               The ERP never sends it by itself: it cannot make the link.
    contact    4 days after our reminder, still open: contact the guest
               personally (on day 3 the fresh link still works).
    release    7 days before arrival, still open: release the unit?

One row per (booking, kind), UNIQUE: the pass that keeps them runs after every
mail sync and must find its own rows again. Each row has at most one task; a
task the person deleted is not made again (`task_made`), the RENT-FIN-2 rule.
A row closes by itself when the balance is paid or the stay is cancelled, and
the reminder's row when the reminder went out.
"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, UniqueConstraint
from sqlmodel import Field, SQLModel

KIND_REMINDER = "reminder"
KIND_CONTACT = "contact"
KIND_RELEASE = "release"
KINDS = (KIND_REMINDER, KIND_CONTACT, KIND_RELEASE)


class RentalFollowup(SQLModel, table=True):
    __tablename__ = "rental_followups"
    __table_args__ = (
        UniqueConstraint("booking_id", "kind", name="uq_rental_followups_booking_kind"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    booking_id: int = Field(
        sa_column=Column(Integer, ForeignKey("bookings.id", ondelete="CASCADE"),
                         nullable=False, index=True),
    )
    kind: str
    #: The day the step became due (the trigger day, not the day the pass saw it).
    due_on: date
    task_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("tasks.id", ondelete="SET NULL"),
                         nullable=True, index=True),
    )
    task_made: bool = Field(default=False)
    #: Set when the step is settled: paid, cancelled, reminder sent, task done
    #: or deleted. `note` says which.
    closed_at: Optional[datetime] = None
    note: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
