"""Which till sales belong in the books (FIN-PL-1, walk-through 2026-12-19).

the operator: the till had only seen tests and internal use, and every one of them
was income in profit and loss. So a sale does not count because it was rung up.
It counts once

  - its receipt was printed, opened by its link or QR code, or shared, or
  - somebody recorded it by hand, for the guest who wants no receipt.

`recorded_at` is the answer, `recorded_via` the reason. A person's word is
final: after "internal", a reprint does not bring the sale back. A sale nobody
has decided on yet (both NULL) is named on the day end and in profit and loss,
so a real one cannot fall out of sight.
"""
from datetime import datetime
from typing import Optional

from app.models.sale import PAYMENT_SETTLED, Sale

VIA_PRINTED = "receipt_printed"
VIA_OPENED = "receipt_opened"
VIA_SHARED = "receipt_shared"
VIA_MANUAL = "manual"
#: Not in the books, and why.
INTERNAL = "internal"
BEFORE_RULE = "before_rule"


def in_the_books() -> list:
    """The conditions of a sale that counts, for a query."""
    return [
        Sale.payment_status == PAYMENT_SETTLED,
        Sale.voided_at.is_(None),  # type: ignore[union-attr]
        Sale.recorded_at.is_not(None),  # type: ignore[union-attr]
    ]


def undecided() -> list:
    """Paid, not voided, and nobody has said whether it was real."""
    return [
        Sale.payment_status == PAYMENT_SETTLED,
        Sale.voided_at.is_(None),  # type: ignore[union-attr]
        Sale.recorded_at.is_(None),  # type: ignore[union-attr]
        Sale.recorded_via.is_(None),  # type: ignore[union-attr]
    ]


def is_paid(sale: Sale) -> bool:
    return sale.voided_at is None and sale.payment_status == PAYMENT_SETTLED


def counts(sale: Sale) -> bool:
    return is_paid(sale) and sale.recorded_at is not None


def receipt_reached_guest(sale: Sale, via: str) -> bool:
    """Record the sale because of its receipt. False when it was decided already."""
    if sale.recorded_at is not None or sale.recorded_via is not None:
        return False
    sale.recorded_at, sale.recorded_via = datetime.utcnow(), via
    return True


def decide(sale: Sale, real: bool) -> None:
    """A person's word, over everything the receipt said."""
    when: Optional[datetime] = (sale.recorded_at or datetime.utcnow()) if real else None
    sale.recorded_at, sale.recorded_via = when, VIA_MANUAL if real else INTERNAL
