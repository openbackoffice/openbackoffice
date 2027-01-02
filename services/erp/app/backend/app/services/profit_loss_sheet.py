"""`Profit_and_Loss_<yyyy>.xlsx`: the year as a file, and its way into the folder.

Built from `profit_loss.build()` and nothing else, so the file and the screen
cannot show two different results. Like the expense sheet it is derived: it is
rewritten in full, and whatever somebody types into it is gone.

WHEN IT IS FILED. An expense has one door, so the expense sheet is rebuilt
there. Money for THIS sheet moves through a dozen: a payment, its copy at our
other company, a payout read from a mail, a Bitcoin invoice settled by a job, a
sale, a new contract. A hook in each is a hook somebody forgets, so a job looks
every half hour and files a year only when its content changed (`digest`).

NO NAMES OF EMPLOYEES. The wage is one sum per month. The folder is read by
people who hold no staff right in the ERP.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime
from decimal import Decimal
from typing import Optional

import xlsxwriter
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import database
from app.core.timezone import business_now, business_today
from app.models.accounting_filing import AccountingFiling
from app.models.tenant import Tenant
from app.services import accounting_filing, profit_loss, rental_payments_sheet
from app.services.expenses import MONTHS_SHORT, WRITTEN_BY
from app.services.profit_loss import EXCLUDED, EXPENSE, INCOME, ProfitLoss

logger = logging.getLogger(__name__)

TICK_MINUTES = 30

#: Said on the screen too. The file travels without the screen.
MEANING = (
    "An overview to steer by, not bookkeeping and not a tax return. Money counts on the day it "
    "moved. Amounts include VAT."
)
SECTION_LABELS = {INCOME: "Income", EXPENSE: "Expense", EXCLUDED: "Not counted"}


def title(pl: ProfitLoss) -> str:
    return f"{pl.company} profit and loss {pl.year}"


def build_workbook(pl: ProfitLoss, *, generated_at: Optional[datetime] = None) -> bytes:
    """One month grid per currency, then every line behind it.

    Values rather than formulas, as in the expense sheet: the file is read in a
    web viewer and on a phone, and its numbers exist to be compared with the
    screen. The total of the line list is the exception, so it follows a filter.
    """
    when = generated_at or business_now()
    stamp = (
        f"Last updated by {WRITTEN_BY}, {when.day} {MONTHS_SHORT[when.month - 1]} {when.year}, {when:%H:%M}. "
        "Do not edit by hand: this file is rebuilt and overwritten when something changes in the ERP."
    )
    buf = io.BytesIO()
    book = xlsxwriter.Workbook(buf, {"in_memory": True})
    heading = book.add_format({"bold": True, "font_size": 13})
    quiet = book.add_format({"font_color": "#808080"})
    head = book.add_format({"bold": True, "bg_color": "#E7E6E6", "bottom": 1})
    head_right = book.add_format({"bold": True, "bg_color": "#E7E6E6", "bottom": 1, "align": "right"})
    block = book.add_format({"bold": True, "font_color": "#595959"})
    plain = book.add_format({"indent": 1})
    money = book.add_format({"num_format": "#,##0.00"})
    total_label = book.add_format({"bold": True, "top": 1})
    total_money = book.add_format({"num_format": "#,##0.00", "bold": True, "top": 1})
    result_label = book.add_format({"bold": True, "top": 1, "bottom": 6})
    result_money = book.add_format({"num_format": "#,##0.00", "bold": True, "top": 1, "bottom": 6})
    day = book.add_format({"num_format": "dd.mm.yyyy", "align": "left"})
    cell = book.add_format({})

    # A currency that only has something OPEN in it is on the screen, not here:
    # this file is about what moved.
    moved = [c for i, c in enumerate(pl.currencies) if i == 0 or c.income or c.expenses or c.excluded]
    for cur in moved:
        s = book.add_worksheet("By month" if len(moved) == 1 else f"By month {cur.currency}")
        s.write_string(0, 0, title(pl), heading)
        s.write_string(1, 0, stamp, quiet)
        s.write_string(2, 0, MEANING, quiet)
        s.write_string(4, 0, f"Amounts in {cur.currency}", head)
        for m, name in enumerate(MONTHS_SHORT):
            s.write_string(4, 1 + m, name, head_right)
        s.write_string(4, 13, "Total", head_right)
        s.set_column(0, 0, 40)
        s.set_column(1, 13, 12)

        at = 5

        def put(label: str, months: list[Decimal], label_format, money_format) -> None:
            nonlocal at
            s.write_string(at, 0, label, label_format)
            for m, value in enumerate(months):
                s.write_number(at, 1 + m, float(value), money_format)
            s.write_number(at, 13, float(sum(months, Decimal("0"))), money_format)
            at += 1

        for name, rows, months in (
            ("Income", cur.income, cur.income_months),
            ("Expenses", cur.expenses, cur.expense_months),
        ):
            s.write_string(at, 0, name, block)
            at += 1
            for row in rows:
                put(row.label, row.months, plain, money)
            put(f"Total {name.lower()}", months, total_label, total_money)
            at += 1
        put(result_name(pl), cur.result_months, result_label, result_money)
        at += 1
        if cur.vat_in_income:
            s.write_string(at, 0, "VAT inside the income above", plain)
            s.write_number(at, 13, float(cur.vat_in_income), money)
            at += 2
        if cur.excluded:
            s.write_string(at, 0, "Not part of profit and loss", block)
            at += 1
            for row in cur.excluded:
                put(row.label, row.months, plain, money)
            at += 1
        if pl.notes:
            s.write_string(at, 0, "Good to know", block)
            for note in pl.notes:
                at += 1
                s.write_string(at, 0, note.text, quiet)
                for item in note.items:
                    if item.choices:
                        continue  # a question with buttons, for the screen
                    at += 1
                    s.write_string(at, 0, f"   {item.text}", quiet)
        s.freeze_panes(5, 1)
        s.set_landscape()
        s.fit_to_pages(1, 0)

    d = book.add_worksheet("Entries")
    d.write_string(0, 0, title(pl), heading)
    d.write_string(1, 0, stamp, quiet)
    top = 2
    columns = (("Date", 12), ("Month", 8), ("Type", 12), ("Category", 34), ("Who", 34),
               ("Reference", 26), ("Amount", 14), ("Currency", 9), ("VAT inside", 12))
    for c, (name, width) in enumerate(columns):
        d.write_string(top, c, name, head)
        d.set_column(c, c, width)
    lines = profit_loss.without_names(pl.lines)
    for r, line in enumerate(lines, start=top + 1):
        d.write_datetime(r, 0, datetime.combine(line.day, datetime.min.time()), day)
        d.write_string(r, 1, MONTHS_SHORT[line.day.month - 1], cell)
        d.write_string(r, 2, SECTION_LABELS[line.section], cell)
        d.write_string(r, 3, line.label, cell)
        d.write_string(r, 4, line.party, cell)
        d.write_string(r, 5, line.reference, cell)
        d.write_number(r, 6, float(line.amount), money)
        d.write_string(r, 7, line.currency, cell)
        if line.vat:
            d.write_number(r, 8, float(line.vat), money)
    if lines:
        d.autofilter(top, 0, top + len(lines), len(columns) - 1)
    else:
        d.write_string(top + 1, 0, "Nothing moved in this year.", cell)
    d.freeze_panes(top + 1, 0)
    d.set_landscape()
    d.fit_to_pages(1, 0)
    d.repeat_rows(top)
    book.close()
    return buf.getvalue()


def result_name(pl: ProfitLoss) -> str:
    """"Result before wages": a partial number never carries the plain name."""
    if not pl.missing:
        return "Result"
    if pl.missing == ["wages"]:
        return "Result before wages"
    *rest, last = pl.missing
    return f"Result without {', '.join(rest) + ' and ' if rest else ''}{last}"


async def rebuild(
    session: AsyncSession, *, tenant: Tenant, year: int, user_id: Optional[int] = None,
    only_if_changed: bool = False,
) -> Optional[AccountingFiling]:
    """Queue the year's sheet for the company's folder. Does not commit.

    None when filing is off for this company, when nothing ever moved in that
    year, or (`only_if_changed`) when the filed sheet says the same already.
    """
    root = accounting_filing.accounting_root(tenant)
    if accounting_filing.outbox_root() is None or root is None:
        return None
    filed = await accounting_filing.profit_loss_filing(session, tenant.id, year)
    pl = await profit_loss.build(session, tenant, year, profit_loss.full_access())
    if not pl.lines and filed is None:
        return None
    digest = profit_loss.digest(pl, root)
    # A failed upload is left alone as well: the host tried for two hours, the
    # Finance header names it, and "Try again" there rebuilds it.
    if only_if_changed and filed is not None and filed.content_digest == digest:
        return None
    return await accounting_filing.file_profit_loss_sheet(
        session, tenant=tenant, year=year, data=build_workbook(pl), digest=digest, user_id=user_id,
    )


async def run_tick() -> dict:
    """File this year's and last year's sheets wherever they changed: the profit
    and loss, and the rental payments beside it (RENT-FIN-5b), which are kept
    current the same way and for the same reason.

    Last year stays in because December's bills are paid in January and
    corrected in February. Anything older changes by hand at most, and the
    screen's download is always current.
    """
    if accounting_filing.outbox_root() is None:
        return {"skipped": "filing is off"}
    queued = 0
    year = business_today().year
    async with database.AsyncSessionLocal() as session:
        tenant_ids = (await session.exec(select(Tenant.id).order_by(Tenant.id))).all()
    for tenant_id in tenant_ids:
        for build, y in ((b, y) for b in (rebuild, rental_payments_sheet.rebuild) for y in (year, year - 1)):
            # A session of its own per sheet: one company's failure must not
            # roll back or hide the next one's.
            async with database.AsyncSessionLocal() as session:
                try:
                    tenant = await session.get(Tenant, tenant_id)
                    filing = await build(session, tenant=tenant, year=y, only_if_changed=True)
                    if filing is not None:
                        await session.commit()
                        accounting_filing.publish([filing])
                        queued += 1
                except Exception:
                    logger.exception("The %s sheet of %s for tenant %s failed", y, build.__module__, tenant_id)
    if queued:
        logger.info("Year sheets: %d queued for filing", queued)
    return {"queued": queued}

