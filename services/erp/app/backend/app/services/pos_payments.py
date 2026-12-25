"""How a sale gets paid — the seam a real payment device plugs into (D84).

the operator’s brief for Session 16 was "minimal, aber so vorbauen, dass echte
Zahlungsarten später ein reiner Adapter sind, kein Umbau". This module is that
promise made concrete, and the shape it takes is deliberate:

  * **The endpoint never decides whether money arrived.** It asks a method and
    stores what comes back. Cash answers "settled" inside the request.
  * **Unavailable methods are registered, not absent.** `GET /pos/payment-methods`
    lists all three, so the till can show Card and Bitcoin greyed out with a
    reason instead of pretending they were never planned. It also means the
    enum, the UI and this registry cannot drift apart.
    POS-BTC-2 added `shown`: the operator wanted two buttons at the till, cash and
    Bitcoin, so Card is still registered and listed but not offered there.
  * **An outcome carries a reference.** Cash has none; a card terminal returns
    its transaction id and BTCPay its invoice id (Sale.payment_reference).

POS-BTC-1 found the promise "one class plus a callback route, nothing in pos.py
changes" held for cash and not for Bitcoin, and extended the seam rather than
bending the sale flow around it. Three things did not fit, measured in the code:

  1. `charge()` runs BEFORE the sale exists, so it cannot name the receipt the
     other end files the payment under — and BTCPay's `orderId` is exactly that.
  2. `PaymentOutcome` has nowhere to put what the guest has to SEE: a Lightning
     invoice, an address, an expiry.
  3. There was no way from `pending` to `settled` or `failed`.

So a method now says whether it `settles_later`. For those, pos.py writes the
sale as `pending` first and then calls `open()`, which asks the other end to
collect and records the details in `sale_payments`; the move to `settled` or
`failed` happens in services/pos_bitcoin.py, polled by the till and by a job —
not by a callback, because this box is off nine hours a night and its
certificate is self-signed (no webhook in phase 1). Cash is untouched: it does
not settle later, so it takes the old path through `charge()` unchanged.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional, Protocol

from app.models.sale import PAYMENT_PENDING, PAYMENT_SETTLED

if TYPE_CHECKING:  # pragma: no cover
    from sqlmodel.ext.asyncio.session import AsyncSession

    from app.models.sale import Sale


class PaymentMethodUnavailable(Exception):
    """Raised when a registered but not-yet-wired method is asked to charge.

    Carries the message the seller sees, which is why it names the method rather
    than saying "not implemented" — the till is used by people who do not read
    tracebacks.
    """


class PaymentRequestFailed(Exception):
    """A settles-later method could not open the payment at the other end.

    Raised by `open()` AFTER it has recorded the failure on the sale (payment
    failed, sale voided with the reason), so the caller only has to report it.
    The receipt number is spent either way — see the void rule on `Sale`.
    """


@dataclass(frozen=True)
class PaymentOutcome:
    """What a method reports back. Stored verbatim on the Sale."""

    status: str  # PAYMENT_SETTLED | PAYMENT_PENDING
    reference: Optional[str] = None
    settled_at: Optional[datetime] = None


class PaymentMethod(Protocol):
    code: str
    label: str
    #: True = the sale is written as `pending` first and `open()` is called with
    #: it; the money arrives later. False = `charge()` inside the request.
    settles_later: bool

    #: False = not offered at the till at all (POS-BTC-2: the operator, "card können
    #: wir später wieder einblenden"). Still listed by the API, still in the enum.
    shown: bool

    #: False = greyed out at the till, refused when chosen. See the module docstring.
    @property
    def available(self) -> bool: ...

    #: Why it is unavailable, in the seller's words. None when it is available.
    @property
    def unavailable_reason(self) -> Optional[str]: ...

    def charge(self, *, amount: Decimal, currency: str) -> PaymentOutcome: ...

    async def open(self, session: "AsyncSession", sale: "Sale") -> PaymentOutcome: ...


class CashMethod:
    code = "cash"
    label = "Cash"
    settles_later = False
    shown = True
    available = True
    unavailable_reason = None

    def charge(self, *, amount: Decimal, currency: str) -> PaymentOutcome:
        # The money is already in the drawer by the time this runs — the seller
        # took it. Nothing to call, nothing to wait for, no reference to record.
        return PaymentOutcome(status=PAYMENT_SETTLED, settled_at=datetime.utcnow())

    async def open(self, session: "AsyncSession", sale: "Sale") -> PaymentOutcome:  # pragma: no cover
        raise TypeError("Cash settles inside the request; there is nothing to open.")


class _PlannedMethod:
    """A method that exists in the design but has no device behind it yet."""

    available = False
    settles_later = False

    def __init__(self, code: str, label: str, reason: str, *, shown: bool = True) -> None:
        self.code = code
        self.shown = shown
        self.label = label
        self.unavailable_reason = reason

    def charge(self, *, amount: Decimal, currency: str) -> PaymentOutcome:
        raise PaymentMethodUnavailable(
            f"{self.label} is not connected yet — take cash and record it here."
        )

    async def open(self, session: "AsyncSession", sale: "Sale") -> PaymentOutcome:
        raise PaymentMethodUnavailable(
            f"{self.label} is not connected yet — take cash and record it here."
        )


class BitcoinMethod:
    """Lightning and on-chain through BTCPay Server (POS-BTC-1).

    Availability is read at call time, never cached at import: the settings,
    the CA file and the instance's arming can all change while the process
    runs, and a till that needs a restart to notice is a till that says
    "not connected" to the first guest after the fix.

    Whether BTCPay is REACHABLE is not decided here — that is a network call,
    and this property is read on every sale. `GET /pos/payment-methods` asks
    `pos_bitcoin.reachability()` separately, with a short cache.
    """

    code = "bitcoin"
    label = "Bitcoin"
    settles_later = True
    shown = True

    @property
    def unavailable_reason(self) -> Optional[str]:
        from app.services import pos_bitcoin

        return pos_bitcoin.configuration_problem()

    @property
    def available(self) -> bool:
        return self.unavailable_reason is None

    def charge(self, *, amount: Decimal, currency: str) -> PaymentOutcome:  # pragma: no cover
        raise TypeError("Bitcoin settles later; pos.py calls open() after the sale exists.")

    async def open(self, session: "AsyncSession", sale: "Sale") -> PaymentOutcome:
        from app.services import pos_bitcoin

        return await pos_bitcoin.open_invoice(session, sale)


_REGISTRY: dict[str, PaymentMethod] = {
    m.code: m
    for m in (
        CashMethod(),
        # Hidden at the till since POS-BTC-2 (the operator, 2026-10-01): two buttons,
        # "Take cash" and "Take bitcoin". Show it again with `shown=True`.
        _PlannedMethod("card", "Card", "No card terminal connected yet.", shown=False),
        BitcoinMethod(),
    )
}


def all_methods() -> list[PaymentMethod]:
    """Every method, available or not — the till renders the lot."""
    return list(_REGISTRY.values())


def get(code: str) -> Optional[PaymentMethod]:
    return _REGISTRY.get(code)


def charge(code: str, *, amount: Decimal, currency: str) -> PaymentOutcome:
    """Run an immediate payment. Raises PaymentMethodUnavailable for a planned method."""
    method = _REGISTRY[code]
    return method.charge(amount=amount, currency=currency)


# `PAYMENT_PENDING` is what pos.py writes for a settles-later method before
# `open()` runs; re-exported so the two stay one constant.
__all__ = [
    "PAYMENT_PENDING",
    "PaymentMethod",
    "PaymentMethodUnavailable",
    "PaymentOutcome",
    "PaymentRequestFailed",
    "all_methods",
    "charge",
    "get",
]
