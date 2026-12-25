from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import Column, Numeric
from sqlmodel import Field, SQLModel

from app.core import regional

# How the money arrived. The enum exists in full from day one although only cash
# is wired (D84 "vorbauen"): a real terminal — the Bitcoinize machine, or a card
# reader — becomes an adapter in services/pos_payments.py, not a schema change
# and not a second sale flow. See that module for why the outcome is a return
# value rather than a flag the endpoint sets.
PAYMENT_METHODS = ["cash", "card", "bitcoin"]

# The life of the MONEY, separate from the life of the document below. Cash
# settles inside the request; a terminal payment would sit in "pending" until
# the device confirms, which is exactly the state this column exists for.
PAYMENT_PENDING = "pending"
PAYMENT_SETTLED = "settled"
PAYMENT_FAILED = "failed"
PAYMENT_STATUSES = [PAYMENT_PENDING, PAYMENT_SETTLED, PAYMENT_FAILED]


class Sale(SQLModel, table=True):
    """One trip to the till: a basket, a payment, a receipt.

    Tenant-bound (D83). Sales do NOT flow into Finance (D85): POS cash is money
    that has already moved, while the Finance cashflow and outstanding tiles are
    about money still expected. Mixing them makes both unreadable. The day-end
    view lives in the POS module, over this table.
    """

    __tablename__ = "sales"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    #: RCP_F20260728-001 — sequential per company per day, see
    #: services/receipt_numbering.py for why it is not the invoice scheme.
    receipt_number: str = Field(unique=True, index=True)

    #: Nullable so purging a user account leaves the receipt intact and merely
    #: unattributed (services/user_purge.py bucket 2). A till receipt is a
    #: business record; it must not disappear with a staff member.
    seller_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    sold_at: datetime = Field(default_factory=datetime.utcnow, index=True)

    payment_method: str = Field(default="cash")  # see PAYMENT_METHODS
    payment_status: str = Field(default=PAYMENT_SETTLED)  # see PAYMENT_STATUSES
    #: Whatever the adapter hands back to identify the transaction at the other
    #: end (a terminal's transaction id, a payment hash). Cash has none.
    payment_reference: Optional[str] = None
    paid_at: Optional[datetime] = None

    # NI-2 b2: the installation's currency when the writer names none. Every
    # route that creates one of these sets the company's own explicitly.
    currency: str = Field(default_factory=lambda: regional.current().currency)
    #: Totals are STORED, not recomputed from the lines. Same reason the lines
    #: snapshot their price: a receipt handed to a guest must still say the same
    #: thing next year.
    subtotal_amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    vat_amount: Decimal = Field(default=Decimal("0.00"), sa_column=Column(Numeric(12, 2)))
    total_amount: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    #: GS-BTC: the Bitcoin discount, already taken off `total_amount` (and VAT
    #: backed out of what was actually paid). The lines keep their shelf
    #: prices, so lines − discount = total. 0 for every other method.
    discount_amount: Decimal = Field(
        default=Decimal("0.00"), sa_column=Column(Numeric(12, 2), nullable=False, server_default="0")
    )
    #: The percentage of that day, frozen like everything on a receipt.
    discount_percent: Optional[Decimal] = Field(
        default=None, sa_column=Column(Numeric(5, 2), nullable=True)
    )
    #: NI-4: the rate the included VAT was taken out at; NULL = no VAT.
    vat_rate: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(6, 4), nullable=True))

    #: A mis-punch is voided, never deleted — the receipt number was already
    #: handed out and a gap in the sequence is unexplainable at day-end. Voided
    #: sales are excluded from every total and marked on their receipt.
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    voided_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    #: When this became a real sale, and by what. NULL = not in the books: it
    #: is in no total and not in profit and loss. The rule is in
    #: services/sale_books.py.
    recorded_at: Optional[datetime] = None
    recorded_via: Optional[str] = None

    note: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class SaleLine(SQLModel, table=True):
    """One basket line, frozen at the moment of sale.

    Everything a receipt prints is copied here rather than read through
    product_id: raising the price of a beer tomorrow must not silently rewrite
    what today's guest was charged. This is the deliberate OPPOSITE of the
    invoice bill-to link (2026-07-01), which reads live CRM data on purpose —
    the difference is that an invoice is re-rendered on demand while a receipt
    was already handed over.

    product_id stays as the link for reporting ("how many Castles this month"),
    which is why a product that has ever been sold can no longer be deleted,
    only deactivated.
    """

    __tablename__ = "sale_lines"

    id: Optional[int] = Field(default=None, primary_key=True)
    sale_id: int = Field(foreign_key="sales.id", index=True)
    product_id: int = Field(foreign_key="products.id", index=True)

    #: Snapshots. Not conveniences — see the class docstring.
    description: str
    category: Optional[str] = None

    quantity: Decimal = Field(default=Decimal("1"), sa_column=Column(Numeric(12, 2)))
    unit_price: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    line_total: Decimal = Field(sa_column=Column(Numeric(12, 2)))
    sort_order: int = Field(default=0)
