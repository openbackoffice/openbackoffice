"""BTCPay Server, Greenfield API — the only place the ERP talks to it (POS-BTC-1).

What the ERP may do there is deliberately narrow, and the API key enforces it,
not this file: create an invoice and read invoices, for ONE store. BTCPay owns
the ZAR→BTC rate (Luno), the invoice life cycle and the connection to Core
Lightning and the node; the ERP never sees key material and cannot move money.
`check_key` measures that on every "Test & arm" instead of trusting a label.

Everything below was checked against the BTCPay Server SOURCE at tag v2.4.4 —
the version on the the Bitcoin box, 2026-09-30 — not against older documentation:

  * invoice `status`: New, Processing, Expired, Invalid, Settled
    (BTCPayServer.Client/Models/InvoiceData.cs)
  * `additionalStatus`: None, PaidLate, PaidPartial, Marked, PaidOver
    (InvoiceExceptionStatus.cs). ⚠️ A payment that arrives AFTER expiry leaves
    the invoice at `Expired` and only sets `PaidLate` (HostedServices/
    InvoiceWatcher.cs:118) — a plain "Expired → failed" would void a sale that
    was paid. services/pos_bitcoin.py is where that is handled.
  * payment method ids: `BTC-LN`, `BTC-CHAIN` (v2 naming; v1 said `BTC` and
    `BTC_LightningLike`)
  * permissions (GreenfieldInvoiceController.cs): create = `cancreateinvoice`;
    read, `?includePaymentMethods=true` and `.../activate` = `canviewinvoices`;
    marking an invoice Invalid needs `canmodifyinvoices` — which could equally
    mark one Settled without any money, so the ERP does not hold it (D2).
  * `GET /api/v1/stores/{id}` needs `canviewstoresettings`, which the key does
    not have, so it cannot serve as the health check the session prompt named.
    `GET /api/v1/api-keys/current` works for every key and returns its
    permissions, which is the better check anyway.

TLS: BTCPay's certificate comes from the the Bitcoin box's own CA ("<host> Local Root
CA" → "StartOS Local Intermediate CA", IP SAN 192.0.2.10, measured). The
container verifies against that root and nothing else. A BTCPay with a publicly
trusted certificate needs no CA entered and is verified against the public
authorities (CRED-UI-1). There is no
`verify=False` anywhere in this file, and none may be added: an unverified
connection to the thing that says "paid" is a till anyone on the WLAN can
answer for.
"""
from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

import httpx

from app.core.config import settings
from app.services import connection_settings, outbound_http

logger = logging.getLogger(__name__)

ARMING_CHANNEL = "btcpay"

LIGHTNING = "BTC-LN"
ONCHAIN = "BTC-CHAIN"
#: Asked for explicitly so a store that also offers LNURL or an altcoin cannot
#: put a third prompt on the till screen that the QR does not cover.
PAYMENT_METHODS = (LIGHTNING, ONCHAIN)

#: The two rights the ERP needs, and the only two it may hold. Anything else on
#: the key fails "Test & arm" — see `check_key`.
REQUIRED_PERMISSIONS = ("btcpay.store.cancreateinvoice", "btcpay.store.canviewinvoices")

SATS_PER_BTC = Decimal(100_000_000)


def method_label(method_id: str) -> str:
    """`BTC-LN` → "lightning", `BTC-CHAIN` → "onchain"; anything else as is."""
    return {LIGHTNING: "lightning", ONCHAIN: "onchain"}.get(method_id, method_id)


def invoice_admin_url(invoice_id: Optional[str]) -> Optional[str]:
    """BTCPay's own page for one invoice — the day-end links there (POS-BTC-2).

    `GET /invoices/{invoiceId}` in UIInvoiceController.UI.cs at v2.4.4,
    behind a BTCPay LOGIN (cookie) with `CanViewInvoices`. Chosen by the operator
    over a block explorer: it shows Lightning and on-chain alike, and it asks
    no third party, so no public server learns which IP looked at which
    payment. The price is that whoever clicks needs the LAN and a BTCPay
    account — the ERP's API key is no login and is never handed out.
    """
    url = connection_settings.btcpay().url
    if not invoice_id or not url:
        return None
    return f"{url}/invoices/{invoice_id}"

#: Test seam: a transport replaces the network in the suite (httpx.MockTransport).
#: None in the running app.
_transport: Optional[httpx.AsyncBaseTransport] = None


# ── Errors: in the seller's words, split by what to do about them ────────────

class BTCPayError(Exception):
    """Base. The message is shown at the till, so it says what to do."""


class BTCPayNotConfigured(BTCPayError):
    """Settings incomplete or the CA file unreadable. Bitcoin is greyed out."""


class BTCPayUnreachable(BTCPayError):
    """Network, timeout or a 5xx: try again, or take cash."""


class BTCPayRejected(BTCPayError):
    """A 4xx: wrong key, missing permission, bad request. Retrying won't fix it."""


# ── What comes back ──────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PromptPayment:
    status: str  # Invalid | Processing | Settled
    value: Decimal
    #: Measured on the real server (POS-BTC-1): on-chain `<txid>-<vout>`
    #: (66 chars), Lightning the payment hash (64 hex). Empty if absent.
    id: str = ""


@dataclass(frozen=True)
class PaymentPrompt:
    """One way to pay an invoice: its Lightning invoice or its on-chain address."""

    method_id: str
    activated: bool
    destination: str
    payment_link: str
    #: In BTC. What the guest's wallet is asked for.
    amount: Decimal
    due: Decimal
    payments: tuple[PromptPayment, ...] = ()


@dataclass(frozen=True)
class InvoiceSnapshot:
    id: str
    status: str
    additional_status: str
    amount: Decimal
    currency: str
    expires_at: Optional[datetime]
    monitoring_expires_at: Optional[datetime]
    order_id: Optional[str]
    prompts: tuple[PaymentPrompt, ...] = field(default_factory=tuple)

    def prompt(self, method_id: str) -> Optional[PaymentPrompt]:
        for p in self.prompts:
            if p.method_id == method_id and p.activated and p.destination:
                return p
        return None

    @property
    def bolt11(self) -> Optional[str]:
        p = self.prompt(LIGHTNING)
        return p.destination if p else None

    @property
    def onchain_address(self) -> Optional[str]:
        p = self.prompt(ONCHAIN)
        return p.destination if p else None

    @property
    def amount_btc(self) -> Optional[Decimal]:
        """The amount in BTC. On-chain carries the network fee BTCPay may add,
        so Lightning's figure is preferred when both exist."""
        p = self.prompt(LIGHTNING) or self.prompt(ONCHAIN)
        return p.amount if p else None

    @property
    def payment_records(self) -> list[dict[str, str]]:
        """Every payment BTCPay has seen on this invoice, as stored on
        `SalePayment.remote_payments` (POS-BTC-2): which way it came, its id
        and BTCPay's status for it. Payments without an id are skipped — there
        is nothing to look up."""
        return [
            {"method": method_label(prompt.method_id), "id": p.id, "status": p.status}
            for prompt in self.prompts
            for p in prompt.payments
            if p.id
        ]

    @property
    def amount_sats(self) -> Optional[int]:
        btc = self.amount_btc
        return int((btc * SATS_PER_BTC).to_integral_value()) if btc is not None else None

    @property
    def payment_uri(self) -> Optional[str]:
        """The ONE string behind the QR (BIP21 with a `lightning=` parameter).

        Every wallet finds its way: an on-chain wallet reads the address and the
        amount, a Lightning wallet the `lightning=` invoice, and a wallet that
        can do both chooses Lightning. That is BTCPay's own "unified QR", built
        here because the till renders its own QR rather than an iframe of the
        checkout page.

        Built FROM BTCPay's on-chain payment link rather than from the address:
        that link is already a BIP21 URI with the amount formatted the way
        BTCPay formats it, so the only thing added here is the one parameter.
        """
        onchain = self.prompt(ONCHAIN)
        lightning = self.prompt(LIGHTNING)
        if onchain:
            uri = onchain.payment_link or f"bitcoin:{onchain.destination}"
            if lightning:
                uri += ("&" if "?" in uri else "?") + f"lightning={lightning.destination}"
            return uri
        if lightning:
            return lightning.payment_link or f"lightning:{lightning.destination}"
        return None


# ── Plumbing ─────────────────────────────────────────────────────────────────

def tls_context() -> ssl.SSLContext:
    """Verify against the installation's own CA and only against it, or against
    the public authorities when it has none. Never unverified."""
    config = connection_settings.btcpay()
    if config.ca_pem:
        try:
            return ssl.create_default_context(cadata=config.ca_pem)
        except (ssl.SSLError, ValueError) as exc:
            raise BTCPayNotConfigured(f"The BTCPay certificate in Settings is not readable: {exc}") from exc
    path = config.ca_path
    if not path:
        # httpx's own default: the public authorities, hostname and chain checked.
        return httpx.create_ssl_context(trust_env=False)
    if not Path(path).is_file():
        raise BTCPayNotConfigured(f"BTCPay CA file not found at {path}.")
    try:
        return ssl.create_default_context(cafile=path)
    except (ssl.SSLError, OSError) as exc:
        raise BTCPayNotConfigured(f"BTCPay CA file is not a readable certificate: {exc}") from exc


def _client_kwargs() -> dict[str, Any]:
    config = connection_settings.btcpay()
    if not config.configured:
        raise BTCPayNotConfigured("Bitcoin is not set up on this till.")
    kwargs: dict[str, Any] = dict(
        base_url=config.url,
        headers={
            "Authorization": f"token {config.api_key}",
            "Accept": "application/json",
        },
        timeout=settings.btcpay_timeout_seconds,
        # BTCPay never redirects an API call; following one would be the only
        # way this client could end up talking to somewhere else.
        follow_redirects=False,
    )
    if _transport is not None:
        kwargs["transport"] = _transport
    else:
        kwargs["verify"] = tls_context()
    return kwargs


async def _request(method: str, path: str, **kwargs: Any) -> Any:
    """The one door (like `brevo._request`): the suite's refusal fixture and
    the error mapping hang here, and the client comes from
    `outbound_http.client` — the only place allowed to open one (SAFE-1b, T4),
    which also makes the arming check before anything resolves a hostname.
    A call that grew beside this function would slip past all three."""
    try:
        async with outbound_http.client(
            ARMING_CHANNEL,
            context=f"BTCPay {method} {path.split('?')[0]}",
            **_client_kwargs(),
        ) as client:
            response = await client.request(method, path, **kwargs)
    except httpx.TimeoutException as exc:
        raise BTCPayUnreachable("BTCPay did not answer in time.") from exc
    except httpx.HTTPError as exc:
        # Includes certificate failures, which is intended: a certificate that
        # does not verify is a BTCPay we must not believe.
        raise BTCPayUnreachable(f"BTCPay is not reachable: {exc.__class__.__name__}") from exc

    if response.status_code >= 500:
        raise BTCPayUnreachable(f"BTCPay answered {response.status_code}.")
    if response.status_code in (401, 403):
        raise BTCPayRejected(
            f"BTCPay refused the API key ({response.status_code}). Check the key and its permissions."
        )
    if response.status_code >= 400:
        raise BTCPayRejected(f"BTCPay rejected the request ({response.status_code}): {_api_message(response)}")
    try:
        return response.json()
    except ValueError as exc:
        raise BTCPayUnreachable("BTCPay answered with something that is not JSON.") from exc


def _api_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:160]
    if isinstance(body, dict):
        return str(body.get("message") or body.get("code") or body)[:160]
    if isinstance(body, list):  # validation errors come as a list
        return "; ".join(str(e.get("message", e)) for e in body if isinstance(e, dict))[:160]
    return str(body)[:160]


def _dec(value: Any) -> Decimal:
    try:
        return Decimal(str(value)) if value not in (None, "") else Decimal("0")
    except InvalidOperation:
        return Decimal("0")


def _ts(value: Any) -> Optional[datetime]:
    """Unix seconds → naive UTC, the convention of every datetime column here."""
    if value in (None, "", 0):
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None


def parse_invoice(data: dict[str, Any]) -> InvoiceSnapshot:
    prompts = []
    for pm in data.get("paymentMethods") or []:
        prompts.append(
            PaymentPrompt(
                method_id=str(pm.get("paymentMethodId") or ""),
                activated=bool(pm.get("activated")),
                destination=str(pm.get("destination") or ""),
                payment_link=str(pm.get("paymentLink") or ""),
                amount=_dec(pm.get("amount")),
                due=_dec(pm.get("due")),
                payments=tuple(
                    PromptPayment(
                        status=str(p.get("status") or ""),
                        value=_dec(p.get("value")),
                        id=str(p.get("id") or ""),
                    )
                    for p in (pm.get("payments") or [])
                ),
            )
        )
    metadata = data.get("metadata") or {}
    return InvoiceSnapshot(
        id=str(data["id"]),
        status=str(data.get("status") or ""),
        additional_status=str(data.get("additionalStatus") or "None"),
        amount=_dec(data.get("amount")),
        currency=str(data.get("currency") or ""),
        expires_at=_ts(data.get("expirationTime")),
        monitoring_expires_at=_ts(data.get("monitoringExpiration")),
        order_id=metadata.get("orderId") if isinstance(metadata, dict) else None,
        prompts=tuple(prompts),
    )


def _store_path(suffix: str = "") -> str:
    return f"/api/v1/stores/{connection_settings.btcpay().store_id}{suffix}"


# ── The calls ────────────────────────────────────────────────────────────────

async def get_invoice(invoice_id: str) -> InvoiceSnapshot:
    data = await _request(
        "GET", _store_path(f"/invoices/{invoice_id}"), params={"includePaymentMethods": "true"}
    )
    return parse_invoice(data)


async def create_invoice(
    *,
    amount: Decimal,
    currency: str,
    order_id: str,
    metadata: dict[str, Any],
    payment_methods: tuple[str, ...] = PAYMENT_METHODS,
) -> InvoiceSnapshot:
    """Create the invoice and return it WITH its payment prompts.

    Two or three calls, not one: the create response carries no payment
    methods, and a store with "lazy payment methods" switched on only derives
    the Lightning invoice and the address once somebody asks. Activating is a
    read-permission call in v2.4.4, so the ERP can do it without holding more.
    """
    body = {
        "amount": str(amount),
        "currency": currency,
        "metadata": {"orderId": order_id, **metadata},
        "checkout": {
            # BTC-GAP: exactly one method per amount, chosen by
            # `bitcoin_pricing.methods_for`. Naming it here is what keeps
            # BTCPay from deriving the OTHER method's on-chain address, which
            # it does for everything an invoice offers, paid or not.
            "paymentMethods": list(payment_methods),
            "expirationMinutes": settings.btcpay_invoice_expiry_minutes,
        },
    }
    created = await _request("POST", _store_path("/invoices"), json=body)
    invoice_id = str(created["id"])
    invoice = await get_invoice(invoice_id)

    pending = [p.method_id for p in invoice.prompts if not p.activated and p.method_id in payment_methods]
    if pending:
        for method_id in pending:
            await _request("POST", _store_path(f"/invoices/{invoice_id}/payment-methods/{method_id}/activate"))
        invoice = await get_invoice(invoice_id)
    if invoice.payment_uri is None:
        raise BTCPayRejected(
            "BTCPay created the invoice but offered neither Lightning nor on-chain. "
            "Check the store's payment methods."
        )
    return invoice


@dataclass(frozen=True)
class KeyCheck:
    permissions: tuple[str, ...]
    missing: tuple[str, ...]
    excess: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.missing and not self.excess


def _permission_scope(permission: str) -> tuple[str, Optional[str]]:
    name, _, scope = permission.partition(":")
    return name, scope or None


def evaluate_permissions(permissions: list[str], store_id: str) -> KeyCheck:
    """Exactly the two rights, and scoped to this store or to nothing wider.

    An UNSCOPED `canviewinvoices` would read every store's invoices on the box;
    that counts as excess, not as satisfying the requirement. Every other right
    is excess by definition — the ERP holds no key that can change settings,
    create payouts or refund.
    """
    have: set[str] = set()
    excess: list[str] = []
    for perm in permissions:
        name, scope = _permission_scope(perm)
        if name in REQUIRED_PERMISSIONS and scope == store_id:
            have.add(name)
        else:
            excess.append(perm)
    missing = tuple(p for p in REQUIRED_PERMISSIONS if p not in have)
    return KeyCheck(tuple(permissions), missing, tuple(excess))


async def check_key() -> KeyCheck:
    """The health check: reachable, key valid, and its rights are exactly ours.

    Then one read of the store's invoices, which proves the store id and the
    view right against the real server rather than against the key's own
    description of itself.
    """
    data = await _request("GET", "/api/v1/api-keys/current")
    result = evaluate_permissions([str(p) for p in (data.get("permissions") or [])], connection_settings.btcpay().store_id)
    if result.ok:
        await _request("GET", _store_path("/invoices"), params={"take": 1})
    return result
