"""
Invoice number generation.

Format: INV{tenant_prefix}{YYYYMMDD}{NN}, NN counting up per company per issue
date from 01. Example: INVU2026112501, INVF2026112502.

LETTERS AND DIGITS ONLY (the operator, 2026-11-25). The number is what a customer
pastes into the reference field of their banking app, and the previous format
INV_U2026070187 did not survive that: customers reported eBanking refusing the
underscore. South African banks do not publish one rule, and the rules found
disagree on almost everything except this. Capitec's business validator is
reported to refuse dashes, dots and slashes, FNB's bulk template caps the
reference at 20 characters, and payment providers recommend 18 and no special
characters at all. Fourteen characters of A-Z and 0-9 sits inside every limit
found. Do not add a separator back, not even a dash, which is the one that
looks harmless.

Invoices issued before 2026-11-25 keep their INV_U... numbers: they are printed
on PDFs customers hold and may still be paying. Only drafts were renumbered
(migration c7e2a9d41f58), so the database holds both spellings and anything
that searches for a number has to accept either (see api/v1/search.py).

THE DATE IN THE NUMBER IS THE ISSUE DATE, not the day the row was inserted
(the operator’s extra round, 2026-07-29). It used to be `date.today()`, and that is
how a recurring run for July, August and September produced three invoices all
called INV_F20260729xx, indistinguishable in a list, in a mail subject, and in
the folder they get filed into. the operator sent the August one believing it was the
current month, which is exactly the failure the number is supposed to prevent.
So every caller passes the invoice's own issue date and none of them may fall
back to today; the argument is required for that reason. A DRAFT whose issue
date moves takes a new number for the same reason (invoices.update_invoice);
an invoice that has gone out keeps its number whatever happens to its date.

COUNTED, NOT DRAWN (2026-11-25). The suffix used to be two random digits with
a five-attempt retry, which gave 100 numbers per company per date and a create
that failed outright with P = (N/100)^5 once N were taken; measured at 68 it
500'd reliably, and the test suite tripped over it every few runs (ROADMAP,
"Die Suite flakt am Rechnungsnummern-Raum"). Counting is the scheme the POS
receipts have used since Session 16 (services/receipt_numbering.py): read the
highest suffix of the day, add one. Two writers computing the same next number
is still possible; the unique index rejects the second and the caller retries,
which then reads the committed row and takes the next value. Past 99 the
number grows a digit rather than failing, which is why the maximum is parsed
numerically instead of taken as the largest string.
"""
import re
from datetime import date

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.invoice import Invoice

_PAD = 2
_DIGITS_ONLY = re.compile(r"^\d+$")


def number_prefix(tenant_prefix: str, issue_date: date) -> str:
    """Everything of the number that is knowable without the database.

    The recurring preview shows this and not a full number: which suffix a row
    gets depends on what else is issued on that date by the time it is inserted.
    """
    return f"INV{tenant_prefix}{issue_date.strftime('%Y%m%d')}"


async def next_invoice_number(session: AsyncSession, tenant_prefix: str, issue_date: date) -> str:
    """The next free number for this company on this issue date.

    The LIKE needs no escaping: `tenant_admin.validate_prefix` admits letters and
    digits only, and the date is digits, so the pattern holds no wildcard but
    the trailing one. The suffix is checked to be digits before it counts, so a
    row whose number merely starts the same way can never inflate the series.
    """
    prefix = number_prefix(tenant_prefix, issue_date)
    rows = await session.exec(
        select(Invoice.invoice_number).where(Invoice.invoice_number.like(f"{prefix}%"))  # type: ignore[attr-defined]
    )
    highest = 0
    for number in rows.all():
        suffix = number[len(prefix):]
        if _DIGITS_ONLY.match(suffix):
            highest = max(highest, int(suffix))
    return f"{prefix}{highest + 1:0{_PAD}d}"
