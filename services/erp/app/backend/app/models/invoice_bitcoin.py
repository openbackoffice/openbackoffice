"""Bitcoin payment for an outgoing invoice: the customer's link and what arrived (INV-BTC-1).

the operator, 2026-10-23: customers who like to pay in Bitcoin get a link and a QR on
the invoice PDF, under the bank details, which stay. Same shape as the stay pay
page (models/booking_payment.py), and for the same reasons:

* `invoice_pay_links` — the bearer link. Only the token's sha256 is stored; the
  plaintext is DERIVED (HMAC of secret key, link id and nonce), so a re-rendered
  PDF shows the same link again. Unlike a stay link it has no day limit: it works
  while the invoice has `bitcoin_enabled` and is not replaced (the operator: "bis
  bezahlt"). The rate is fixed only when the customer clicks, so an old link is
  no exchange-rate risk.
* `invoice_bitcoin_payments` — one row per BTCPay invoice. The amount is the
  invoice's outstanding amount at the moment of the click, never from the URL,
  and WITHOUT the stay discount (the operator: the invoice amount). Settled, it writes
  ONE ordinary `Payment` row on the invoice (`payment_id`), so the derived
  "paid", FIN-PAY-1 and FIN-FILE-1 see a payment like any other.

The column names that `booking_bitcoin.apply_snapshot` moves are the same as on
`booking_payments` on purpose: one function maps BTCPay's word to a status for
both, and a second copy of that mapping would be a second place to get
"PaidLate on Expired" wrong.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, Column, Numeric, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.sale_payment import PROVIDER_BTCPAY

INVOICE_BTC_PENDING = "pending"
INVOICE_BTC_SETTLED = "settled"
INVOICE_BTC_FAILED = "failed"


class InvoicePayLink(SQLModel, table=True):
    __tablename__ = "invoice_pay_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    invoice_id: int = Field(foreign_key="invoices.id", index=True)
    #: Mixed into the HMAC.
    nonce: str
    token_hash: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    #: NULL = made by the system (the PDF render created it).
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    revoked_at: Optional[datetime] = None
    last_opened_at: Optional[datetime] = None


class InvoiceBitcoinPayment(SQLModel, table=True):
    __tablename__ = "invoice_bitcoin_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    invoice_id: int = Field(foreign_key="invoices.id", index=True)
    link_id: Optional[int] = Field(default=None, foreign_key="invoice_pay_links.id")
    provider: str = Field(default=PROVIDER_BTCPAY)
    status: str = Field(default=INVOICE_BTC_PENDING, index=True)

    currency: str
    #: What BTCPay was asked for: the outstanding amount at the click.
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    #: "BTC-LN,BTC-CHAIN" or "BTC-CHAIN" above the Lightning limit.
    methods: str

    btcpay_invoice_id: Optional[str] = Field(default=None, index=True, unique=True)
    remote_status: Optional[str] = None
    remote_additional_status: Optional[str] = None
    amount_btc: Optional[Decimal] = Field(default=None, sa_column=Column(Numeric(16, 8), nullable=True))
    amount_sats: Optional[int] = Field(default=None, sa_column=Column(BigInteger, nullable=True))
    payment_uri: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    bolt11: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    onchain_address: Optional[str] = None
    remote_payments: Optional[list] = Field(
        default=None, sa_column=Column(JSONB(none_as_null=True), nullable=True)
    )
    expires_at: Optional[datetime] = None
    monitoring_expires_at: Optional[datetime] = None
    last_checked_at: Optional[datetime] = None
    last_error: Optional[str] = None
    #: sale_payment.PAYMENT_FLAGS (paid_after_expiry, partial_payment, …).
    flag: Optional[str] = None
    settled_at: Optional[datetime] = None
    #: The ledger row this settlement wrote. Unique: one BTCPay invoice is at
    #: most one payment, however often the reconcile sees it settled.
    payment_id: Optional[int] = Field(default=None, foreign_key="payments.id", unique=True)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
