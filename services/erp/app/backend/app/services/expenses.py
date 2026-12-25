"""Expense tracking: the category list, the sheet, and what counts as an expense (EXP-1).

An expense is an `IncomingInvoice` with `document_kind = "payment_slip"` — see
models/expense.py for why. This module is everything that is only true of those
rows: which categories may be chosen, which rows belong in a year's sheet, and
what the sheet looks like.

THE SHEET IS DERIVED, ALWAYS. `Expenses_<yyyy>.xlsx` in the company's
accounting folder is rebuilt from the database and overwritten whenever an
expense is recorded, changed or deleted. Nothing is appended to it, nothing is
read back out of it, and a number typed into it by hand is gone at the next
expense. That is the point: a file that is appended to can disagree with the
ERP, and then nobody knows which of the two to believe.
"""
from __future__ import annotations

import io
import logging
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

import xlsxwriter
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.accounting_filing import AccountingFiling
from app.models.expense import (
    DEFAULT_EXPENSE_CATEGORIES,
    PAID_WITH,
    UNCATEGORISED_LABEL,
    ExpenseCategory,
)
from app.models.incoming_invoice import IncomingInvoice
from app.models.tenant import Tenant
from app.core.timezone import business_now
from app.services import accounting_filing

logger = logging.getLogger(__name__)

#: The document kind that makes a row an expense.
EXPENSE_KIND = "payment_slip"

MONTHS_SHORT = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)
#: Spelled out for the summary beside the rows, where there is room for it.
MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)

ZERO = Decimal("0")


class ExpenseRefused(Exception):
    """Something a person should read, not a 500."""


# ── Categories ───────────────────────────────────────────────────────────────

def slugify_category(label: str) -> str:
    """The stored key for a category somebody adds. Generated once and frozen.

    Only lowercase letters, digits and underscores, because the key ends up in
    a URL query (`?category=`), in the sheet's row order and in every expense
    row from then on.
    """
    out = []
    for ch in (label or "").strip().lower():
        if ch.isalnum() and ch.isascii():
            out.append(ch)
        elif out and out[-1] != "_":
            out.append("_")
    key = "".join(out).strip("_")[:40]
    if not key:
        raise ExpenseRefused("Give the category a name.")
    return key


async def categories(session: AsyncSession) -> list[tuple[str, str, bool]]:
    """(key, label, is_custom), the fixed list first, then what was added."""
    rows = (await session.exec(select(ExpenseCategory).order_by(ExpenseCategory.label))).all()
    fixed = {key for key, _ in DEFAULT_EXPENSE_CATEGORIES}
    return [
        *((key, label, False) for key, label in DEFAULT_EXPENSE_CATEGORIES),
        *((r.key, r.label, True) for r in rows if r.key not in fixed),
    ]


async def category_labels(session: AsyncSession) -> dict[str, str]:
    return {key: label for key, label, _ in await categories(session)}


async def assert_known_category(session: AsyncSession, key: Optional[str]) -> None:
    """A category the ERP cannot name must not reach a row.

    Not a cosmetic check: the sheet groups by key, so an unknown one would open
    a column nobody chose, under a label the file cannot print.
    """
    if key is None:
        return
    if key not in await category_labels(session):
        raise ExpenseRefused(
            f"'{key}' is not an expense category. Pick one from the list, or add it first."
        )


async def add_category(session: AsyncSession, label: str, user_id: Optional[int]) -> ExpenseCategory:
    """Add the category the fixed list is missing. Selectable for everyone after.

    Does not commit.
    """
    label = (label or "").strip()
    if len(label) < 2:
        raise ExpenseRefused("Give the category a name.")
    if len(label) > 60:
        raise ExpenseRefused("That name is too long for a column heading.")
    key = slugify_category(label)
    known = await category_labels(session)
    if key in known:
        raise ExpenseRefused(f"'{known[key]}' is already on the list.")
    row = ExpenseCategory(key=key, label=label, created_by_user_id=user_id)
    session.add(row)
    await session.flush()
    return row


# ── The rows of a year ───────────────────────────────────────────────────────

async def expenses_of_year(
    session: AsyncSession, tenant_id: int, year: int
) -> list[IncomingInvoice]:
    """Every recorded expense of one company and one year, oldest first.

    The YEAR is the date on the slip (`issue_date`), the same date the filing
    uses to pick a month folder. An expense cannot sit in a different year in
    the sheet than in the folder structure beside it.
    """
    result = await session.exec(
        select(IncomingInvoice)
        .where(IncomingInvoice.tenant_id == tenant_id)
        .where(IncomingInvoice.document_kind == EXPENSE_KIND)
        .where(IncomingInvoice.issue_date >= date(year, 1, 1))
        .where(IncomingInvoice.issue_date <= date(year, 12, 31))
        .order_by(IncomingInvoice.issue_date, IncomingInvoice.id)
    )
    return list(result.all())


# ── The sheet ────────────────────────────────────────────────────────────────

def sheet_title(company: str, year: int) -> str:
    """The heading both sheets carry.

    No dash between the company and the word: this is a line a person reads,
    and the project's rule for those is commas and full stops rather than
    dashes. It read "tenant A (Pty) Ltd — expenses 2026" until 2026-12-11,
    which was the rule broken in the one place where it is printed and handed
    to somebody else.
    """
    return f"{company} expenses {year}"


#: Who writes this file. Named in the sheet, because the sentence below has to
#: say who will overwrite a hand-typed number, not merely that somebody will.
WRITTEN_BY = "OpenBackoffice"


def last_updated_line(when: datetime) -> str:
    """The line under the title: who last wrote this file, when, and hands off.

    IT GOES IN THE FILE, NOT IN THE NAME. the operator’s first idea was
    `Expenses_2026_last-updated-….xlsx`, so that the name alone says whether
    you are holding the current sheet. It cannot be the name: the host script
    overwrites exactly `^Expenses_[0-9]{4}\\.xlsx$` and nothing else, and that
    pattern is the only thing standing between the ERP and every other file in
    the accountant's folder. Loosening it to let a timestamp in would remove
    the guard to gain a label.

    Inside the file it is in fact better: it travels with the sheet when
    somebody mails it on, where a name does not survive a "save as".

    THE SECOND HALF IS THE IMPORTANT HALF (the operator, 2026-12-11: "sonst
    kollidieren automatische und manuelle Änderungen"). The sheet is derived
    and rewritten in full every time an expense is recorded, changed or
    recategorised — the module docstring says so, but the module docstring is
    not in the accountant's OneDrive folder. Whoever opens the file is exactly
    the person who cannot know it, and a correction typed into it is gone at
    the next till slip without a word. So the file says it itself.

    Both sentences in one cell on purpose: the row below the title is the only
    free row, and a second line would push the table down in two sheets whose
    header row, autofilter, frozen pane and print-repeat all count from it.

    Business time, not UTC — the question it answers is "did this run after I
    recorded that slip", and the person asking is at the till in the town.
    """
    stamp = f"{when.day} {MONTHS[when.month - 1]} {when.year}, {when:%H:%M}"
    return (
        f"Last updated by {WRITTEN_BY}, {stamp}. "
        "Do not edit by hand: this file is rebuilt and overwritten every time "
        "an expense is recorded or changed, so anything typed in here is lost. "
        "Correct the expense in the ERP instead."
    )


def build_workbook(
    *,
    company: str,
    year: int,
    rows: list[IncomingInvoice],
    labels: dict[str, str],
    generated_at: Optional[datetime] = None,
) -> bytes:
    """Two sheets: every expense, and the month-by-category grid.

    The grid is what the operator asked the black hole to answer, so it is the first
    sheet somebody opens. It is written as VALUES, not formulas over the detail
    sheet: the file is read in OneDrive's web viewer and on a phone, where a
    cross-sheet formula shows up as a number nobody can check anyway.
    """
    stamp = last_updated_line(generated_at or business_now())
    buf = io.BytesIO()
    book = xlsxwriter.Workbook(buf, {"in_memory": True})
    head = book.add_format({"bold": True, "bg_color": "#E7E6E6", "bottom": 1, "valign": "top"})
    head_right = book.add_format({"bold": True, "bg_color": "#E7E6E6", "bottom": 1,
                                  "align": "right", "valign": "top"})
    plain = book.add_format({"valign": "top"})
    money = book.add_format({"num_format": "#,##0.00", "valign": "top"})
    money_bold = book.add_format({"num_format": "#,##0.00", "bold": True, "top": 1})
    day = book.add_format({"num_format": "dd.mm.yyyy", "valign": "top"})
    title = book.add_format({"bold": True, "font_size": 13})
    quiet = book.add_format({"font_color": "#808080"})
    bold = book.add_format({"bold": True})
    bold_top = book.add_format({"bold": True, "top": 1})

    used_keys: list[str] = []
    for inv in rows:
        key = inv.expense_category or ""
        if key not in used_keys:
            used_keys.append(key)
    # The fixed order first (so two companies' sheets read the same), then
    # whatever else turned up, uncategorised last.
    order = [k for k, _ in DEFAULT_EXPENSE_CATEGORIES if k in used_keys]
    order += sorted(k for k in used_keys if k and k not in order)
    if "" in used_keys:
        order.append("")

    grid: dict[str, list[Decimal]] = {k: [ZERO] * 12 for k in order}
    for inv in rows:
        grid[inv.expense_category or ""][inv.issue_date.month - 1] += Decimal(inv.amount or 0)

    # ── Sheet 1: by month and category ───────────────────────────────────
    s = book.add_worksheet("By month")
    s.write(0, 0, sheet_title(company, year), title)
    s.write(1, 0, stamp, quiet)
    s.write(2, 0, "Category", head)
    for i, name in enumerate(MONTHS_SHORT):
        s.write(2, 1 + i, name, head_right)
    s.write(2, 13, "Total", head_right)
    s.set_column(0, 0, 32)
    s.set_column(1, 13, 11)
    row_no = 3
    for key in order:
        s.write_string(row_no, 0, labels.get(key) or UNCATEGORISED_LABEL, plain)
        for m in range(12):
            s.write_number(row_no, 1 + m, float(grid[key][m]), money)
        s.write_number(row_no, 13, float(sum(grid[key], ZERO)), money)
        row_no += 1
    s.write(row_no, 0, "Total", bold_top)
    for m in range(12):
        s.write_number(row_no, 1 + m, float(sum((grid[k][m] for k in order), ZERO)), money_bold)
    grand_total = sum((sum(grid[k], ZERO) for k in order), ZERO)
    s.write_number(row_no, 13, float(grand_total), money_bold)
    s.freeze_panes(3, 1)
    s.set_landscape()
    s.fit_to_pages(1, 0)

    # A pie of the whole year by category, under the grid (the operator, 2026-12-13:
    # "ein kuchendiagramm über das gesamte jahr welche posten/kategorien
    # wieviel ausmachen").
    #
    # A NATIVE Excel chart, not a drawn picture: it points at the cells above
    # it (A4:A<n> against N4:N<n>), so it is right whenever the grid is right
    # and there is no second copy of the numbers to drift. OneDrive's web
    # viewer and the Excel phone app both render it; a picture would need a
    # chart engine in the container to produce and could not be clicked.
    #
    # UNDER the grid, not beside it. The sheet prints landscape at
    # `fit_to_pages(1, 0)`, one page wide, and the grid already uses every
    # column to N — anything to the right of that is off the paper.
    #
    # The Total row is excluded BY RANGE (rows 3 .. row_no - 1): including it
    # would draw one half of the pie as the sum of the other half, which is a
    # 50 % slice labelled "Total" and a chart that is wrong in a way that
    # looks deliberate.
    #
    # Skipped when the year has no money in it. An empty pie is not an empty
    # statement, it is a grey box that reads like a broken file, and the first
    # person to open a fresh year's sheet would be the one to see it.
    if grand_total > ZERO:
        pie = book.add_chart({"type": "pie"})
        pie.add_series({
            "name": f"{year} by category",
            "categories": ["By month", 3, 0, row_no - 1, 0],
            "values": ["By month", 3, 13, row_no - 1, 13],
            # Percentages, not amounts: the amounts are in the column the
            # slices come from, two rows up, and the share is the thing the
            # grid cannot show.
            "data_labels": {"percentage": True},
        })
        pie.set_title({"name": f"What the money went on in {year}"})
        pie.set_style(10)
        # Two rows of air below the Total row, so the chart never sits on the
        # bold border, and sized to roughly half the printable width.
        s.insert_chart(row_no + 2, 0, pie, {"x_scale": 1.4, "y_scale": 1.4})

    # ── Sheet 2: every expense ───────────────────────────────────────────
    d = book.add_worksheet("Expenses")
    # The title and the stamp sit above the table, so the header row and every
    # row index below it are two lower than the sheet's own. Named rather than
    # written out, because the autofilter, the SUBTOTAL formula, the frozen
    # pane and the repeated print row all have to move together — four places
    # that would otherwise be four chances to shift one of them by hand and
    # not the others.
    TOP = 2
    headers = ("Date", "Month", "Category", "Paid to", "Amount", "Currency",
               "Paid with", "Paid by", "ERP id")
    widths = (12, 10, 28, 34, 13, 9, 16, 16, 8)
    d.write(0, 0, sheet_title(company, year), title)
    d.write(1, 0, stamp, quiet)
    for c, (name, width) in enumerate(zip(headers, widths)):
        d.write(TOP, c, name, head)
        d.set_column(c, c, width)
    for r, inv in enumerate(rows, start=TOP + 1):
        d.write_datetime(r, 0, inv.issue_date, day)
        d.write_string(r, 1, MONTHS_SHORT[inv.issue_date.month - 1], plain)
        d.write_string(r, 2, labels.get(inv.expense_category or "") or UNCATEGORISED_LABEL, plain)
        d.write_string(r, 3, inv.counterparty_name or "", plain)
        d.write_number(r, 4, float(inv.amount or 0), money)
        d.write_string(r, 5, inv.currency or "", plain)
        d.write_string(r, 6, PAID_WITH.get(inv.expense_paid_with or "", ""), plain)
        d.write_string(r, 7, inv.expense_paid_by_person or "", plain)
        d.write_number(r, 8, inv.id or 0, plain)
    if rows:
        d.autofilter(TOP, 0, TOP + len(rows), len(headers) - 1)
        last = TOP + len(rows)  # the sheet row the last expense is on
        d.write(last + 2, 3, "Total", bold_top)
        # SUBTOTAL, so the total follows the filter somebody set on a column.
        # The range is in Excel's own 1-based numbering: the first expense is
        # on sheet row TOP + 2.
        d.write_formula(last + 2, 4, f"=SUBTOTAL(9,E{TOP + 2}:E{last + 1})", money_bold,
                        float(sum((Decimal(i.amount or 0) for i in rows), ZERO)))
    else:
        d.write(TOP + 1, 0, "No expenses recorded for this year yet.", plain)

    # The same two questions as sheet 1, beside the rows rather than on their
    # own sheet (the operator, 2026-12-11: "kannst du mir auf dem zweiten
    # tabellenblatt auch eine kurze auswertung anzeigen?"). Two columns to the
    # right of the table, so the autofilter over A:I is untouched and a filter
    # on the rows never hides the summary.
    #
    # VALUES, not SUMIF over the rows: the file is read in OneDrive's web viewer
    # and on a phone. A formula that recalculates there is a formula whose
    # result nobody can check against the ERP, and these numbers exist to be
    # compared with the screen.
    gap = len(headers) + 1  # one empty column between the table and the summary
    d.set_column(gap, gap, 24)
    d.set_column(gap + 1, gap + 1, 14)
    d.write(TOP, gap, f"{year} by month", head)
    d.write(TOP, gap + 1, "Amount", head_right)
    at = TOP + 1
    for m in range(12):
        total = sum((grid[k][m] for k in order), ZERO)
        d.write_string(at, gap, MONTHS[m], plain)
        d.write_number(at, gap + 1, float(total), money)
        at += 1
    d.write(at, gap, "Total", bold_top)
    d.write_number(at, gap + 1, float(sum((sum(grid[k], ZERO) for k in order), ZERO)), money_bold)
    at += 3

    d.write(at, gap, f"{year} by category", head)
    d.write(at, gap + 1, "Amount", head_right)
    at += 1
    # Largest first — the question this answers is what the money goes on, and
    # that is the order the Expenses screen shows it in too.
    for key in sorted(order, key=lambda k: (-sum(grid[k], ZERO), labels.get(k) or "")):
        d.write_string(at, gap, labels.get(key) or UNCATEGORISED_LABEL, plain)
        d.write_number(at, gap + 1, float(sum(grid[key], ZERO)), money)
        at += 1

    d.freeze_panes(TOP + 1, 0)
    d.set_landscape()
    d.fit_to_pages(1, 0)
    d.repeat_rows(TOP)

    book.close()
    return buf.getvalue()


async def rebuild_sheet(
    session: AsyncSession, *, tenant_id: int, year: int, user_id: Optional[int]
) -> Optional[AccountingFiling]:
    """Rebuild the year's sheet and queue it for the company's folder.

    Never raises: an expense is recorded even when the sheet cannot be filed
    (no accounting folder configured, no outbox, a full disk). The filing row
    carries the failure and the Finance header counts it, which is the same
    treatment every other filing gets. An exception here would instead throw
    away a slip somebody just photographed.

    Does not commit; the caller commits and then publishes what comes back.

    ⚠️ **Call this only once the caller's own work is committed.** A failed
    flush in here rolls the whole transaction back and expunges everything it
    created, so an expense recorded in the same transaction would vanish while
    this function reports nothing worse than "the sheet could not be filed".
    """
    try:
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None or accounting_filing.outbox_root() is None:
            return None
        if accounting_filing.accounting_root(tenant) is None:
            return None
        rows = await expenses_of_year(session, tenant_id, year)
        data = build_workbook(
            company=tenant.display_name,
            year=year,
            rows=rows,
            labels=await category_labels(session),
        )
        return await accounting_filing.file_expense_sheet(
            session, tenant=tenant, year=year, data=data, user_id=user_id
        )
    except Exception:
        logger.exception("EXP-1: rebuilding the %s expense sheet for tenant %s failed",
                         year, tenant_id)
        # A database error has already left the transaction unusable (and a
        # failed flush has already rolled it back). Say so explicitly, so the
        # caller can go on reading and answer the request.
        await session.rollback()
        return None
