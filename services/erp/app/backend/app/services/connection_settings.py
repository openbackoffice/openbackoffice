"""Credentials for BTCPay and the social channels, entered in Settings (CRED-UI-1).

Until 2026-12-25 these lived in `.env` alone. The installer writes that file
anew at every upgrade, so anything added to it by hand was lost each time. They
now live in `app_settings`, like the company website's: the secrets are
Fernet-encrypted on the way in and never leave the server again, the screen sees
"set / not set" and nothing else.

── Where a value comes from, per field ──────────────────────────────────────

    app_settings row   ->  environment (`settings`)  ->  empty

The same rule as `instance_values`, for the same two reasons. A row that exists
but is EMPTY means "removed": the environment must not quietly fill back in what
an admin took out. And a secret row that cannot be decrypted here (another
machine's key, a restored dump) counts as unset and is reported; it does not fall
through to the environment either, because a silent fallback to a different
credential looks like everything is fine.

`adoptable()` / `adopt_env()` are the way out of `.env`: they copy what the
environment provides into rows, without the values passing any screen.

── Why a cache ──────────────────────────────────────────────────────────────

"Is Bitcoin set up?" is asked synchronously in a dozen places (the till's payment
registry, the TLS context, the pay link on a receipt), none of which holds a
session. So the rows are kept in process memory, loaded at startup, reloaded
after every write and every 30 seconds (`instance.modules_refresh_loop`), the
shape `instance_arming` has. The cache holds the rows as stored, so a secret is
in there as ciphertext. One process only, for the reasons given over there.

Before the first load NOTHING is configured, not even what the environment holds:
the rows may say "removed" or name another store, and nobody has looked yet. A
one-off script therefore has to `await refresh()` first, as it does for arming.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.secrets import SecretDecryptionError, decrypt_secret, encrypt_secret
from app.models.app_setting import AppSetting

logger = logging.getLogger(__name__)

BTCPAY = "btcpay"
SOCIAL = "social"

#: A CA file is a few kilobytes; a bundle of all public roots is about 220.
MAX_CA_CHARS = 300_000


@dataclass(frozen=True)
class Item:
    """One value: its name in the API, its row, and its environment fallback."""

    name: str
    key: str
    env: str
    secret: bool = False


ITEMS: dict[str, tuple[Item, ...]] = {
    BTCPAY: (
        Item("url", "btcpay_url", "btcpay_url"),
        Item("store_id", "btcpay_store_id", "btcpay_store_id"),
        Item("api_key", "btcpay_api_key_enc", "btcpay_api_key", secret=True),
        # The row holds the certificate itself, the environment a PATH to it.
        # Everything that treats the two alike goes through `_env_value`.
        Item("ca_pem", "btcpay_ca_pem", "btcpay_ca_bundle"),
    ),
    SOCIAL: (
        Item("facebook_page_id", "social_facebook_page_id", "content_facebook_page_id"),
        Item("facebook_token", "social_facebook_token_enc", "content_facebook_token", secret=True),
        Item("instagram_account_id", "social_instagram_account_id", "content_instagram_account_id"),
        Item("x_api_key", "social_x_api_key_enc", "content_x_api_key", secret=True),
        Item("x_api_secret", "social_x_api_secret_enc", "content_x_api_secret", secret=True),
        Item("x_access_token", "social_x_access_token_enc", "content_x_access_token", secret=True),
        Item("x_access_secret", "social_x_access_secret_enc", "content_x_access_secret", secret=True),
        Item("x_user_id", "social_x_user_id", "content_x_user_id"),
    ),
}
ALL_KEYS: tuple[str, ...] = tuple(i.key for items in ITEMS.values() for i in items)

_LABELS = {
    "url": "Server address", "store_id": "Store ID", "api_key": "API key",
    "ca_pem": "Certificate authority", "facebook_page_id": "Facebook page ID",
    "facebook_token": "Facebook access token", "instagram_account_id": "Instagram account ID",
    "x_api_key": "X API key", "x_api_secret": "X API key secret",
    "x_access_token": "X access token", "x_access_secret": "X access token secret",
    "x_user_id": "X user ID",
}


# ── What callers get ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class BtcpayConfig:
    url: str = ""
    store_id: str = ""
    api_key: str = field(default="", repr=False)
    #: The certificate authority to trust, and nothing beside it. At most one of
    #: the two is set; neither means the public authorities. Verified either way.
    ca_pem: str = field(default="", repr=False)  # public, but pages long
    ca_path: str = ""
    from_env: tuple[str, ...] = ()
    undecryptable: tuple[str, ...] = ()

    @property
    def configured(self) -> bool:
        return bool(self.url and self.store_id and self.api_key)

    @property
    def own_ca(self) -> bool:
        """A path alone says nothing: it is there on an empty installation too."""
        return bool(self.ca_pem or (self.ca_path and self.url))

    def same_counterparty(self, other: "BtcpayConfig") -> bool:
        """Same server, store, key and trust: what "Test & arm" was a test OF."""
        return (
            (self.url, self.store_id, self.api_key) == (other.url, other.store_id, other.api_key)
            and self.trusted_pem() == other.trusted_pem()
        )

    def trusted_pem(self) -> str:
        """The certificate text whichever way it is stored; "" = public, and a
        path that cannot be read is its own answer rather than "public"."""
        if self.ca_path:
            return _read_ca_file(self.ca_path) or f"unreadable:{self.ca_path}"
        return self.ca_pem.strip()


@dataclass(frozen=True)
class SocialConfig:
    facebook_page_id: str = ""
    facebook_token: str = field(default="", repr=False)
    instagram_account_id: str = ""
    x_api_key: str = field(default="", repr=False)
    x_api_secret: str = field(default="", repr=False)
    x_access_token: str = field(default="", repr=False)
    x_access_secret: str = field(default="", repr=False)
    x_user_id: str = ""
    from_env: tuple[str, ...] = ()
    undecryptable: tuple[str, ...] = ()

    @property
    def meta_configured(self) -> bool:
        return bool(self.facebook_token and self.facebook_page_id)

    @property
    def x_configured(self) -> bool:
        return bool(
            self.x_api_key and self.x_api_secret
            and self.x_access_token and self.x_access_secret and self.x_user_id
        )

    @property
    def configured(self) -> bool:
        return self.meta_configured or self.x_configured


# ── The cache ────────────────────────────────────────────────────────────────

_rows: Optional[dict[str, str]] = None  # None = never loaded = nothing configured


def set_rows(rows: Optional[Mapping[str, str]]) -> None:
    """Replace the cache. Used by the loaders and by tests."""
    global _rows
    _rows = None if rows is None else dict(rows)


async def load(session: AsyncSession) -> dict[str, str]:
    # A column select, not `session.get()`: that answers from the identity map.
    found = (
        await session.exec(select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(ALL_KEYS)))
    ).all()
    return {key: (value or "").strip() for key, value in found}


async def refresh() -> None:
    """Reload the cache. A failure keeps the previous rows: a database hiccup
    must neither switch Bitcoin off nor bring a removed credential back."""
    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            set_rows(await load(session))
    except Exception:  # pragma: no cover - defensive
        logger.warning("connection settings: reload failed, keeping the previous values", exc_info=True)


# ── Resolution ───────────────────────────────────────────────────────────────

def _env(item: Item) -> str:
    return str(getattr(settings, item.env, "") or "").strip()


def _resolve(group: str, rows: Mapping[str, str]) -> tuple[dict[str, str], list[str], list[str]]:
    """(values, names answered by the environment, names that cannot be read)."""
    values: dict[str, str] = {}
    from_env: list[str] = []
    broken: list[str] = []
    for item in ITEMS[group]:
        if item.key not in rows:
            values[item.name] = _env(item)
            if values[item.name]:
                from_env.append(item.name)
            continue
        raw = rows[item.key]
        if item.secret and raw:
            try:
                raw = decrypt_secret(raw)
            except SecretDecryptionError:
                broken.append(item.name)
                raw = ""
        values[item.name] = raw
    return values, from_env, broken


def btcpay_from(rows: Mapping[str, str]) -> BtcpayConfig:
    values, from_env, broken = _resolve(BTCPAY, rows)
    ca_pem, ca_path = values["ca_pem"], ""
    if "ca_pem" in from_env:
        # The compose file sets this path on EVERY installation, whether or not
        # a file is there. As long as Settings holds no address a missing file
        # is a fault and is reported, as it always was. An address entered in
        # Settings with no certificate and no file means: the public authorities.
        ca_pem, ca_path = "", ca_pem
        if "btcpay_url" in rows and not Path(ca_path).is_file():
            ca_path = ""
        if not ca_path or not values["url"]:
            from_env.remove("ca_pem")
    return BtcpayConfig(
        url=values["url"].rstrip("/"), store_id=values["store_id"], api_key=values["api_key"],
        ca_pem=ca_pem, ca_path=ca_path,
        from_env=tuple(from_env), undecryptable=tuple(broken),
    )


def social_from(rows: Mapping[str, str]) -> SocialConfig:
    values, from_env, broken = _resolve(SOCIAL, rows)
    return SocialConfig(**values, from_env=tuple(from_env), undecryptable=tuple(broken))


def btcpay() -> BtcpayConfig:
    """BTCPay as this process knows it right now. Cheap; never cached by callers."""
    return BtcpayConfig() if _rows is None else btcpay_from(_rows)


def social() -> SocialConfig:
    return SocialConfig() if _rows is None else social_from(_rows)


# ── Writing ──────────────────────────────────────────────────────────────────

def _read_ca_file(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def read_certificates(pem: str) -> list:
    """The certificates in a PEM text, or ValueError with a sentence to show."""
    from cryptography import x509

    if "PRIVATE KEY" in pem:
        raise ValueError(
            "This contains a private key. Paste only the certificate, and replace that key: "
            "it should not have left its server."
        )
    try:
        return x509.load_pem_x509_certificates(pem.encode("utf-8"))
    except ValueError as exc:
        raise ValueError(
            "Not a certificate. Paste the PEM text, from -----BEGIN CERTIFICATE----- "
            "to -----END CERTIFICATE-----."
        ) from exc


def validate(item: Item, value: str) -> str:
    """The cleaned value, or ValueError with a sentence for the screen. The
    sentence names the field and never repeats what was pasted."""
    value = (value or "").strip()
    label = _LABELS[item.name]
    if not value:
        return ""
    if item.name == "ca_pem":
        if len(value) > MAX_CA_CHARS:
            raise ValueError(f"{label}: too long for a certificate.")
        value = value.replace("\r\n", "\n")
        read_certificates(value)
        return value + "\n"
    if re.search(r"\s", value):
        # Copy/paste brings a newline at the END more often than not (stripped
        # above); whitespace inside is a paste of the wrong thing.
        raise ValueError(f"{label}: contains whitespace. Paste the value on its own.")
    if item.name == "url":
        # https only. This server tells the ERP that money arrived; without TLS
        # anyone on the network can say so. No user, query or fragment either.
        if not re.fullmatch(r"https://(\[[0-9A-Fa-f:.]+\]|[^/?#@:\[\]]+)(:\d{1,5})?(/[^?#@]*)?", value):
            raise ValueError(f"{label}: must be an https:// address, with a port if it needs one.")
        return value.rstrip("/")
    if item.name == "store_id":
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError(f"{label}: letters and digits only. It is in BTCPay under Store settings, General.")
        return value
    if item.name in ("facebook_page_id", "instagram_account_id", "x_user_id"):
        if not re.fullmatch(r"\d+", value):
            raise ValueError(f"{label}: the numeric id, not the name or handle.")
        return value
    return value


def encode(group: str, updates: Mapping[str, Optional[str]]) -> dict[str, str]:
    """Validated updates as rows. None = leave alone, "" = remove."""
    items = {i.name: i for i in ITEMS[group]}
    out: dict[str, str] = {}
    for name, value in updates.items():
        if value is None:
            continue
        item = items[name]  # KeyError = wiring bug
        clean = validate(item, value)
        out[item.key] = encrypt_secret(clean) if item.secret and clean else clean
    return out


def adoptable(group: str, rows: Mapping[str, str]) -> dict[str, str]:
    """What the environment provides and no row answers yet, by name."""
    names = (btcpay_from(rows) if group == BTCPAY else social_from(rows)).from_env
    out: dict[str, str] = {}
    for item in ITEMS[group]:
        if item.name in names:
            value = _env(item)
            if item.name == "ca_pem":
                value = _read_ca_file(value)
                if not value:
                    raise ValueError(
                        f"{_LABELS['ca_pem']}: the file named in the server's .env cannot be read. "
                        "Paste the certificate here instead."
                    )
            out[item.name] = value
    return out


async def store(session: AsyncSession, rows: Mapping[str, str], user_id: int) -> None:
    """Write encoded rows and make them take effect in this process at once."""
    for key, value in rows.items():
        if key not in ALL_KEYS:
            raise KeyError(key)
        row = await session.get(AppSetting, key)
        if row is None:
            row = AppSetting(key=key, value=value, updated_by_user_id=user_id)
        else:
            row.value = value
            row.updated_at = datetime.utcnow()
            row.updated_by_user_id = user_id
        session.add(row)
    await session.commit()
    set_rows(await load(session))


# ── For the settings screen ──────────────────────────────────────────────────

def describe_ca(config: BtcpayConfig) -> tuple[Optional[str], Optional[datetime]]:
    """(who the trusted authority is, when it expires). (None, None) = public,
    or a file that cannot be read; `btcpay.tls_context` words that one."""
    pem = config.ca_pem or (_read_ca_file(config.ca_path) if config.ca_path else "")
    if not pem:
        return None, None
    try:
        certs = read_certificates(pem)
    except ValueError:
        return None, None
    first = min(certs, key=lambda c: c.not_valid_after_utc)
    return first.subject.rfc4514_string(), first.not_valid_after_utc.astimezone(timezone.utc)


async def open_bitcoin_payments(session: AsyncSession) -> int:
    """Bitcoin payments still being waited for: till, guest links, invoices.

    The ERP can only ask about them at the store they were opened in, so
    removing BTCPay or changing the store leaves them unanswered."""
    from sqlalchemy import func

    from app.models.booking_payment import BOOKING_PAYMENT_PENDING, BookingPayment
    from app.models.invoice_bitcoin import INVOICE_BTC_PENDING, InvoiceBitcoinPayment
    from app.models.sale import PAYMENT_PENDING, Sale
    from app.models.sale_payment import PROVIDER_BTCPAY, SalePayment

    till = await session.scalar(
        select(func.count()).select_from(SalePayment).join(Sale, Sale.id == SalePayment.sale_id)
        .where(SalePayment.provider == PROVIDER_BTCPAY, SalePayment.invoice_id.is_not(None),
               Sale.payment_status == PAYMENT_PENDING)
    )
    guests = await session.scalar(
        select(func.count()).select_from(BookingPayment)
        .where(BookingPayment.invoice_id.is_not(None), BookingPayment.status == BOOKING_PAYMENT_PENDING)
    )
    invoices = await session.scalar(
        select(func.count()).select_from(InvoiceBitcoinPayment)
        .where(InvoiceBitcoinPayment.btcpay_invoice_id.is_not(None),
               InvoiceBitcoinPayment.status == INVOICE_BTC_PENDING)
    )
    return int(till or 0) + int(guests or 0) + int(invoices or 0)
