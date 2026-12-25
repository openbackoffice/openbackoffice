"""The Bitcoin price of an amount: the rule, in one place (GS-BTC).

the operator, 2026-10-07: "Eine Zahlung mit Bitcoin ist immer 2 % günstiger als
Banküberweisung oder Kartenzahlung" — told to the guest as a DISCOUNT, never as
a surcharge on the other methods. 2026-10-08: rounded to whole rand in the
guest's favour, and Lightning only up to R1000 ("darüber on-chain").

Both numbers are instance values (services/instance_values.py), changed in
Settings → Instance without a deploy. Nothing anywhere writes `0.98`: the till,
the pay page, the booking card and the guest mail all call `price()` with the
percentage read here, so a change reaches every one of them at once.

Rounding: the Bitcoin price is FLOORED to whole units, so the guest never pays
a cent more than the exact percentage would give; the discount is whatever is
left (R 11 092.50 at 2 % → R 10 870, discount R 222.50). On a small till sale
that makes the discount look larger than 2 % (R 35 → R 34), which is the
direction the rule allows.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal, InvalidOperation
from typing import Optional

from sqlmodel.ext.asyncio.session import AsyncSession

from app.services import btcpay, instance_values

CENT = Decimal("0.01")
#: A discount above this is a typo ("20" for "2"), not a policy.
MAX_PERCENT = Decimal("50")


@dataclass(frozen=True)
class BitcoinPrice:
    list_amount: Decimal       # card / EFT price
    percent: Decimal           # 0 = no discount configured
    discount: Decimal
    amount: Decimal            # what Bitcoin costs: list_amount − discount

    @property
    def has_discount(self) -> bool:
        return self.discount > 0


def _decimal(raw: str) -> Optional[Decimal]:
    try:
        value = Decimal(raw.replace(",", ".").strip())
    except (InvalidOperation, AttributeError):
        return None
    return value if value.is_finite() else None


def parse_percent(raw: str) -> Decimal:
    """The stored text as a percentage; anything unreadable or out of range is
    0 — no discount is the safe reading of a broken value, a wrong one is not."""
    value = _decimal(raw or "")
    if value is None or value <= 0 or value > MAX_PERCENT:
        return Decimal("0")
    return value


def parse_limit(raw: str) -> Optional[Decimal]:
    """The Lightning limit; None = no limit (empty, unreadable or <= 0)."""
    value = _decimal(raw or "")
    if value is None or value <= 0:
        return None
    return value


def price(amount: Decimal, percent: Decimal) -> BitcoinPrice:
    """Card/EFT amount in, Bitcoin price out. Pure — the tests pin the rule here."""
    amount = Decimal(amount).quantize(CENT)
    if percent <= 0 or amount <= 0:
        return BitcoinPrice(amount, Decimal("0"), Decimal("0.00"), amount)
    exact = amount * (Decimal("100") - percent) / Decimal("100")
    btc = exact.quantize(Decimal("1"), rounding=ROUND_FLOOR).quantize(CENT)
    return BitcoinPrice(amount, percent, amount - btc, btc)


def methods_for(amount: Decimal, lightning_max: Optional[Decimal]) -> tuple[str, ...]:
    """Exactly ONE method per amount: Lightning up to the limit, on-chain above.

    Never both, and that is the whole point (BTC-GAP, 2026-11-02). BTCPay
    derives the on-chain address of every method an invoice OFFERS, not of the
    one that gets paid, so while this returned both below the limit, every
    Lightning sale still took a fresh address out of the xpub and left it
    unused. The gaps are not cosmetic: BIP-44 wallets stop looking after about
    twenty unused addresses in a row, and Trezor Suite's gap limit cannot be
    raised, so the account's own client eventually stops finding its coins.

    No limit set = on-chain only, deliberately the conservative side. An
    installation that has not said how much its Lightning channel can receive
    must not have the till offer Lightning for an amount that cannot arrive;
    on-chain always can. Setting `bitcoin_lightning_max_amount` (Settings ->
    Instance) is therefore what turns Lightning on, and NI-1 is why that value
    cannot come from the repo: it is one installation's channel, not a default.
    """
    if lightning_max is None or amount > lightning_max:
        return (btcpay.ONCHAIN,)
    return (btcpay.LIGHTNING,)


async def discount_percent(session: AsyncSession) -> Decimal:
    return parse_percent(await instance_values.get(session, instance_values.BITCOIN_DISCOUNT_PERCENT))


async def lightning_max(session: AsyncSession) -> Optional[Decimal]:
    return parse_limit(await instance_values.get(session, instance_values.BITCOIN_LIGHTNING_MAX_AMOUNT))


async def price_for(session: AsyncSession, amount: Decimal) -> BitcoinPrice:
    return price(amount, await discount_percent(session))


def label(percent: Decimal) -> str:
    """'2 %' / '2.5 %' — the receipt line and the pay page say it the same way."""
    text = format(percent.normalize(), "f")
    return f"{text} %"
