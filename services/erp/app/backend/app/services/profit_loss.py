"""Profit and loss of one company for one calendar year (FIN-PL-1, 2026-12-19).

the operator: everything is in the ERP already (staff per company, expenses, invoices
in and out), but nothing says whether a company made a profit. This module is
the ONE place that adds it up. The screen, its line lists and the Excel sheet
all read `build()`; a second sum anywhere else is a second answer.

It is an overview to steer by. It is not bookkeeping and not a tax return.

── The rules (scope sync with the operator, 2026-12-19) ──────────────────────────

  Day       the day money moved. An open invoice is not income yet; what is
            still open is shown beside the result, never inside it.
  Tax       amounts include VAT, as they moved. The ERP knows the VAT on our
            own invoices but not on suppliers' bills, so netting one side only
            would make every VAT-registered company look worse than it is.
  Currency  one result per currency. Two currencies are never added.
  Wages     the wage in the employment contract, per month. No payroll run is
            recorded anywhere, so this is an estimate and says so.
  Not P&L   investments, loans, owner's money, transfers, and a commission that
            a payout already had deducted. Shown in a block of their own.

── Where each line comes from, and what would count twice ──────────────────

  payments -> invoices            income. A Bitcoin payment on an invoice
                                  writes an ordinary payment row, so
                                  `invoice_bitcoin_payments` is NOT read.
  payments -> incoming_invoices   expense, till slips included: a recorded
                                  expense IS an incoming invoice with one
                                  payment (models/expense.py).
  rental_payments                 income at the gross amount, and the
                                  platform's fee as an expense. The channel
                                  manager's TRANSFER is not read: it pays out
                                  card payments that are counted already.
  booking_payments                income: the guest paid for the stay in
                                  Bitcoin. Never copied to rental_payments.
  sales                           income: settled and not voided, the set the
                                  day-end counts.
  employment_contracts            wages.

  A stay paid through one of our own invoices counts through that invoice. A
  movement recorded on such a stay as well is listed as not counted, which is
  how the rentals module reads it too (`rental_payments.money_for`).

  `property_ledger_entries` is not read: it is derived from bookings or typed
  by hand, and it answers a different question (what a building returns).
  Entries typed there by hand are named in a note, because they may be money
  nobody recorded anywhere else.

── Who sees what ───────────────────────────────────────────────────────────

Finance opens the page, but stays, sales and wages belong to other modules. A
reader without one of them gets a result WITHOUT that source, and the page
says so. Silently leaving it out would show a profit that is not one; silently
leaving it in would hand out a wage (one employee: the sum is the wage).
"""
from __future__ import annotations

import calendar
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.instance import module_enabled
from app.core.permissions import Permissions
from app.core.timezone import business_date, business_day_bounds, business_today
from app.models.booking import Booking
from app.models.booking_payment import BOOKING_PAYMENT_SETTLED, BookingPayment
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.expense import UNCATEGORISED_LABEL
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.profit_loss import COUNTED, NOT_COUNTED
from app.models.property import Property
from app.models.property_ledger import PropertyLedgerEntry
from app.models.rental_payment import (
    COLLECTION_INVOICE,
    PAYOUT_SOURCES,
    SOURCE_AIRBNB_PAYOUT,
    SOURCE_BITCOIN,
    SOURCE_BOOKING_PAYOUT,
    SOURCE_EFT,
    SOURCE_LEGACY,
    SOURCE_NB_TRANSFER,
    SOURCE_PAYBRIDGE_CARD,
    SOURCE_LABELS,
    SOURCE_REFUND,
    RentalPayment,
    RentalPaymentAllocation,
)
from app.models.sale import Sale
from app.models.tenant import Tenant
from app.services import expenses, payroll_math, sale_books
from app.services.invoice_recipients import recipient_names
from app.services.payments import outstanding, paid_by_invoice
from app.utils.workdays import tenant_working_days

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

INCOME = "income"
EXPENSE = "expense"
EXCLUDED = "excluded"

#: Rows this module makes up. The colon keeps them apart from expense
#: categories, whose keys are letters, digits and underscores only
#: (`expenses.slugify_category`), so a category somebody names "Wages" stays a
#: row of its own.
KEY_INVOICES = "income:invoices"
KEY_STAYS = "income:stays"
KEY_POS = "income:pos"
KEY_FEES = "expense:platform_fees"
KEY_WAGES = "expense:wages"
KEY_UNCATEGORISED = "expense:uncategorised"

INCOME_ROWS = ((KEY_INVOICES, "Invoices"), (KEY_STAYS, "Stays"), (KEY_POS, "Point of sale"))
FEES_LABEL = "Platform and payment fees"
WAGES_LABEL = "Wages (estimated)"

#: A stay paid by invoice whose money was recorded on the stay as well.
THROUGH_INVOICE = "through_invoice"
THROUGH_INVOICE_LABEL = "Counted through the stay's invoice"

#: How long after a payout the platform's invoice for the same fee turns up.
COMMISSION_WINDOW = timedelta(days=62)

#: The statuses that mean "owed", as the dashboard's Outstanding tile reads
#: them. Pinned against it by a test, not imported: the dashboard is a route.
OPEN_RECEIVABLE = ("sent", "reminded", "overdue")
OPEN_PAYABLE = ("approved",)


@dataclass(frozen=True)
class Access:
    """Which other modules' money this result may contain."""
    rentals: bool = True
    pos: bool = True
    wages: bool = True
    #: One line per person. Without the Staff right: one sum per month.
    wage_names: bool = True
    #: This is the company the reader works in. The till journal and the staff
    #: list show that one, so a link to them is only right here.
    active: bool = True


def access_for(perms: Permissions, tenant_id: int, active_tenant_id: int) -> Access:
    """What one person may see added up.

    Wages come with Finance, for every company the reader may see (the operator,
    2026-12-19, after his walk-through: without them the result is no answer).
    It is the one place where Staff data leaves the ACTIVE company, and what
    leaves is money: who earns it is named only to somebody with the Staff
    right. CLAUDE.md §4 lists it.
    """
    return Access(
        rentals=perms.has("rentals"),
        pos=perms.has("pos"),
        wages=module_enabled("staff"),
        wage_names=perms.has("staff"),
        active=tenant_id == active_tenant_id,
    )


def full_access() -> Access:
    """For the sheet in the accounting folder: everything this installation uses."""
    return Access(
        rentals=module_enabled("rentals"), pos=module_enabled("pos"), wages=module_enabled("staff"),
        wage_names=False,
    )


@dataclass
class Line:
    section: str
    key: str
    label: str
    day: date
    #: In the direction of its section: an expense is positive, a refund to a
    #: guest is negative income.
    amount: Decimal
    currency: str
    party: str
    reference: str = ""
    #: VAT inside an income amount, where the ERP knows it.
    vat: Decimal = ZERO
    #: What the line can be opened as: invoice | incoming_invoice | stay |
    #: payments | sale | employee | wages (a month's sum, nothing to open).
    source: str = ""
    source_id: Optional[int] = None
    category: Optional[str] = None
    treatment: Optional[str] = None
    #: Whether category and treatment can be changed on this line.
    editable: bool = False


@dataclass
class Row:
    key: str
    label: str
    months: list[Decimal]
    lines: int

    @property
    def total(self) -> Decimal:
        return sum(self.months, ZERO)


@dataclass
class CurrencyResult:
    currency: str
    income: list[Row]
    expenses: list[Row]
    excluded: list[Row]
    vat_in_income: Decimal
    #: As of today, whatever year is in view.
    receivable: Decimal = ZERO
    payable: Decimal = ZERO

    @staticmethod
    def _by_month(rows: list[Row]) -> list[Decimal]:
        return [sum((r.months[m] for r in rows), ZERO) for m in range(12)]

    @property
    def income_months(self) -> list[Decimal]:
        return self._by_month(self.income)

    @property
    def expense_months(self) -> list[Decimal]:
        return self._by_month(self.expenses)

    @property
    def result_months(self) -> list[Decimal]:
        return [i - e for i, e in zip(self.income_months, self.expense_months)]

    @property
    def result(self) -> Decimal:
        return sum(self.result_months, ZERO)


@dataclass
class NoteItem:
    """One thing a note is about: where it is, and how to settle it here."""
    text: str
    link: Optional[str] = None
    #: A document that can be classified from the note itself.
    source: Optional[str] = None
    source_id: Optional[int] = None
    #: (button, treatment)
    choices: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Note:
    """Something the reader has to know before trusting the number."""
    code: str
    text: str
    #: "warning": the result is incomplete or may be wrong. "info": how it is meant.
    level: str = "warning"
    link: Optional[str] = None
    items: list[NoteItem] = field(default_factory=list)


@dataclass
class ProfitLoss:
    tenant_id: int
    company: str
    year: int
    currencies: list[CurrencyResult]
    #: Income sources and wages that are NOT in the result: stays | sales | wages.
    missing: list[str]
    notes: list[Note] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)


def _q(value) -> Decimal:
    return Decimal(value or 0).quantize(CENT, rounding=ROUND_HALF_UP)


# ── The sources ──────────────────────────────────────────────────────────────

async def _invoice_lines(session, tenant_id, first, last) -> list[Line]:
    rows = (await session.exec(
        select(Payment, Invoice)
        .join(Invoice, Invoice.id == Payment.invoice_id)  # type: ignore[arg-type]
        .where(Payment.tenant_id == tenant_id, Invoice.tenant_id == tenant_id)
        .where(Payment.paid_on >= first, Payment.paid_on <= last)
        # A replaced version is not a second claim; the finance list and the
        # dashboard leave it out too.
        .where(Invoice.superseded_by_id.is_(None))  # type: ignore[union-attr]
    )).all()
    names = await recipient_names(session, list({inv.id: inv for _, inv in rows}.values()))
    out = []
    for payment, inv in rows:
        amount, total = _q(payment.amount), Decimal(inv.total_amount or 0)
        section, key, label = INCOME, KEY_INVOICES, "Invoices"
        if inv.profit_loss_treatment in NOT_COUNTED:
            section, key, label = _excluded(inv.profit_loss_treatment, money_in=True)
        out.append(Line(
            section=section, key=key, label=label, day=payment.paid_on, amount=amount,
            currency=inv.currency, party=names.get(inv.id, ""), reference=inv.invoice_number,
            vat=_q(amount * Decimal(inv.vat_amount or 0) / total) if total else ZERO,
            source="invoice", source_id=inv.id, treatment=inv.profit_loss_treatment, editable=True,
        ))
    return out


async def _incoming_lines(session, tenant_id, first, last, labels) -> list[Line]:
    rows = (await session.exec(
        select(Payment, IncomingInvoice)
        .join(IncomingInvoice, IncomingInvoice.id == Payment.incoming_invoice_id)  # type: ignore[arg-type]
        .where(Payment.tenant_id == tenant_id, IncomingInvoice.tenant_id == tenant_id)
        .where(Payment.paid_on >= first, Payment.paid_on <= last)
    )).all()
    ids = {inv.id for _, inv in rows}
    invested: set[int] = set()
    if ids:
        # Booked against a rental as an investment (FB10): the one case where
        # the ERP already knows that a bill was not a running cost. `ids` are
        # this company's own bills, and that is the company boundary here. The
        # HOUSE may belong to the other company: one pays, the other owns.
        invested = set((await session.exec(
            select(PropertyLedgerEntry.incoming_invoice_id)
            .where(PropertyLedgerEntry.incoming_invoice_id.in_(ids))  # type: ignore[union-attr]
            .where(PropertyLedgerEntry.entry_type == "investment")
        )).all())
    out = []
    for payment, inv in rows:
        treatment = inv.profit_loss_treatment
        if treatment is None and inv.id in invested:
            treatment = "investment"
        if treatment in NOT_COUNTED:
            section, key, label = _excluded(treatment, money_in=False)
        else:
            section = EXPENSE
            key = inv.expense_category or KEY_UNCATEGORISED
            label = labels.get(inv.expense_category or "", UNCATEGORISED_LABEL)
        out.append(Line(
            section=section, key=key, label=label, day=payment.paid_on, amount=_q(payment.amount),
            currency=inv.currency, party=inv.counterparty_name,
            reference=inv.counterparty_reference_to_use or "",
            source="incoming_invoice", source_id=inv.id,
            category=inv.expense_category, treatment=treatment, editable=True,
        ))
    return out


async def _stay_lines(session, tenant_id, first, last) -> list[Line]:
    payments = (await session.exec(
        select(RentalPayment)
        .where(RentalPayment.tenant_id == tenant_id)
        .where(RentalPayment.source != SOURCE_NB_TRANSFER)
        .where(RentalPayment.paid_on >= first, RentalPayment.paid_on <= last)
    )).all()
    by_payment: dict[int, list] = {}
    if payments:
        for alloc, booking in (await session.exec(
            select(RentalPaymentAllocation, Booking)
            .join(Booking, Booking.id == RentalPaymentAllocation.booking_id)  # type: ignore[arg-type]
            .where(RentalPaymentAllocation.tenant_id == tenant_id)
            .where(RentalPaymentAllocation.payment_id.in_([p.id for p in payments]))  # type: ignore[attr-defined]
        )).all():
            by_payment.setdefault(alloc.payment_id, []).append((alloc, booking))

    out = []
    for p in payments:
        shares = by_payment.get(p.id, [])
        through_invoice = sum(
            (Decimal(a.amount) for a, b in shares if _paid_by_invoice(b)), Decimal("0"),
        )
        # One booking: open that booking. A payout for several, or a movement
        # nobody has matched yet: the payments page, where both are listed.
        source, source_id = ("stay", shares[0][1].id) if len(shares) == 1 else ("payments", None)
        common = dict(
            day=p.paid_on, currency=p.currency, party=SOURCE_LABELS.get(p.source, p.source),
            # A payout names each stay with its share; here only the numbers.
            reference=", ".join(part.split("=")[0].strip() for part in (p.booking_ref or "").split(",")),
            source=source, source_id=source_id,
        )
        counted = _q(p.amount_gross) - _q(through_invoice)
        if counted:
            out.append(Line(section=INCOME, key=KEY_STAYS, label="Stays", amount=counted, **common))
        if through_invoice:
            out.append(_through_invoice_line(_q(through_invoice), common))
        if p.fee:
            out.append(Line(
                section=EXPENSE, key=KEY_FEES, label=FEES_LABEL, amount=_q(p.fee), **common,
            ))

    start, end = business_day_bounds(first, last)
    for p, booking in (await session.exec(
        select(BookingPayment, Booking)
        .join(Booking, Booking.id == BookingPayment.booking_id)  # type: ignore[arg-type]
        .where(BookingPayment.tenant_id == tenant_id)
        .where(BookingPayment.status == BOOKING_PAYMENT_SETTLED)
        .where(BookingPayment.settled_at >= start, BookingPayment.settled_at < end)  # type: ignore[operator]
    )).all():
        common = dict(
            day=business_date(p.settled_at), currency=p.currency, party="Bitcoin payment",
            reference=booking.platform_ref or "", source="stay", source_id=booking.id,
        )
        if _paid_by_invoice(booking):
            out.append(_through_invoice_line(_q(p.amount), common))
        else:
            out.append(Line(section=INCOME, key=KEY_STAYS, label="Stays", amount=_q(p.amount), **common))
    return out


def _paid_by_invoice(booking: Booking) -> bool:
    return booking.collection == COLLECTION_INVOICE and booking.invoice_id is not None


def _through_invoice_line(amount: Decimal, common: dict) -> Line:
    return Line(
        section=EXCLUDED, key=f"{THROUGH_INVOICE}:in", label=f"{THROUGH_INVOICE_LABEL}, money in",
        amount=amount, **common,
    )


async def _sale_lines(session, tenant_id, first, last) -> list[Line]:
    start, end = business_day_bounds(first, last)
    sales = (await session.exec(
        select(Sale)
        .where(Sale.tenant_id == tenant_id, *sale_books.in_the_books())
        .where(Sale.sold_at >= start, Sale.sold_at < end)
    )).all()
    return [
        Line(
            section=INCOME, key=KEY_POS, label="Point of sale", day=business_date(s.sold_at),
            amount=_q(s.total_amount), currency=s.currency, party=s.payment_method.capitalize(),
            reference=s.receipt_number, vat=_q(s.vat_amount), source="sale", source_id=s.id,
        )
        for s in sales
    ]


async def _sale_notes(session, tenant_id, first, last, active: bool) -> list[Note]:
    """A paid sale that nobody recorded is not income. Silence would hide a
    real one whose guest wanted no receipt."""
    start, end = business_day_bounds(first, last)
    rows = (await session.exec(
        select(Sale.currency, func.count(), func.sum(Sale.total_amount), func.min(Sale.sold_at),
               func.max(Sale.sold_at))
        .where(Sale.tenant_id == tenant_id, *sale_books.undecided())
        .where(Sale.sold_at >= start, Sale.sold_at < end)
        .group_by(Sale.currency).order_by(Sale.currency)
    )).all()
    notes = []
    for currency, count, total, oldest, newest in rows:
        one = count == 1
        notes.append(Note(
            "sales_undecided",
            f"{count} paid {'sale' if one else 'sales'} at the till, {currency} {total:,.2f}, "
            f"{'is' if one else 'are'} not included, because no receipt was printed or opened and nobody "
            f"recorded {'it' if one else 'them'}. Say on the day end whether "
            f"{'it was real' if one else 'they were real'}.",
            link=(f"/pos/journal?from={business_date(oldest)}&to={business_date(newest)}" if active else None),
        ))
    return notes


def _monthly_wage(contract: EmploymentContract, hours, days: int) -> Optional[Decimal]:
    """One month at this contract's rate, by the formula the contract prints."""
    if contract.salary_amount:
        return Decimal(contract.salary_amount)
    if contract.hourly_rate:
        return payroll_math.monthly_from_hourly(contract.hourly_rate, hours, days)
    if contract.daily_rate:
        rates = payroll_math.compute_rates(
            basis="daily", amount=contract.daily_rate, hours_per_day=hours, days_per_week=days,
            currency="",  # only the monthly figure is used, never the formula text
        )
        return rates["monthly"] if rates else None
    return None


def without_names(lines: list[Line]) -> list[Line]:
    """The wages of a month as one line: for a reader without the Staff right,
    and for every file, which travels further than any right."""
    out: list[Line] = []
    wages: dict[tuple[date, str], Line] = {}
    for line in lines:
        if line.key != KEY_WAGES:
            out.append(line)
            continue
        have = wages.get((line.day, line.currency))
        if have:
            have.amount += line.amount
            continue
        wages[(line.day, line.currency)] = total = Line(
            section=line.section, key=line.key, label=line.label, day=line.day, amount=line.amount,
            currency=line.currency, party="All employees", reference=line.reference, source="wages",
        )
        out.append(total)
    return out


async def _wage_lines(
    session, tenant: Tenant, year: int, today: date, link: Optional[str],
) -> tuple[list[Line], list[Note]]:
    """Contract wages, month by month, up to and including the current month.

    The running month counts in full: its wage is owed by the end of it, and a
    result that leaves it out looks better than it is. A contract that starts
    or ends inside a month counts for its days.
    """
    last_month = 12 if year < today.year else today.month if year == today.year else 0
    employees = (await session.exec(
        select(Employee).where(Employee.tenant_id == tenant.id).order_by(Employee.id)
    )).all()
    if not employees or not last_month:
        return [], []
    contracts: dict[int, list[EmploymentContract]] = {}
    for c in (await session.exec(
        select(EmploymentContract)
        .where(EmploymentContract.employee_id.in_([e.id for e in employees]))  # type: ignore[attr-defined]
        .order_by(EmploymentContract.start_date, EmploymentContract.version, EmploymentContract.id)
    )).all():
        contracts.setdefault(c.employee_id, []).append(c)

    currency = regional.effective_currency(tenant)
    horizon = date(year, last_month, calendar.monthrange(year, last_month)[1])
    lines: list[Line] = []
    no_wage = no_end = 0
    for emp in employees:
        chain = contracts.get(emp.id, [])
        days = emp.working_days_per_week or len(tenant_working_days(tenant))
        months = [ZERO] * 12
        for i, c in enumerate(chain):
            end = c.end_date
            if i + 1 < len(chain):
                # The next version takes over on its first day.
                takeover = chain[i + 1].start_date - timedelta(days=1)
                end = min(end, takeover) if end else takeover
                if emp.employment_end_date:
                    end = min(end, emp.employment_end_date)
            elif emp.employment_end_date:
                # Paid until the recorded end, whatever the last version says.
                end = emp.employment_end_date
            elif end is None and not emp.is_active:
                # Left, and nobody wrote down when. Any month we pick would be
                # an invention, so the last contract stays out and is named.
                no_end += 1 if c.start_date <= horizon else 0
                continue
            monthly = _monthly_wage(c, emp.working_hours_per_day, days)
            if not monthly:
                continue
            for m in range(1, last_month + 1):
                length = calendar.monthrange(year, m)[1]
                month_start, month_end = date(year, m, 1), date(year, m, length)
                worked = (min(end or month_end, month_end) - max(c.start_date, month_start)).days + 1
                if worked > 0:
                    months[m - 1] += monthly * worked / length
        for m, amount in enumerate(months, start=1):
            if _q(amount):
                lines.append(Line(
                    section=EXPENSE, key=KEY_WAGES, label=WAGES_LABEL,
                    day=date(year, m, calendar.monthrange(year, m)[1]), amount=_q(amount),
                    currency=currency, party=f"{emp.first_name} {emp.last_name}",
                    reference="Contract wage", source="employee", source_id=emp.id,
                ))
        starts_later = bool(chain) and chain[0].start_date > horizon
        ended = emp.employment_end_date is not None and emp.employment_end_date < date(year, last_month, 1)
        if (
            emp.is_active and year == today.year and not _q(months[last_month - 1])
            and not starts_later and not ended
        ):
            no_wage += 1

    notes = []
    if lines:
        notes.append(Note(
            "wages_estimated",
            "Wages are estimated from the employment contracts. Employer contributions, "
            "overtime and bonuses are not included.",
            level="info",
        ))
    if no_wage:
        notes.append(Note(
            "wages_without_contract",
            f"{no_wage} active {_people(no_wage)} no contract with a wage for this month, "
            "so their wages are missing.",
            link=link,
        ))
    if no_end:
        notes.append(Note(
            "wages_without_end",
            f"{no_end} former {_people(no_end)} no end of employment on file, "
            "so their last wages are missing.",
            link=link,
        ))
    return lines, notes


def _people(n: int) -> str:
    return "employee has" if n == 1 else "employees have"


# ── What the reader has to know ──────────────────────────────────────────────

async def _rental_notes(session, tenant: Tenant, first, last, lines: list[Line]) -> list[Note]:
    notes = []
    tenant_id = tenant.id
    unknown = (await session.exec(
        select(RentalPayment, RentalPaymentAllocation.booking_id)
        .join(RentalPaymentAllocation, RentalPaymentAllocation.payment_id == RentalPayment.id,  # type: ignore[arg-type]
              isouter=True)
        .where(RentalPayment.tenant_id == tenant_id)
        .where(RentalPayment.source.in_([SOURCE_PAYBRIDGE_CARD, *PAYOUT_SOURCES]))  # type: ignore[attr-defined]
        .where(RentalPayment.fee.is_(None))  # type: ignore[union-attr]
        .where(RentalPayment.paid_on >= first, RentalPayment.paid_on <= last)
        .order_by(RentalPayment.paid_on, RentalPayment.id)
    )).all()
    # A payout for several stays is one payment: the first stay opens it.
    by_id = {p.id: (p, booking_id) for p, booking_id in reversed(unknown)}
    if by_id:
        n = len(by_id)
        notes.append(Note(
            "fees_unknown",
            f"The fee on {n} {'payment' if n == 1 else 'payments'} for stays is not known yet, so fees "
            "will still go up. It is on the payment provider's statement and can be entered on the stay.",
            items=[
                NoteItem(
                    f"{SOURCE_LABELS.get(p.source, p.source)} of {_day(p.paid_on)}, {p.currency} "
                    f"{p.amount_gross:,.2f}" + (f", stay #{booking_id}" if booking_id else ", no stay yet"),
                    link=f"/rentals/bookings/{booking_id}#payments" if booking_id else "/rentals/payments",
                )
                for p, booking_id in sorted(by_id.values(), key=lambda row: (row[0].paid_on, row[0].id))
            ],
        ))

    # The platform keeps its commission from the payout and then invoices it.
    # Paying that invoice in Finance counts the same money a second time
    # (measured on real data, 2026-12-19: one invoice, to the cent).
    fees = (await session.exec(
        select(RentalPayment.fee, RentalPayment.currency, RentalPayment.paid_on)
        .where(RentalPayment.tenant_id == tenant_id)
        .where(RentalPayment.source.in_(PAYOUT_SOURCES))  # type: ignore[attr-defined]
        .where(RentalPayment.fee > 0)  # type: ignore[operator]
        .where(RentalPayment.paid_on >= first - COMMISSION_WINDOW, RentalPayment.paid_on <= last)
    )).all()
    for line in lines:
        # `counted` is a person saying "I looked, this one is real".
        if line.section != EXPENSE or line.source != "incoming_invoice" or line.treatment == COUNTED:
            continue
        hit = next((
            paid_on for fee, currency, paid_on in fees
            if _q(fee) == line.amount and currency == line.currency
            and paid_on <= line.day <= paid_on + COMMISSION_WINDOW
        ), None)
        if hit:
            notes.append(Note(
                "possible_double",
                f"{line.party}, {line.currency} {line.amount:,.2f}: the payout of {_day(hit)} already had "
                "this exact amount deducted as a fee. If it is the same money, it counts twice here.",
                items=[NoteItem(
                    "Is it the same money?", link=f"/finance/incoming/{line.source_id}",
                    source=line.source, source_id=line.source_id,
                    choices=[("Yes, count it once", "already_deducted"), ("No, count both", COUNTED)],
                )],
            ))

    typed = (await session.exec(
        select(PropertyLedgerEntry, Property.name)
        .join(Property, Property.id == PropertyLedgerEntry.property_id)  # type: ignore[arg-type]
        .where(Property.tenant_id == tenant_id)
        .where(PropertyLedgerEntry.is_auto == False)  # noqa: E712
        .where(PropertyLedgerEntry.incoming_invoice_id.is_(None))  # type: ignore[union-attr]
        .where(PropertyLedgerEntry.entry_type.in_(["income", "expense"]))  # type: ignore[attr-defined]
        .where(PropertyLedgerEntry.entry_date >= first, PropertyLedgerEntry.entry_date <= last)
        .order_by(PropertyLedgerEntry.entry_date, PropertyLedgerEntry.id)
    )).all()
    if typed:
        one = len(typed) == 1
        currency = regional.effective_currency(tenant)
        notes.append(Note(
            "ledger_typed",
            f"{len(typed)} {'entry' if one else 'entries'} typed by hand into a rental's own ledger "
            f"{'is' if one else 'are'} not included. If that money is not recorded as a payment "
            "or an invoice, it is missing here.",
            items=[
                NoteItem(
                    f"{name}: {e.entry_type} of {_day(e.entry_date)}, {currency} {e.amount:,.2f}, "
                    f"{e.note or e.category.replace('_', ' ')}",
                    link=f"/rentals/{e.property_id}",
                )
                for e, name in typed
            ],
        ))
    return notes


async def _recorded_but_off(session, tenant_id, first, last, off: set[str]) -> list[tuple[str, str]]:
    """(missing source, sentence) for a module this installation switched off
    while its money is still in the database. Nothing recorded, nothing said:
    an installation that never used the till is not missing its sales."""
    start, end = business_day_bounds(first, last)
    checks = {
        "rentals": ("stays", "Rentals", "payments for stays", select(func.count()).select_from(RentalPayment)
                    .where(RentalPayment.tenant_id == tenant_id, RentalPayment.source != SOURCE_NB_TRANSFER)
                    .where(RentalPayment.paid_on >= first, RentalPayment.paid_on <= last)),
        "pos": ("sales", "Point of sale", "sales", select(func.count()).select_from(Sale)
                .where(Sale.tenant_id == tenant_id, *sale_books.in_the_books())
                .where(Sale.sold_at >= start, Sale.sold_at < end)),
        "staff": ("wages", "Staff", "wages", select(func.count()).select_from(EmploymentContract)
                  .join(Employee, Employee.id == EmploymentContract.employee_id)  # type: ignore[arg-type]
                  .where(Employee.tenant_id == tenant_id, EmploymentContract.start_date <= last)),
    }
    out = []
    for module, (source, name, what, query) in checks.items():
        if module in off and (await session.exec(query)).one():
            out.append((source, f"{name} is switched off on this installation, so the {what} "
                                "recorded there are not included."))
    return out


def _day(d: date) -> str:
    return f"{d.day} {expenses.MONTHS[d.month - 1]} {d.year}"


async def open_amounts(session: AsyncSession, tenant_id: int) -> dict[str, tuple[Decimal, Decimal]]:
    """currency -> (still to receive, still to pay), as of now."""
    out: dict[str, list[Decimal]] = {}
    invoices = (await session.exec(
        select(Invoice.id, Invoice.total_amount, Invoice.currency)
        .where(Invoice.tenant_id == tenant_id)
        .where(Invoice.status.in_(OPEN_RECEIVABLE))  # type: ignore[attr-defined]
        .where(Invoice.superseded_by_id.is_(None))  # type: ignore[union-attr]
    )).all()
    bills = (await session.exec(
        select(IncomingInvoice.id, IncomingInvoice.amount, IncomingInvoice.currency)
        .where(IncomingInvoice.tenant_id == tenant_id)
        .where(IncomingInvoice.status.in_(OPEN_PAYABLE))  # type: ignore[attr-defined]
    )).all()
    for side, rows in enumerate((invoices, bills)):
        paid = await paid_by_invoice(session, [r[0] for r in rows], incoming=side == 1)
        for doc_id, total, currency in rows:
            rest = outstanding(Decimal(total), paid.get(doc_id, ZERO))
            if rest:
                out.setdefault(currency, [ZERO, ZERO])[side] += rest
    return {cur: (r, p) for cur, (r, p) in out.items()}


def _excluded(reason: str, *, money_in: bool) -> tuple[str, str, str]:
    """(section, key, label). A loan received and a loan repaid are two rows:
    adding them up would be the same mistake as adding two currencies."""
    direction = "in" if money_in else "out"
    return EXCLUDED, f"{reason}:{direction}", f"{NOT_COUNTED[reason]}, money {direction}"


# ── Putting it together ──────────────────────────────────────────────────────

def _rows(lines: Iterable[Line], fixed: Iterable[tuple[str, str]] = ()) -> list[Row]:
    rows = {key: Row(key, label, [ZERO] * 12, 0) for key, label in fixed}
    for line in lines:
        row = rows.setdefault(line.key, Row(line.key, line.label, [ZERO] * 12, 0))
        row.months[line.day.month - 1] += line.amount
        row.lines += 1
    return [r for r in rows.values() if r.lines]


async def build(
    session: AsyncSession, tenant: Tenant, year: int, access: Access,
) -> ProfitLoss:
    """Everything that moved for one company in one calendar year."""
    first, last = date(year, 1, 1), date(year, 12, 31)
    today = business_today()
    labels = await expenses.category_labels(session)

    lines = await _invoice_lines(session, tenant.id, first, last)
    lines += await _incoming_lines(session, tenant.id, first, last, labels)
    missing: list[str] = []
    notes: list[Note] = []
    off = {m for m in ("rentals", "pos", "staff") if not module_enabled(m)}
    if access.rentals:
        lines += await _stay_lines(session, tenant.id, first, last)
        notes += await _rental_notes(session, tenant, first, last, lines)
    elif "rentals" not in off:
        missing.append("stays")
        notes.append(Note("no_rentals", "Income from stays is not included, because you do not have access to Rentals."))
    if access.pos:
        lines += await _sale_lines(session, tenant.id, first, last)
        notes += await _sale_notes(session, tenant.id, first, last, access.active)
    elif "pos" not in off:
        missing.append("sales")
        notes.append(Note("no_pos", "Sales are not included, because you do not have access to Point of sale."))
    if access.wages:
        wages, wage_notes = await _wage_lines(
            session, tenant, year, today, "/staff" if access.active and access.wage_names else None,
        )
        lines += wages if access.wage_names else without_names(wages)
        notes += wage_notes
    for source, text in await _recorded_but_off(session, tenant.id, first, last, off):
        missing.append(source)
        notes.append(Note("module_off", text))

    lines.sort(key=lambda l: (l.day, l.section, l.key, l.source, l.source_id or 0, l.reference))
    open_by_currency = await open_amounts(session, tenant.id)
    own = regional.effective_currency(tenant)
    # The company's own currency first, and always there: an empty year shows
    # zeros in a currency rather than nothing at all.
    codes = [own, *sorted(({l.currency for l in lines} | set(open_by_currency)) - {own})]
    results = []
    for code in codes:
        mine = [l for l in lines if l.currency == code]
        receivable, payable = open_by_currency.get(code, (ZERO, ZERO))
        results.append(CurrencyResult(
            currency=code,
            income=_rows((l for l in mine if l.section == INCOME), INCOME_ROWS),
            # Largest first: the question is what the money goes on.
            expenses=sorted(
                _rows(l for l in mine if l.section == EXPENSE), key=lambda r: (-r.total, r.label),
            ),
            excluded=sorted(_rows(l for l in mine if l.section == EXCLUDED), key=lambda r: r.label),
            vat_in_income=sum((l.vat for l in mine if l.section == INCOME), ZERO),
            receivable=receivable,
            payable=payable,
        ))
    return ProfitLoss(
        tenant_id=tenant.id, company=tenant.display_name, year=year,
        currencies=results, missing=missing, notes=notes, lines=lines,
    )


def digest(pl: ProfitLoss, target: str) -> str:
    """A fingerprint of everything the sheet prints, and of where it goes.

    Without the time stamp, or every hour would be a new version in the
    accountants' folder. Open amounts are not in the sheet, so not in here.
    """
    content = [
        target, pl.company, pl.year,
        [(n.code, n.text, [i.text for i in n.items]) for n in pl.notes],
        [(l.section, l.key, l.label, l.day.isoformat(), str(l.amount), l.currency, l.party,
          l.reference, str(l.vat), l.source, l.source_id) for l in pl.lines],
    ]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()
