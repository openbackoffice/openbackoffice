"""Receipt numbers for the POS.

Format: RCP_{tenant_prefix}{YYYYMMDD}-{NNN}, e.g. RCP_F20260728-001.

Sequential per company per day. When this was written, invoice numbers drew two
RANDOM digits, which gave 100 per company per day and a create that failed
outright with P = (N/100)^5 once N of them were taken (measured: at 68 issued,
creation reliably 500'd). A handful of invoices a day never gets near that. A
bar on a busy Saturday does, and the failure would land on a seller standing in
front of a guest with a drink in their hand. Invoices took over this counting
scheme on 2026-11-25 (services/invoice_numbering.py).

Counting instead of guessing also gives day-end something it needs anyway: the
last number of the day IS the number of sales, so a gap is visible without
consulting the database. That is why a mis-punch is voided rather than deleted
(see Sale.voided_at) — a deleted row would leave a hole nobody can explain.

Concurrency: two tills computing the same next number is possible and handled
the way invoices handle a collision — the unique index rejects the second one
and the caller retries, which then reads the now-committed row and takes the
next value. There is no lock, because the alternative (SELECT ... FOR UPDATE on
a counter row) serialises every sale to protect against a case that resolves
itself in one retry.
"""
import re
from datetime import date

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.timezone import business_today
from app.models.sale import Sale

#: Three digits covers 999 sales per company per day. Beyond that the number
#: simply grows a digit — the parse below reads any width, so nothing breaks;
#: only the zero-padded sort order does, which is why the maximum is computed
#: numerically rather than by taking the lexicographically largest string.
_PAD = 3
_SUFFIX = re.compile(r"-(\d+)$")


def day_prefix(tenant_prefix: str, on_date: date) -> str:
    return f"RCP_{tenant_prefix}{on_date.strftime('%Y%m%d')}-"


async def next_receipt_number(
    session: AsyncSession, tenant_prefix: str, on_date: date | None = None
) -> str:
    """The next free receipt number for this company on this business day.

    Business day, not UTC day (extra round, 2026-07-29): between midnight and
    02:00 in the town the container's `date.today()` is still yesterday, so a
    receipt handed over at 00:30 would continue yesterday's series while the
    date printed on it said today.
    """
    on_date = on_date or business_today()
    prefix = day_prefix(tenant_prefix, on_date)

    result = await session.exec(
        select(Sale.receipt_number).where(Sale.receipt_number.like(f"{prefix}%"))
    )
    highest = 0
    for number in result.all():
        match = _SUFFIX.search(number)
        if match:
            highest = max(highest, int(match.group(1)))

    return f"{prefix}{highest + 1:0{_PAD}d}"
