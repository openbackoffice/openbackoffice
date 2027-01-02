"""Money for a stay, one row per movement (RENT-FIN-1, 2026-12-02).

Until RENT-FIN-1 a booking held everything paid in one field, `amount_prepaid`.
One field cannot hold gross, fee and net at once (a card deposit of R 9'800
arrives as roughly R 9'430 after PayBridge's fee), cannot say where the money
came from, and cannot carry the platform's own id for it. Now:

* `rental_payments` — one movement: a card payment, a NightsBridge transfer,
  a Booking.com or Airbnb payout, an EFT, a Bitcoin payment made outside
  BTCPay, a refund. Its key is the id the platform gave it (Payment ID,
  Reversal ID, transfer number, payout id), UNIQUE per company and source:
  every NightsBridge mail arrives twice (two synced mailboxes receive it), and
  the second copy must not be a second payment.
* `rental_payment_allocations` — which bookings one movement covers. One
  NightsBridge transfer can pay out several guests' card payments; one
  Booking.com Thursday pays several stays.
* `rental_payment_links` — the "Credit card payment link" mails: NightsBridge
  sent the guest a link for the balance. The link lives three days (help
  centre; measured: sent 30 days before arrival). RENT-FIN-3's reminder
  starts here.
* `rental_mail_reads` — which mail the payment reader has looked at and what
  became of it, so a duplicate or an unreadable mail is not read again every
  pass, and an unreadable one has a place to be seen.
* `rental_payment_reviews` — the check list: what the sheet import or the
  conversion of the old field found that does not fit. Nothing there is
  applied silently.

Which movements make a booking "paid", and which only settle money already
counted, is `services/rental_payments.py` (scope sync 2026-12-02: the card
payment counts, the NightsBridge transfer settles it).
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, ForeignKey, Integer, Numeric, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.core import regional

# ── Sources ──────────────────────────────────────────────────────
#: The guest's card, charged by NightsBridge's PayBridge ("Credit card payment").
SOURCE_PAYBRIDGE_CARD = "paybridge_card"
#: NightsBridge paying collected card money into the bank, net of its fee.
SOURCE_NB_TRANSFER = "nb_transfer"
SOURCE_BOOKING_PAYOUT = "booking_payout"
SOURCE_AIRBNB_PAYOUT = "airbnb_payout"
SOURCE_EFT = "eft"
#: Bitcoin received OUTSIDE BTCPay. A BTCPay payment of the guest page lives in
#: `booking_payments` (GS-BTC) and is not copied here: two rows for one payment
#: is the double count this table exists to prevent.
SOURCE_BITCOIN = "bitcoin"
#: Money back to the guest (a card reversal). Negative amounts.
SOURCE_REFUND = "refund"
#: What `amount_prepaid` held and no mail explains (conversion, RENT-FIN-1).
SOURCE_LEGACY = "legacy"

SOURCES = [
    SOURCE_PAYBRIDGE_CARD, SOURCE_NB_TRANSFER, SOURCE_BOOKING_PAYOUT,
    SOURCE_AIRBNB_PAYOUT, SOURCE_EFT, SOURCE_BITCOIN, SOURCE_REFUND, SOURCE_LEGACY,
]

#: Money from (or back to) the guest: these make a booking paid. A NightsBridge
#: transfer is NOT one of them — it settles card payments already counted, and
#: brings their fee and the bank's net.
GUEST_MONEY_SOURCES = [
    SOURCE_PAYBRIDGE_CARD, SOURCE_EFT, SOURCE_BITCOIN, SOURCE_REFUND, SOURCE_LEGACY,
]
#: What a platform that collects pays us for the stays it sold.
PAYOUT_SOURCES = [SOURCE_BOOKING_PAYOUT, SOURCE_AIRBNB_PAYOUT]

# ── State ────────────────────────────────────────────────────────
#: The platform confirmed it (mail, sheet, a person). This is "received" (E10).
STATE_ANNOUNCED = "announced"
#: Found on the bank statement (the monthly tick, E10).
STATE_BANK_CONFIRMED = "bank_confirmed"
STATES = [STATE_ANNOUNCED, STATE_BANK_CONFIRMED]

# ── How a booking is paid ────────────────────────────────────────
#: Booking.com Payments or Airbnb take the guest's money and pay us out.
COLLECTION_PLATFORM = "platform_collects"
#: We take the money: PayBridge card, EFT, Bitcoin.
COLLECTION_WE = "we_collect"
#: An invoice from the Finance module; its payments are the truth.
COLLECTION_INVOICE = "own_invoice"
COLLECTIONS = [COLLECTION_PLATFORM, COLLECTION_WE, COLLECTION_INVOICE]


def _money(nullable: bool = False):
    return Field(
        default=None if nullable else Decimal("0.00"),
        sa_column=Column(Numeric(12, 2), nullable=nullable),
    )


def _set_null_fk(target: str):
    return Field(
        default=None,
        sa_column=Column(
            Integer, ForeignKey(target, ondelete="SET NULL"), nullable=True, index=True,
        ),
    )

#: For a person, wherever a movement is named.
SOURCE_LABELS = {
    SOURCE_PAYBRIDGE_CARD: "Card payment",
    SOURCE_BOOKING_PAYOUT: "Booking.com payout",
    SOURCE_AIRBNB_PAYOUT: "Airbnb payout",
    SOURCE_EFT: "Bank transfer",
    SOURCE_BITCOIN: "Bitcoin payment",
    SOURCE_REFUND: "Refund to the guest",
    SOURCE_LEGACY: "Earlier payment",
    SOURCE_NB_TRANSFER: "Channel manager transfer",
}


class RentalPayment(SQLModel, table=True):
    __tablename__ = "rental_payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source", "external_id",
                         name="uq_rental_payments_tenant_source_external"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    source: str = Field(index=True)                    # see SOURCES
    #: The platform's id for this movement. NULL only for a typed payment
    #: without one (cash, an EFT whose reference nobody noted).
    external_id: Optional[str] = None
    paid_on: date
    #: Gross: what the guest paid (card, EFT) or what a payout settles.
    #: Negative for a refund.
    amount_gross: Decimal = _money()
    #: Fee kept by PayBridge, Booking.com or Airbnb. NULL = not known yet (a
    #: card payment's fee shows only when NightsBridge transfers it).
    fee: Optional[Decimal] = _money(nullable=True)
    #: What reached (or will reach) the bank. NULL = not known yet.
    amount_net: Optional[Decimal] = _money(nullable=True)
    #: The installation's currency unless the writer names one (like invoices).
    currency: str = Field(default_factory=lambda: regional.current().currency)
    state: str = Field(default=STATE_ANNOUNCED, index=True)   # see STATES
    bank_confirmed_at: Optional[datetime] = None
    bank_confirmed_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    #: The line of the bank statement that proves it (RENT-FIN-5). A tick
    #: without one was set by a person.
    bank_transaction_id: Optional[int] = _set_null_fk("bank_transactions_raw.id")
    #: The booking number as the mail or sheet named it ("NB-123…", "HM…",
    #: a Booking.com number), kept so an unmatched movement is matched on the
    #: next pass once the booking exists.
    booking_ref: Optional[str] = Field(default=None, index=True)
    #: A card payment: the NightsBridge transfer that paid it out (its fee and
    #: net come from there).
    settled_by_payment_id: Optional[int] = _set_null_fk("rental_payments.id")
    #: A refund: the card payment it reverses.
    reverses_payment_id: Optional[int] = _set_null_fk("rental_payments.id")
    mail_id: Optional[int] = _set_null_fk("mails.id")
    #: "mail", "sheet", "manual", "conversion", "document", "bank".
    origin: str = Field(default="manual")
    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class RentalPaymentAllocation(SQLModel, table=True):
    """The share of one movement that belongs to one booking. `amount` counts
    toward the booking (gross), `fee` is the platform's share of it."""
    __tablename__ = "rental_payment_allocations"
    __table_args__ = (
        UniqueConstraint("payment_id", "booking_id", name="uq_rental_allocation_payment_booking"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    payment_id: int = Field(
        sa_column=Column(Integer, ForeignKey("rental_payments.id", ondelete="CASCADE"),
                         nullable=False, index=True),
    )
    #: No cascade: a booking with money on it is not deleted (bookings API).
    booking_id: int = Field(foreign_key="bookings.id", index=True)
    amount: Decimal = _money()
    fee: Optional[Decimal] = _money(nullable=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class RentalPaymentLink(SQLModel, table=True):
    """NightsBridge sent the guest a card payment link for the balance."""
    __tablename__ = "rental_payment_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "link_code", name="uq_rental_payment_links_tenant_code"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: The code at the end of the link URL — one per link, so both copies of
    #: the mail name the same one.
    link_code: str
    booking_ref: str = Field(index=True)               # "NB-123…"
    booking_id: Optional[int] = _set_null_fk("bookings.id")
    amount: Optional[Decimal] = _money(nullable=True)
    sent_at: datetime
    mail_id: Optional[int] = _set_null_fk("mails.id")
    created_at: datetime = Field(default_factory=datetime.utcnow)


#: What became of a mail the payment reader looked at.
MAIL_READ_OUTCOMES = ["payment", "refund", "link", "payout", "duplicate", "unreadable"]


class RentalMailRead(SQLModel, table=True):
    __tablename__ = "rental_mail_reads"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    mail_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("mails.id", ondelete="SET NULL"),
                         nullable=True, unique=True),
    )
    kind: str                                          # card | refund | link | airbnb_payout
    outcome: str = Field(index=True)                   # see MAIL_READ_OUTCOMES
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    payment_id: Optional[int] = _set_null_fk("rental_payments.id")
    link_id: Optional[int] = _set_null_fk("rental_payment_links.id")
    #: A person looked at the unreadable mail and set it aside.
    dismissed_at: Optional[datetime] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


REVIEW_STATUSES = ["open", "done", "dismissed"]


class RentalPaymentReview(SQLModel, table=True):
    """One thing on the check list. `dedupe_key` makes the sheet import and
    the conversion idempotent: running them again finds the same item rather
    than a second one, and an item a person closed stays closed."""
    __tablename__ = "rental_payment_reviews"
    __table_args__ = (
        UniqueConstraint("tenant_id", "dedupe_key", name="uq_rental_reviews_tenant_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    booking_id: Optional[int] = _set_null_fk("bookings.id")
    payment_id: Optional[int] = _set_null_fk("rental_payments.id")
    #: The bank line it is about. A line nothing explains (bank_in_unknown) may
    #: be anything on the company's account, so the API shows it with `finance`
    #: only.
    bank_transaction_id: Optional[int] = _set_null_fk("bank_transactions_raw.id")
    #: "sheet" | "conversion" | "document" | "bank"
    origin: str
    #: value_differs | status_differs | to_clarify | no_booking | unmatched_payment
    #: | record_in_finance | legacy_amount, and since RENT-FIN-5
    #: bank_amount_differs | bank_in_unknown | transfer_unsolved | payout_missing
    #: | payout_differs | invoice_total_differs | dates_differ
    kind: str
    dedupe_key: str
    message: str = Field(sa_column=Column(Text, nullable=False))
    erp_value: Optional[str] = None
    sheet_value: Optional[str] = None
    #: value_differs: the booking value "Apply" would write. bank_amount_differs:
    #: the amount the bank shows.
    proposed_value: Optional[Decimal] = _money(nullable=True)
    status: str = Field(default="open", index=True)    # see REVIEW_STATUSES
    resolved_at: Optional[datetime] = None
    resolved_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    resolution_note: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
