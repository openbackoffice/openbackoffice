"""Bitcoin payment for a stay: the guest's link and what arrived (GS-BTC).

Website guests book through NightsBridge, which offers card and EFT only. The
way around its paywall (the operator, 2026-10-08): the guest chooses EFT there, the
booking mail reaches the ERP as before, and the guest pays the open amount on
the ERP's own page `/pay/{token}`, two percent cheaper. BTCPay stays on the
the Bitcoin box in the LAN; the page asks the ERP, and only the ERP talks to BTCPay.

Two tables:

* `booking_pay_links` — the bearer link. The token is never stored, only its
  sha256 (like receipt links). Unlike a receipt link the SAME link has to be
  shown again and again (in the confirmation mail, the one-week mail, the copy
  button), so the plaintext is DERIVED: HMAC(secret key, link id + nonce), see
  services/booking_bitcoin.py. A database copy alone yields no working link.
  It expires at the end of the arrival day (the operator: "dann können wir beim
  Check-in noch persönlich sicherstellen, dass beglichen wurde").
* `booking_payments` — one row per BTCPay invoice. A guest who lets one invoice
  run out and clicks again gets a second row at the new rate; the amount in
  ZAR comes from the booking every time, never from the URL.
"""
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import BigInteger, Column, Numeric, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.sale_payment import PROVIDER_BTCPAY

BOOKING_PAYMENT_PENDING = "pending"
BOOKING_PAYMENT_SETTLED = "settled"
BOOKING_PAYMENT_FAILED = "failed"
BOOKING_PAYMENT_STATUSES = [BOOKING_PAYMENT_PENDING, BOOKING_PAYMENT_SETTLED, BOOKING_PAYMENT_FAILED]


class BookingPayLink(SQLModel, table=True):
    __tablename__ = "booking_pay_links"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    booking_id: int = Field(foreign_key="bookings.id", index=True)
    #: Mixed into the HMAC; a new link for the same booking gets a new one.
    nonce: str
    token_hash: str = Field(unique=True, index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    #: NULL = made by the system (the guest mail rendered the placeholder).
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id")
    #: Set by "New link" on the booking: the old one answers 404 from then on.
    revoked_at: Optional[datetime] = None
    last_opened_at: Optional[datetime] = None
    #: When the link first went to the guest: a sent mail carried it, it was
    #: copied for the chat, a person made it on the booking, or the guest
    #: opened it. NULL = it never left the system, and the bell stays quiet
    #: when it runs out (BTC-PHANTOM-1, 2026-10-24).
    shared_at: Optional[datetime] = None


class BookingPayment(SQLModel, table=True):
    __tablename__ = "booking_payments"

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    booking_id: int = Field(foreign_key="bookings.id", index=True)
    link_id: Optional[int] = Field(default=None, foreign_key="booking_pay_links.id")
    provider: str = Field(default=PROVIDER_BTCPAY)
    status: str = Field(default=BOOKING_PAYMENT_PENDING, index=True)

    currency: str
    #: The open amount this invoice settles, at card/EFT price.
    list_amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    discount_percent: Decimal = Field(sa_column=Column(Numeric(5, 2), nullable=False))
    discount_amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    #: What BTCPay was asked for: list_amount − discount_amount.
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    #: "BTC-LN,BTC-CHAIN" or "BTC-CHAIN" above the Lightning limit.
    methods: str

    invoice_id: Optional[str] = Field(default=None, index=True, unique=True)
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

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
