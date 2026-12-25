"""
NightsBridge booking mails, read into bookings (GS-1, 2026-10-08).

NightsBridge — the channel manager behind tenant B's listings (BBID 40274) —
mails info@tenant B for every new booking ("Booking for tenant B (40274) -
Booking.com, Saturday, 26 December 2026") and every cancellation
("Cancellation of Booking ID - 123038622"), with guest, dates, unit, amount and
its own booking id. the operator (review round, 2026-10-08): "bitte auch neue
Buchungen aus der E-Mail ablesen … so können wir das alles sauber
vor-populieren, ohne eine Schnittstelle zu NightsBridge haben zu müssen.
Calendar sync hat eh nicht gut funktioniert." The iCal sync is switched off in
the same step (settings.ical_sync_enabled).

One row per recognised mail, like `indemnity_submissions`: it is the index
that says what became of each mail, and the review list for the cases the
importer could not settle on its own (a unit name it does not know, a
cancellation of a stay it never saw).

Tenant: the mailbox's. Access follows the rentals module, cross-tenant like
bookings.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, Numeric, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

BOOKING_MAIL_KINDS = ["new", "cancel"]

#: created    — a new booking was created from the mail
#: merged     — an existing row (same unit, same dates, no NB id yet; e.g. an
#:              iCal block or a hand-typed stay) was completed from the mail
#: updated    — the booking with this NB id already existed and was updated
#: cancelled  — the booking with this NB id was cancelled
#: unmatched  — needs a human: unknown unit, or a cancellation of an unknown
#:              stay; retried on every pass
#: unreadable — the mail did not carry what an import needs
#: dismissed  — a human looked at it and decided nothing is to be done
BOOKING_MAIL_STATUSES = [
    "created", "merged", "updated", "cancelled", "unmatched", "unreadable", "dismissed",
]


#: GS-BTC: what a NEW mail says about money already paid, measured on the box
#: (mails of NB-123128837/123131757 and NB-123113493, 2026-10-08):
#: card_deposit     — "The credit card was submitted to the PAYBRIDGE gateway":
#:                    the guest paid the deposit by card on the own website
#: platform_prepaid — "THIS RESERVATION HAS BEEN PRE-PAID" / "Booking.com will
#:                    pay for this booking": the platform collects everything
#: NULL             — neither line: nothing paid yet (EFT chosen at checkout)
PAYMENT_INFO = ["card_deposit", "platform_prepaid"]


def _set_null_fk(target: str, *, unique: bool = False):
    return Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey(target, ondelete="SET NULL"),
            nullable=True, unique=unique, index=not unique,
        ),
    )


class BookingMailImport(SQLModel, table=True):
    __tablename__ = "booking_mail_imports"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    # SET NULL on all four links, declared here because the test schema is
    # built from the models (a rule only in the migration is never tested).
    mail_id: Optional[int] = _set_null_fk("mails.id", unique=True)

    kind: str                                   # see BOOKING_MAIL_KINDS
    status: str = Field(default="unmatched", index=True)  # see BOOKING_MAIL_STATUSES
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    #: A human chose the unit (or dismissed); automatic passes leave it alone.
    resolved_manually: bool = Field(default=False)

    #: "NB-123113493" — NightsBridge's own id, stored on the booking as
    #: `platform_ref`; it is what a later cancellation names.
    nb_ref: Optional[str] = Field(default=None, index=True)
    #: "Booking.com", "Airbnb", … as the mail says it.
    source_label: Optional[str] = None
    #: The platform's own id when the mail carries one (Booking.com ID).
    ota_ref: Optional[str] = None
    #: The unit as NightsBridge names it ("Sea Side Studio").
    room_name: Optional[str] = None
    property_id: Optional[int] = _set_null_fk("properties.id")
    arrival: Optional[date] = None
    departure: Optional[date] = None
    guest_name: Optional[str] = None
    guest_email: Optional[str] = None
    guest_phone: Optional[str] = None
    adults: Optional[int] = None
    total_amount: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(12, 2), nullable=True)
    )
    #: GS-BTC: "Deposit amount" of the mail (half the total on the own site).
    deposit_amount: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(12, 2), nullable=True)
    )
    #: GS-BTC: what the mail says was already paid — see PAYMENT_INFO.
    payment_info: Optional[str] = None

    booking_id: Optional[int] = _set_null_fk("bookings.id")

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class PropertyRoomAlias(SQLModel, table=True):
    """Another name NightsBridge uses for a unit (RENT-MAIL-1, 2026-10-14).

    The booking mail has no room id, only names (measured on mails 286, 296,
    321, 328): "Room Type: 2-Bedroom Cottage" and "allocated to: Double Storey
    Cottage". When the ERP unit is renamed — the cottage became "Nature Retreat
    (Cottage)" in GS-1 — the mail no longer finds it, and Paul Heyn's and Helene
    Aucamp-Bosch's bookings waited unnoticed. An alias is the NightsBridge name
    remembered for the unit: learned when somebody chooses the unit for an
    unmatched mail, editable on the unit.

    `name_key` is `nightsbridge_mail.unit_key(name)`, unique per company: one
    NightsBridge name points at one unit, or the match would be a guess.
    """
    __tablename__ = "property_room_aliases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name_key", name="uq_property_room_alias_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    property_id: int = Field(
        sa_column=Column(
            Integer, ForeignKey("properties.id", ondelete="CASCADE"), nullable=False, index=True,
        )
    )
    #: As NightsBridge writes it ("Double Storey Cottage").
    name: str
    name_key: str
    #: "learned" — from choosing the unit for a mail; "manual" — typed on the unit.
    origin: str = Field(default="manual")
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
