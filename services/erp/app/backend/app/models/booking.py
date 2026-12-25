"""
One guest stay (or an external calendar block) on one property.

Date semantics follow the hotel convention: check_out is the DEPARTURE day and
is exclusive — nights occupied are [check_in, check_out). A back-to-back
turnover (guest A leaves, guest B arrives the same day) is therefore NOT an
overlap, which is exactly how Airbnb/Booking.com model it in their iCal feeds
(DTEND is exclusive).

`blocked` exists because real iCal feeds mix true reservations ("Reserved")
with owner blocks ("Not available" / "CLOSED"). A block occupies the calendar
but has no guest and gets no checklists.

Overlaps between confirmed/blocked bookings are a WARN flag on the API
response, never a hard block (same philosophy as leave peak seasons: reality
wins, the humans decide) — double bookings across two platforms are precisely
the situation the team needs to SEE, not one the ERP can forbid away.
"""
from datetime import date, datetime, time
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

BOOKING_SOURCES = ["manual", "ical_airbnb", "ical_booking", "nightsbridge_mail"]
BOOKING_STATUSES = ["confirmed", "completed", "cancelled", "blocked"]
#: RENT-FIN-3: how a splittable bed is made up for the stay.
BED_SETUPS = ["double", "two_singles"]

# Where the booking came from as a BUSINESS channel — distinct from `source`,
# which only records how the row entered the system (a manually captured stay
# can still have come through Airbnb). Free text with suggestions, same
# pattern as property types (the operator, 2026-07-21: "direkt, airbnb, booking,
# referral, oder freitext").
BOOKING_CHANNEL_SUGGESTIONS = ["direct", "airbnb", "booking_com", "referral"]

# iCal imports know their channel by construction.
SOURCE_TO_CHANNEL = {"ical_airbnb": "airbnb", "ical_booking": "booking_com"}

# HK-1b: the house rule (the operator: "10 Uhr aus- und 15 Uhr einchecken"), used
# wherever a booking has no time of its own.
DEFAULT_ARRIVAL_TIME = time(15, 0)
DEFAULT_DEPARTURE_TIME = time(10, 0)


class Booking(SQLModel, table=True):
    __tablename__ = "bookings"
    # One row per feed event: the iCal UID is the upsert key for imports.
    # Postgres treats NULLs as distinct, so manual bookings (ical_uid NULL)
    # never collide.
    __table_args__ = (
        UniqueConstraint("property_id", "ical_uid", name="uq_booking_property_ical_uid"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    property_id: int = Field(foreign_key="properties.id", index=True)

    # All nullable: iCal feeds carry no guest details at all. When email AND
    # name arrive (import or manual capture), the guest becomes a normal CRM
    # person (4g pattern) and crm_person_id links them.
    guest_name: Optional[str] = None
    guest_email: Optional[str] = None
    guest_phone: Optional[str] = None
    guests_count: Optional[int] = None

    check_in: date = Field(index=True)
    check_out: date                          # departure day, exclusive (see docstring)
    # HK-1b (the operator 2026-10-16): the agreed arrival and departure time, when
    # it differs from the house rule ("kommt ca. um 16 Uhr", "muss bereits um
    # 9 auschecken"). NULL = the standard below; the calendar shows those
    # faded and an entered time solid.
    arrival_time: Optional[time] = None
    departure_time: Optional[time] = None

    source: str = Field(default="manual")    # see BOOKING_SOURCES
    status: str = Field(default="confirmed", index=True)  # see BOOKING_STATUSES
    # Business channel (see BOOKING_CHANNEL_SUGGESTIONS) — free text. Set
    # automatically on iCal CREATE, never overwritten on feed updates (the
    # user may have refined it by hand).
    channel: Optional[str] = None
    # Deep link to the guest conversation (Airbnb/Booking.com thread, WhatsApp
    # chat, …) — maintained by hand, feeds carry nothing like it.
    guest_chat_url: Optional[str] = None
    # NightsBridge's id ("NB-123113493") since GS-1: the importer writes it
    # here, and a cancellation mail names it.
    platform_ref: Optional[str] = None
    # RENT-FIN-0 (2026-12-02): the booking number on the CHANNEL — the
    # Booking.com reservation number ("6100000101") or the Airbnb code
    # ("HMEXAMPLE02"). Booking.com's guest messages come from
    # `<this number>-<random>@guest.booking.com`, which is NOT the address the
    # booking carries, so this number is what ties those mails to the guest
    # (mail_crm_link). Filled from the NightsBridge mail, typed by hand where
    # the stay was captured without one.
    channel_ref: Optional[str] = Field(default=None, index=True)
    ical_uid: Optional[str] = None
    ical_summary: Optional[str] = None       # raw SUMMARY of the imported event

    # PREPAID electricity readings, captured per guest (checklist reminds; the
    # value lands here). The meter shows REMAINING credit, so it counts DOWN:
    # consumption = start − end (the operator’s test round 2026-07-23 — the original
    # end>start assumption modelled a cumulative meter, wrong for prepaid).
    # When start+end+price are present, the cost derives automatically into the
    # property ledger — never typed by hand.
    electricity_meter_start: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(12, 2), nullable=True)
    )
    electricity_meter_end: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(12, 2), nullable=True)
    )

    # The guest paid this for the stay — auto-derives an income ledger entry
    # (category from the channel), same machinery as the meter-derived expense.
    # Manual ledger entries continue to work in parallel.
    booking_value: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(12, 2), nullable=True)
    )
    # RETIRED by RENT-FIN-1 (2026-12-02): nothing writes it any more. Since
    # GS-BTC it held everything paid outside the ERP in one number; the
    # payments are now rows (`rental_payments`), and the API's
    # `amount_prepaid` is DERIVED from them (services/rental_payments.py). A
    # value still here is one the conversion has not handled yet: it turns it
    # into rows or a check-list item and clears it. Drop the column once every
    # instance has run the conversion.
    amount_prepaid: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(12, 2), nullable=True)
    )
    # RENT-FIN-1: who takes the guest's money (rental_payment.COLLECTIONS) —
    # the platform (pays us out later), we (card, EFT, Bitcoin) or a Finance
    # invoice. NULL = not known; the import fills it from what the mail says,
    # a person can always change it.
    collection: Optional[str] = None
    # RENT-FIN-1: the Finance invoice for a stay paid as `own_invoice`. Its
    # payments are what this stay was paid; they are not copied.
    invoice_id: Optional[int] = Field(default=None, foreign_key="invoices.id", index=True)

    # Set on the first manual edit of an imported booking: from then on the
    # human owns its shape — the iCal sync only follows date moves and never
    # touches status/summary again, nor auto-cancels it (the operator’s test round
    # 2026-07-23: the sync had reverted his curated guest data to "CLOSED").
    user_modified: bool = Field(default=False)

    # Guest-communication automation (Session 9): NEVER on by default — every
    # activation is a deliberate per-booking click (the operator’s "individuell, als
    # ganze Serie, oder gar nicht"). custom reads automation_touchpoints;
    # full_series means all four regardless of the list.
    automation_mode: str = Field(default="off")  # see guest_message.AUTOMATION_MODES
    automation_touchpoints: list = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False)
    )

    # RENT-FIN-3: what the guest asked for on a unit whose bed can be split
    # (BED_SETUPS). NULL = not answered yet; the unit is made up as a double.
    bed_setup: Optional[str] = None
    # RENT-FIN-3 (E6): the per-booking off switch for what the ERP does on its
    # own for this stay: the automatic pre-arrival mail with the bed question,
    # and the payment follow-ups (reminder prompt, personal contact, release).
    auto_followups_off: bool = Field(
        default=False, sa_column_kwargs={"server_default": "false", "nullable": False}
    )

    notes: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    crm_person_id: Optional[int] = Field(default=None, foreign_key="persons.id")

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")  # NULL = iCal import
    cancelled_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
