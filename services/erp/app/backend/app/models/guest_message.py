"""
Guest-communication automation (Session 9): a per-booking email series at four
fixed touchpoints — 7 days before arrival, the day before, mid-stay, 3 days
after departure. NEVER on by default (the operator 2026-07-19: "Nie alle, das wäre
Overkill […] Bei High-Touch-Gästen bspw. gar keine Emails") — activation is a
deliberate per-booking choice, and that opt-in default IS the high-touch
protection (D32, no extra CRM flag).

Templates follow the checklist-template pattern (D30): property_id NULL is the
global default set, a property-specific row shadows it per touchpoint.
Subject and body carry {{placeholders}} rendered at send time; unknown
placeholders are rejected at save time so a typo never reaches a guest.

Sends log one row per (booking, touchpoint): sent, failed (retried while the
send window is open) or skipped (window missed — late activation never
back-sends stale mails). The unique constraint doubles as the double-send
guard for the hourly runner.
"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import Column, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

#: Manual-only touchpoints (Session 21, D127). `on_booking` carries the booklet
#: link and the "we look forward to having you" note, and it is deliberately NOT
#: on a schedule: iCal bookings arrive with no guest address at all, so a
#: date-triggered version would skip every single Airbnb and Booking.com stay
#: before anyone had a chance to type the address in. A button on the booking is
#: the only trigger that fires when the data actually exists.
MANUAL_TOUCHPOINTS = ["on_booking", "indemnity_reminder", "bitcoin_payment"]
#: `indemnity_reminder` (GS-1) is manual for the D32 reason: nothing goes to a
#: guest unless somebody chose it. The bell says when it is time (3 days
#: before arrival with no indemnity on file); a human presses the button.
#: `bitcoin_payment` (GS-BTC) likewise: only a guest who asked to pay in
#: Bitcoin gets it (the operator: not pushed on anybody else).

#: The date-driven series the hourly runner owns. `review_7d` joined in Session
#: 21: the review ask is deliberately NOT folded into the thank-you mail, which
#: is the one piece of Airbnb host guidance that is nearly unanimous — a note
#: that thanks and asks in the same breath reads as transactional, and the
#: platform's own review window runs 14 days, so a separate nudge a week out
#: still lands inside it.
SCHEDULED_TOUCHPOINTS = ["before_7d", "before_1d", "during_stay", "after_3d", "review_7d"]

#: RENT-FIN-3 (E5/E6, the D32 amendment): the ONE guest mail that goes on its
#: own, without anybody switching a series on. `before_7d_beds` is the
#: pre-arrival mail with the bed question, for units whose bed can be split
#: (`Property.bed_can_be_split`); on such a unit it takes the place of
#: `before_7d`, so the guest never gets both. Off per booking with
#: `Booking.auto_followups_off`.
AUTO_TOUCHPOINTS = ["before_7d_beds"]

#: RENT-FIN-3: prepared by the ERP, sent by a person, because it carries
#: something only a person can make: the fresh card link from NightsBridge
#: (the operator, scope sync 2026-12-03: "ich schicke die mail immer ab"). Its own
#: panel on the booking, not the generic send button.
ASSISTED_TOUCHPOINTS = ["balance_reminder"]

#: Canonical order for editors, status lists and stored selections.
GUEST_TOUCHPOINTS = MANUAL_TOUCHPOINTS + SCHEDULED_TOUCHPOINTS + AUTO_TOUCHPOINTS + ASSISTED_TOUCHPOINTS

AUTOMATION_MODES = ["off", "full_series", "custom"]
GUEST_SEND_STATUSES = ["sent", "failed", "skipped"]
#: How a `sent` row got there (GUEST-COMM-2). `email` = this system sent it;
#: `manual` = somebody copied the text into the Airbnb chat or WhatsApp and
#: said so. A manual `sent` is as terminal for the runner as an emailed one —
#: that is the point: the guest got it, so the series must not mail it again.
GUEST_SEND_CHANNELS = ["email", "manual"]


class GuestMessageTemplate(SQLModel, table=True):
    __tablename__ = "guest_message_templates"
    # Postgres treats NULLs as distinct, so this constraint only covers
    # property-specific rows; a partial unique index in the migration guards
    # the global set (property_id IS NULL) — same split as the mails table.
    __table_args__ = (
        UniqueConstraint("property_id", "touchpoint", name="uq_guest_template_property_touchpoint"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    # NULL = global default for every property without its own override (D30).
    property_id: Optional[int] = Field(default=None, foreign_key="properties.id", index=True)
    touchpoint: str                          # see GUEST_TOUCHPOINTS
    subject: str
    body_html: str = Field(sa_column=Column(Text, nullable=False))
    # German version (GS-1). Used for a guest whose CRM person is set to 'de';
    # each of the two falls back to the English field on its own when empty,
    # so a half-translated template sends English rather than nothing.
    subject_de: Optional[str] = None
    body_html_de: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class GuestMessageSend(SQLModel, table=True):
    __tablename__ = "guest_message_sends"
    __table_args__ = (
        UniqueConstraint("booking_id", "touchpoint", name="uq_guest_send_booking_touchpoint"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    booking_id: int = Field(foreign_key="bookings.id", index=True)
    touchpoint: str                          # see GUEST_TOUCHPOINTS
    status: str                              # see GUEST_SEND_STATUSES
    due_date: date                           # the touchpoint's scheduled day
    sent_at: Optional[datetime] = None
    # The Sent record created by send_mail() — the full audit trail (recipient,
    # rendered body, thread) lives there; NULL on skipped/failed rows and in
    # the rare delivered-but-not-recorded case (error says so then).
    mail_id: Optional[int] = Field(default=None, foreign_key="mails.id")
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    # see GUEST_SEND_CHANNELS; server default so rows from before the column
    # read as what they were: mails this system sent.
    channel: str = Field(
        default="email", sa_column_kwargs={"server_default": "email", "nullable": False}
    )
    # Who said "sent by hand" — the only record of a manual send, since no
    # Sent mail exists for it. NULL on emailed rows.
    marked_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
