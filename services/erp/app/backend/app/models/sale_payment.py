from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, Column, Numeric, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

PROVIDER_BTCPAY = "btcpay"

# Why a sale's payment ended up somewhere a person should look (D2). NULL on the
# ordinary path. Each one is a fact about money that the day-end has to explain.
FLAG_PAID_AFTER_CANCEL = "paid_after_cancel"   # cancelled at the till, paid anyway
FLAG_PAID_AFTER_EXPIRY = "paid_after_expiry"   # invoice ran out, paid anyway
FLAG_PARTIAL_PAYMENT = "partial_payment"       # expired with money on it: refund
FLAG_OVERPAID = "overpaid"                     # more than the total arrived
FLAG_MARKED_IN_BTCPAY = "marked_in_btcpay"     # a person set the status in BTCPay
PAYMENT_FLAGS = [
    FLAG_PAID_AFTER_CANCEL,
    FLAG_PAID_AFTER_EXPIRY,
    FLAG_PARTIAL_PAYMENT,
    FLAG_OVERPAID,
    FLAG_MARKED_IN_BTCPAY,
]


class SalePayment(SQLModel, table=True):
    """The other end of a payment that settles AFTER the sale exists (POS-BTC-1).

    A table of its own rather than columns on `sales`, for two reasons:

    * **Cash is the normal case and has none of this.** A Lightning invoice, an
      address, an expiry and a remote status are the adapter's business; on
      `sales` they would be six columns that are NULL on nearly every row, and
      the next adapter (a card terminal) would add its own six.
    * **A sale is a snapshot, this is a live record.** Everything on `sales` is
      frozen at the moment of the sale so a receipt says the same thing next
      year. This row is rewritten by the reconcile job every minute while the
      money is on its way. Keeping the two apart keeps that promise readable.

    The sale's `payment_status` stays the one number the day-end counts; this
    row explains how it got there. One row per sale — a retry is a new sale.

    `tenant_id` is copied from the sale although the sale already carries it:
    every domain table here has one, and it lets `tenant_scope` filter this
    table directly instead of trusting a join to have been written.
    """

    __tablename__ = "sale_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    sale_id: int = Field(foreign_key="sales.id", unique=True, index=True)
    provider: str = Field(default=PROVIDER_BTCPAY)

    #: BTCPay's invoice id. NULL when creating the invoice failed — the sale is
    #: then voided with the reason, and nothing was ever payable.
    invoice_id: Optional[str] = Field(default=None, index=True, unique=True)
    #: BTCPay's own words, as last seen (`status` / `additionalStatus`).
    remote_status: Optional[str] = None
    remote_additional_status: Optional[str] = None

    amount_btc: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(16, 8), nullable=True))
    amount_sats: Optional[int] = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    #: The string behind the QR: BIP21 with a `lightning=` parameter.
    payment_uri: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    bolt11: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    onchain_address: Optional[str] = None

    #: POS-BTC-2: every payment BTCPay has seen on the invoice, as
    #: `[{"method": "lightning"|"onchain", "id": …, "status": …}]` — on-chain
    #: `<txid>-<vout>`, Lightning the payment hash. Stored rather than asked
    #: live so the day-end and the CSV still show them while the the Bitcoin box is
    #: off. NULL = never read since this column exists (the reconcile job
    #: fills settled sales once); `[]` = read, and nothing was paid.
    #: `none_as_null`: without it SQLAlchemy writes Python None as the JSON
    #: value `null`, and the job's `IS NULL` would never find a row.
    remote_payments: Optional[list] = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True), nullable=True)
    )

    expires_at: Optional[datetime] = None
    #: How long BTCPay keeps watching after expiry. A late payment inside this
    #: window still arrives (Expired + PaidLate), so the job watches until then.
    monitoring_expires_at: Optional[datetime] = None
    last_checked_at: Optional[datetime] = None
    #: The last thing that went wrong talking to BTCPay, in the seller's words.
    last_error: Optional[str] = None

    #: D3: the seller decided not to wait for the on-chain confirmation and
    #: handed the goods over. The sale still counts only once BTCPay settles it.
    released_at: Optional[datetime] = None
    released_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    #: D2: "Cancel" at the till. The invoice stays payable at BTCPay until it
    #: expires (the ERP's key cannot invalidate it), so this is intent, and a
    #: payment that arrives anyway wins.
    cancelled_at: Optional[datetime] = None
    cancelled_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")

    #: See PAYMENT_FLAGS.
    flag: Optional[str] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
