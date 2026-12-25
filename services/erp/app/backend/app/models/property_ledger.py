"""
Asset-local finance ledger — deliberately DECOUPLED from the Finance module
(the operator, 2026-07-20): Finance records real, invoiced in/outgoing documents;
Airbnb/Booking payouts are uninvoiced and land here, per guest where possible.
No property_id on Invoice/IncomingInvoice, no link in either direction.

ROI semantics (hard-wired, session-5 prompt points 8+9):
- investment raises the capital base (denominator) — CapEx;
- expense reduces the net result (numerator) — OpEx;
- net = Σ income − Σ expense; ROI % = net / Σ investment × 100;
- annualized (MVP): ROI % ÷ years since the first investment entry (linear).

No tenant_id — a documented exception to the every-domain-table rule (like
kb_links): the entry hangs off the property, and the operator explicitly does NOT
want costs split by company ("eine trennung der ausgaben/kosten muss nicht
geschehen, wir wollen nur die nackten zahlen sehen" — expenses historically ran
through tenant A while rentals operate under tenant B).

`is_auto` marks utility entries derived from meter readings: locked against
manual edit/delete (409) — corrections go through the meter values on the
booking, which recalculates the entry in place (the partial unique index makes
that upsert race-safe).
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, ForeignKey, Index, Integer, Numeric, Text, text
from sqlmodel import Field, SQLModel

LEDGER_ENTRY_TYPES = ["investment", "income", "expense"]

# Category whitelist per entry type (session-5 prompt, point 8 — verbatim).
LEDGER_CATEGORIES: dict[str, list[str]] = {
    "income": ["airbnb", "booking_com", "direct", "other"],
    "expense": [
        "utilities_electricity", "utilities_water",
        "maintenance", "repair", "insurance", "other",
    ],
    "investment": ["acquisition", "renovation", "furnishing", "equipment"],
}

# utilities_water stays a MANUAL category above — only electricity is
# auto-derived since finetuning round 1 (2026-07-21).
AUTO_UTILITY_CATEGORIES = ["utilities_electricity"]


class PropertyLedgerEntry(SQLModel, table=True):
    __tablename__ = "property_ledger_entries"
    # At most ONE auto-derived entry per booking and utility category —
    # recalculation updates in place instead of stacking duplicates.
    __table_args__ = (
        Index(
            "uq_property_ledger_auto_booking_category",
            "booking_id", "category",
            unique=True,
            postgresql_where=text("is_auto"),
        ),
        # One ledger entry per incoming invoice (FB10, IMP3). v1 books a paid
        # bill against ONE property — no split across properties — and the rule
        # is enforced in the database rather than in the handler, because a
        # double-click is exactly how the second entry would be born.
        Index(
            "uq_property_ledger_incoming_invoice",
            "incoming_invoice_id",
            unique=True,
            postgresql_where=text("incoming_invoice_id IS NOT NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    property_id: int = Field(foreign_key="properties.id", index=True)
    # Set on per-guest entries (payout, derived utilities); NULL for
    # property-level entries (renovation, insurance, …).
    booking_id: Optional[int] = Field(default=None, foreign_key="bookings.id", index=True)

    entry_type: str                          # see LEDGER_ENTRY_TYPES
    category: str                            # validated against LEDGER_CATEGORIES[entry_type]
    # Always positive; the sign lives in entry_type.
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    entry_date: date = Field(index=True)

    note: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    is_auto: bool = Field(default=False)

    # The paid incoming invoice this entry books (FB10, IMP3). NULL on every
    # ordinary entry — manual or auto-derived.
    #
    # A BACK-LINK, not a foreign key on the invoice: the module boundary at the
    # top of this file still holds, Finance does not learn about properties, and
    # the ROI keeps reading exactly one table. What it buys is that a supplier
    # bill the operator paid for the tenant A furnishing can raise the capital base of
    # the property it was for, which was previously only possible by typing the
    # amount a second time.
    #
    # ON DELETE SET NULL, mirroring mail_attachments.incoming_invoice_id: both
    # delete paths refuse while an assignment exists (409), so this only catches
    # a route nobody thought of — and the survivable outcome there is a ledger
    # entry that lost its receipt, never a 500 or a vanished booking.
    #
    # The entry is NOT is_auto: a person chose the property, the type and the
    # category, so it stays editable like anything else they typed.
    incoming_invoice_id: Optional[int] = Field(
        default=None,
        sa_column=Column(
            Integer,
            ForeignKey("incoming_invoices.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")  # NULL = auto
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
