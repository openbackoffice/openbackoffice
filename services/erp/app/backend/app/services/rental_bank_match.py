"""The bank account's lines: storing them, what is missing, and which payment
each one proves (RENT-FIN-5).

── One ledger out of many statements ────────────────────────────────────────

Statements overlap: a monthly one, a six-month one and the app's list can all
hold the same line. Day, amount and the balance after it are the same in every
format, so they are the key (`BankTransactionRaw.line_key`).

Balance plus amount is the next balance. Where that breaks, a line is missing,
and the difference is the missing amount. So whether a month is complete is a
question to the whole ledger, never to one file: a list of money in only is
complete as soon as another statement brings the money out.

── What a line proves ───────────────────────────────────────────────────────

    NIGHTSB <number>              the channel manager paid out card payments
    NO.<payout id>/ID.<listing>   a Booking.com payout
    Airbnb Payment, PAYONEER      an Airbnb payout
    anything else                 a guest's bank transfer, or not a stay at all

**A tick with a line behind it is proof** (`bank_transaction_id`). The ERP sets
it where the amount agrees to the cent, and never changes what a person typed:
a different amount becomes a question with the bank's figure as the proposal.

── Cards behind a transfer ──────────────────────────────────────────────────

The transfer does not say which card payments it pays out, but the fee does:
per card 2.75, 2.95 or 3.25 %, plus a fixed amount once per transfer, all plus
VAT. Of the card payments still open, exactly one combination gives the amount
on the bank (measured on ten transfers in a row, oldest first, each card used
once). **No combination or more than one is never guessed at**; a person gets
the question and the next statement or card mail may still answer it.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations, product
from typing import Iterable, Optional, Sequence

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.models.bank_transaction import BankTransactionRaw
from app.models.booking import Booking
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.rental_document import RentalDocumentRead
from app.models.rental_payment import (
    SOURCE_AIRBNB_PAYOUT,
    SOURCE_BOOKING_PAYOUT,
    SOURCE_EFT,
    SOURCE_LABELS,
    SOURCE_NB_TRANSFER,
    SOURCE_PAYBRIDGE_CARD,
    SOURCE_REFUND,
    STATE_ANNOUNCED,
    STATE_BANK_CONFIRMED,
    RentalPayment,
    RentalPaymentAllocation,
    RentalPaymentReview,
)
from app.models.tenant import Tenant
from app.services import rental_doc_reader as reader, rental_payments as rp

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
#: Two printed amounts of the same money.
SAME_MONEY = Decimal("0.02")

CARD_RATES = (Decimal("0.0275"), Decimal("0.0295"), Decimal("0.0325"))
TRANSFER_FEE = Decimal("3.00")
#: On the processor's fee, as its invoice charges it: a fact about the vendor.
FEE_VAT = Decimal("1.15")
#: A transfer pays out the cards of a few days.
CARD_DAYS = 30
MAX_CARDS = 5
MAX_POOL = 16

#: Days between a movement's own date and the bank's.
PAYOUT_BEFORE, PAYOUT_AFTER = 2, 10
TRANSFER_DAYS = 12
#: How far apart two amounts may be to still look like one payment.
CLOSE = Decimal("0.10")
#: A platform payout this many days old that no statement shows is missing.
PAYOUT_MISSING_DAYS = 7

_TRANSFER = re.compile(r"NIGHTSB\s+(\d{5,})")
_BOOKING_COM = re.compile(r"NO\.([A-Z0-9]{16})/ID\.(\d{5,8})")
_AIRBNB = re.compile(r"airbnb payment|payoneer", re.I)


# ── Ledger ─────────────────────────────────────────────────────────────────

def line_keys(lines: Iterable[reader.BankLine]) -> list[str]:
    """The same amount out, in and out again on one day gives the same three
    figures twice, so a repeat within one document is numbered."""
    seen: Counter[str] = Counter()
    keys = []
    for line in lines:
        key = f"{line.day.isoformat()}|{line.amount}|{line.balance}"
        seen[key] += 1
        keys.append(key if seen[key] == 1 else f"{key}|{seen[key]}")
    return keys


def account_of(tenant: Tenant) -> str:
    return reader.account_digits(tenant.bank_account_number)


async def store(session: AsyncSession, tenant: Tenant, reading: reader.Reading, batch: str) -> int:
    """Keep every line not known yet. Returns how many were new. Does not commit."""
    account = account_of(tenant)
    known = set((await session.exec(
        select(BankTransactionRaw.line_key).where(
            BankTransactionRaw.tenant_id == tenant.id, BankTransactionRaw.bank_account == account,
            BankTransactionRaw.line_key != None)  # noqa: E711
    )).all())
    currency = regional.effective_currency(tenant)
    new = 0
    for key, line in zip(line_keys(reading.lines), reading.lines):
        if key in known:
            continue
        session.add(BankTransactionRaw(
            tenant_id=tenant.id, bank_account=account, import_batch_id=batch[:32], date=line.day,
            amount=line.amount, currency=currency, counterparty=line.text[:300], balance_after=line.balance,
            line_key=key, raw_data={"form": reading.form, "text": line.text}, status="pending",
        ))
        new += 1
    await session.flush()
    return new


def in_order(rows: Sequence[BankTransactionRaw]) -> tuple[list[BankTransactionRaw], list[tuple[date, Decimal]]]:
    """The lines oldest first, and where the chain breaks: (day, missing amount)."""
    ordered: list[BankTransactionRaw] = []
    gaps: list[tuple[date, Decimal]] = []
    balance: Optional[Decimal] = None
    by_day: dict[date, list[BankTransactionRaw]] = {}
    for row in sorted(rows, key=lambda r: (r.date, r.id or 0)):
        by_day.setdefault(row.date, []).append(row)
    for day in sorted(by_day):
        left = by_day[day]
        while left:
            opening = {id(r): r.balance_after - r.amount for r in left}
            following = [r for r in left if opening[id(r)] == balance]
            if following:
                row = following[0]
            else:
                # Nothing continues from here: start with a line no other line
                # of the day leads to.
                row = next((r for r in left if not any(
                    o is not r and o.balance_after == opening[id(r)] for o in left)), left[0])
                if balance is not None:
                    gaps.append((day, opening[id(row)] - balance))
            ordered.append(row)
            left.remove(row)
            balance = row.balance_after
    return ordered, gaps


@dataclass
class Coverage:
    complete: bool
    reason: Optional[str] = None


async def coverage(session: AsyncSession, tenant: Tenant, start: date, end: date) -> Coverage:
    """Does the ERP hold every line of the account from `start` to `end`?"""
    rows = (await session.exec(
        select(BankTransactionRaw).where(
            BankTransactionRaw.tenant_id == tenant.id, BankTransactionRaw.bank_account == account_of(tenant),
            BankTransactionRaw.line_key != None)  # noqa: E711
    )).all()
    if not rows:
        return Coverage(False, "No bank statement has been read yet.")
    ordered, gaps = in_order(rows)
    spans = [(r.period_start, r.period_end) for r in await _bank_reads(session, tenant.id)
             if r.period_start and r.period_end and r.facts.get("form") != reader.BANK_LIST]
    first = min([ordered[0].date, *(s for s, _ in spans)])
    last = max([ordered[-1].date, *(e for _, e in spans)])
    if first > start:
        return Coverage(False, f"The account is only known from {first:%d %b %Y} on.")
    broken = [(d, amount) for d, amount in gaps if start <= d <= end]
    # A break shows on the first line after it, which may lie past the end.
    after = next(((d, amount) for d, amount in gaps if d > end), None)
    if after is not None:
        before = max((r.date for r in ordered if r.date < after[0]), default=start)
        if before < end and not any(s <= before and e >= end for s, e in spans):
            broken.append(after)
    if broken:
        out = -sum((a for _, a in broken if a < 0), ZERO)
        came = sum((a for _, a in broken if a > 0), ZERO)
        since = max((r.date for r in ordered if r.date < broken[0][0]), default=start)
        parts = [f"{out:,.2f} of money out" if out else "", f"{came:,.2f} of money in" if came else ""]
        return Coverage(False, f"Incomplete: {' and '.join(p for p in parts if p)} is missing since {since:%d %b %Y}.")
    if last < end:
        return Coverage(False, f"The account is only known up to {last:%d %b %Y}.")
    return Coverage(True)


async def _bank_reads(session: AsyncSession, tenant_id: int) -> list[RentalDocumentRead]:
    return list((await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant_id,
                                         RentalDocumentRead.rule == reader.KIND_BANK,
                                         RentalDocumentRead.outcome.in_(["filed", "noted"]))  # type: ignore[attr-defined]
    )).all())


# ── Cards behind a transfer (pure) ─────────────────────────────────────────

@dataclass
class Solution:
    cards: tuple[int, ...]           # indexes into the amounts
    fees: tuple[Decimal, ...]


def solve_transfer(net: Decimal, amounts: Sequence[Decimal]) -> list[Solution]:
    """Every set of card payments whose fees explain the transfer, one entry per
    set. The fees of a set add up to gross minus net to the cent."""
    found: list[Solution] = []
    for size in range(1, min(MAX_CARDS, len(amounts)) + 1):
        for cards in combinations(range(len(amounts)), size):
            gross = sum((amounts[i] for i in cards), ZERO)
            fee = gross - net
            # Cheap bounds first: the rates span less than a percent.
            low = (gross * CARD_RATES[0] + TRANSFER_FEE) * FEE_VAT - SAME_MONEY
            high = (gross * CARD_RATES[-1] + TRANSFER_FEE) * FEE_VAT + SAME_MONEY
            if not low <= fee <= high:
                continue
            best: Optional[tuple[Decimal, tuple[Decimal, ...]]] = None
            for rates in product(CARD_RATES, repeat=size):
                exact = (sum((amounts[i] * r for i, r in zip(cards, rates)), ZERO) + TRANSFER_FEE) * FEE_VAT
                off = abs(exact - fee)
                if off <= SAME_MONEY and (best is None or off < best[0]):
                    best = (off, rates)
            if best is None:
                continue
            fees = [(amounts[i] * r * FEE_VAT).quantize(CENT, ROUND_HALF_UP) for i, r in zip(cards, best[1])]
            # The fixed part and the cents of rounding sit on the first card.
            fees[0] += fee - sum(fees, ZERO)
            found.append(Solution(cards, tuple(fees)))
    return found


def solve_printed(net: Decimal, amounts: Sequence[Decimal], printed: Sequence[Optional[Decimal]],
                  charge: Decimal) -> list[Solution]:
    """The same question when the processor's invoice names the cards' fees:
    nothing is left to work out, only which cards they are."""
    found: list[Solution] = []
    known = [i for i, fee in enumerate(printed) if fee is not None]
    for size in range(1, min(MAX_CARDS, len(known)) + 1):
        for cards in combinations(known, size):
            fees = [printed[i] for i in cards]
            gross = sum((amounts[i] for i in cards), ZERO)
            if abs(gross - sum(fees, ZERO) - charge - net) <= SAME_MONEY:
                fees[0] += gross - net - sum(fees, ZERO)
                found.append(Solution(cards, tuple(fees)))
    return found


# ── Names and patterns (pure) ──────────────────────────────────────────────

def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def names_guest(text: str, guest: Optional[str], close: bool = False) -> bool:
    """Does a bank text name this guest? Banks cut names off ("Erin Exam"), so
    the beginnings of two of the name's words have to be there. A guest recorded
    by first name alone counts when the amount is `close`: that is enough to ask
    a person, never to tick."""
    words = [w for w in re.findall(r"[^\W\d_]+", _plain(guest or "")) if len(w) >= 3]
    said = re.findall(r"[^\W\d_]+", _plain(text))
    hits = sum(1 for w in words if any(s == w or (len(s) >= 4 and s[:5] == w[:len(s)][:5]) for s in said))
    return hits >= 2 or (close and len(words) == hits == 1 and len(words[0]) >= 4)


def pattern_of(text: str) -> str:
    """What stays the same when the same payer pays again."""
    return " ".join(re.findall(r"[^\W\d_]{2,}", _plain(text)))[:60]


# ── Matching ───────────────────────────────────────────────────────────────

@dataclass
class Match:
    transaction_id: int
    day: date
    amount: Decimal
    text: str
    booking_ids: list[int] = field(default_factory=list)


@dataclass
class Report:
    matched: list[Match] = field(default_factory=list)
    #: Money in that nothing explains, kept apart: who may not see the bank
    #: account gets the number only.
    unknown: list[Match] = field(default_factory=list)
    unsolved: list[Match] = field(default_factory=list)


async def _bookings_of(session: AsyncSession, payment_id: int) -> list[int]:
    return list((await session.exec(
        select(RentalPaymentAllocation.booking_id).where(RentalPaymentAllocation.payment_id == payment_id)
        .order_by(RentalPaymentAllocation.booking_id)
    )).all())


def prove(session: AsyncSession, payment: RentalPayment, tx: BankTransactionRaw) -> None:
    """This line is this payment. Who ticked it before stays on record."""
    payment.bank_transaction_id = tx.id
    if payment.state != STATE_BANK_CONFIRMED:
        payment.state, payment.bank_confirmed_at = STATE_BANK_CONFIRMED, datetime.utcnow()
    payment.updated_at = datetime.utcnow()
    tx.status = "matched"
    session.add(payment)
    session.add(tx)


def _nearest(tx: BankTransactionRaw, payments: list[RentalPayment]) -> Optional[RentalPayment]:
    """The one closest in time; two equally close are no answer."""
    ranked = sorted(payments, key=lambda p: abs((tx.date - p.paid_on).days))
    if not ranked:
        return None
    if len(ranked) > 1 and abs((tx.date - ranked[1].paid_on).days) == abs((tx.date - ranked[0].paid_on).days):
        return None
    return ranked[0]


async def _open_payments(session: AsyncSession, tenant_id: int, source: str) -> list[RentalPayment]:
    return list((await session.exec(
        select(RentalPayment).where(RentalPayment.tenant_id == tenant_id, RentalPayment.source == source,
                                    RentalPayment.bank_transaction_id == None)  # noqa: E711
        .order_by(RentalPayment.paid_on, RentalPayment.id)
    )).all())


async def _payout(session: AsyncSession, tx: BankTransactionRaw, source: str) -> Optional[RentalPayment]:
    found = [p for p in await _open_payments(session, tx.tenant_id, source)
             if abs(rp.net_of(p) - tx.amount) <= SAME_MONEY
             and -PAYOUT_BEFORE <= (tx.date - p.paid_on).days <= PAYOUT_AFTER]
    payment = _nearest(tx, found)
    if payment is not None:
        prove(session, payment, tx)
        await rp.settle_review(session, tx.tenant_id, f"payout_missing:{payment.id}", "Found on the bank statement")
    return payment


async def card_invoices(session: AsyncSession, tenant_id: int) -> list[RentalDocumentRead]:
    return list((await session.exec(
        select(RentalDocumentRead).where(RentalDocumentRead.tenant_id == tenant_id,
                                         RentalDocumentRead.rule == reader.KIND_CARD_FEES,
                                         RentalDocumentRead.outcome.in_(["filed", "noted"]))  # type: ignore[attr-defined]
        .order_by(RentalDocumentRead.id)
    )).all())


def printed_fees(invoices: Iterable[RentalDocumentRead]) -> dict[str, Decimal]:
    """Card payment number -> its fee with VAT."""
    return {c["ref"]: Decimal(c["amount"]) for r in invoices for c in r.facts.get("cards", [])}


def transfer_charge(invoices: Iterable[RentalDocumentRead], number: str) -> Decimal:
    return next((Decimal(t["amount"]) for r in invoices for t in r.facts.get("transfers", []) if t["ref"] == number),
                TRANSFER_FEE * FEE_VAT)


async def _transfer(session: AsyncSession, tx: BankTransactionRaw, number: str) -> Optional[RentalPayment]:
    """The transfer's own row, made from the bank line where the ERP has none."""
    known = (await session.exec(
        select(RentalPayment).where(RentalPayment.tenant_id == tx.tenant_id,
                                    RentalPayment.source == SOURCE_NB_TRANSFER,
                                    RentalPayment.external_id == number)
    )).first()
    if known is not None:
        if known.bank_transaction_id is None and abs(rp.net_of(known) - tx.amount) <= SAME_MONEY:
            prove(session, known, tx)
            return known
        return None
    pool = [p for p in (await session.exec(
        select(RentalPayment).where(
            RentalPayment.tenant_id == tx.tenant_id, RentalPayment.source == SOURCE_PAYBRIDGE_CARD,
            RentalPayment.settled_by_payment_id == None,  # noqa: E711
            RentalPayment.paid_on <= tx.date, RentalPayment.paid_on >= tx.date - timedelta(days=CARD_DAYS))
        .order_by(RentalPayment.paid_on, RentalPayment.id)
    )).all() if p.fee is None or p.origin != "manual"][-MAX_POOL:]
    invoices = await card_invoices(session, tx.tenant_id)
    printed = printed_fees(invoices)
    amounts = [Decimal(p.amount_gross) for p in pool]
    solutions = solve_printed(tx.amount, amounts, [printed.get(p.external_id or "") for p in pool],
                              transfer_charge(invoices, number)) if printed else []
    if len(solutions) != 1:
        solutions = solve_transfer(Decimal(tx.amount), amounts)
    if len(solutions) != 1:
        return None
    cards = [pool[i] for i in solutions[0].cards]
    gross = sum((Decimal(c.amount_gross) for c in cards), ZERO)
    transfer = RentalPayment(
        tenant_id=tx.tenant_id, source=SOURCE_NB_TRANSFER, external_id=number, paid_on=tx.date,
        amount_gross=gross, fee=gross - Decimal(tx.amount), amount_net=tx.amount, currency=tx.currency,
        origin="bank", state=STATE_ANNOUNCED,
    )
    session.add(transfer)
    await session.flush()
    prove(session, transfer, tx)
    for card, fee in zip(cards, solutions[0].fees):
        card.fee, card.amount_net = fee, Decimal(card.amount_gross) - fee
        card.settled_by_payment_id = transfer.id
        if card.state != STATE_BANK_CONFIRMED:
            card.state, card.bank_confirmed_at = STATE_BANK_CONFIRMED, datetime.utcnow()
        card.updated_at = datetime.utcnow()
        session.add(card)
        await _share_out(session, transfer, card, fee)
    return transfer


async def _share_out(session: AsyncSession, transfer: RentalPayment, card: RentalPayment, fee: Decimal) -> None:
    """The card's stays on the transfer, with the fee. The fee of a card stands
    on the TRANSFER's share (`money_for` adds up the shares of every line), so
    the card's own share keeps none and it counts once."""
    rows = list((await session.exec(
        select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == card.id)
        .order_by(RentalPaymentAllocation.id)
    )).all())
    total = sum((Decimal(r.amount) for r in rows), ZERO)
    left = fee
    for n, row in enumerate(rows, 1):
        part = left if n == len(rows) else (fee * Decimal(row.amount) / total).quantize(CENT) if total else ZERO
        left -= part
        mine = (await session.exec(
            select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == transfer.id,
                                                  RentalPaymentAllocation.booking_id == row.booking_id)
        )).first()
        if mine is None:
            mine = RentalPaymentAllocation(tenant_id=transfer.tenant_id, payment_id=transfer.id,
                                           booking_id=row.booking_id, amount=ZERO, fee=ZERO)
        mine.amount = Decimal(mine.amount) + Decimal(row.amount)
        mine.fee = Decimal(mine.fee or 0) + part
        session.add(mine)
    await session.flush()


async def _guest_transfer(session: AsyncSession, tx: BankTransactionRaw, docs_from: Optional[date]
                          ) -> Optional[RentalPayment]:
    """An EFT a person recorded. The same amount is proof; the same guest with
    another amount is a question, as soon as either side lies after the start."""
    near = [p for p in await _open_payments(session, tx.tenant_id, SOURCE_EFT)
            if abs((tx.date - p.paid_on).days) <= TRANSFER_DAYS]
    payment = _nearest(tx, [p for p in near if rp.net_of(p) == tx.amount])
    if payment is not None:
        prove(session, payment, tx)
        return payment
    for payment in near:
        if docs_from is None or max(tx.date, payment.paid_on) < docs_from:
            continue
        recorded = rp.net_of(payment)
        close = abs(recorded - tx.amount) <= recorded * CLOSE
        for booking_id in await _bookings_of(session, payment.id):
            booking = await session.get(Booking, booking_id)
            if booking is None or not names_guest(tx.counterparty, booking.guest_name, close):
                continue
            await rp.add_review(
                session, tenant_id=tx.tenant_id, dedupe_key=f"bank_amount:{payment.id}:{tx.id}",
                booking_id=booking.id, payment_id=payment.id, bank_transaction_id=tx.id,
                origin="bank", kind="bank_amount_differs",
                message=(f"The bank shows {tx.amount:,.2f} on {tx.date:%d %b %Y}, "
                         f"recorded is {recorded:,.2f}."),
                erp_value=f"{recorded:,.2f}", sheet_value=f"{tx.amount:,.2f}",
                proposed_value=tx.amount,
            )
            return payment
    return None


async def _known_elsewhere(session: AsyncSession, tx: BankTransactionRaw) -> bool:
    """A payment of a Finance invoice, or a payer somebody called "not a stay"."""
    paid = (await session.exec(
        select(Payment.id).join(Invoice, Invoice.id == Payment.invoice_id)  # type: ignore[arg-type]
        .where(Invoice.tenant_id == tx.tenant_id, Payment.amount == tx.amount,
               Payment.paid_on >= tx.date - timedelta(days=TRANSFER_DAYS),
               Payment.paid_on <= tx.date + timedelta(days=TRANSFER_DAYS))
    )).first()
    if paid is not None:
        return True
    pattern = pattern_of(tx.counterparty)
    for text in (await session.exec(
        select(BankTransactionRaw.counterparty)
        .join(RentalPaymentReview, RentalPaymentReview.bank_transaction_id == BankTransactionRaw.id)  # type: ignore[arg-type]
        .where(RentalPaymentReview.tenant_id == tx.tenant_id, RentalPaymentReview.kind == "bank_in_unknown",
               RentalPaymentReview.status == "dismissed", BankTransactionRaw.id != tx.id)
    )).all():
        if pattern and pattern_of(text) == pattern:
            return True
    return False


def source_of(text: str) -> str:
    """Which kind of payment a line would be, for one a person assigns."""
    if _BOOKING_COM.search(text):
        return SOURCE_BOOKING_PAYOUT
    return SOURCE_AIRBNB_PAYOUT if _AIRBNB.search(text) else SOURCE_EFT


async def run(session: AsyncSession, tenant: Tenant, today: date, docs_from: Optional[date]) -> Report:
    """Go through the lines no payment stands behind yet, oldest first. Nothing
    before `docs_from` becomes a question. Does not commit."""
    report = Report()
    refunds = await _open_payments(session, tenant.id, SOURCE_REFUND)
    rows = (await session.exec(
        select(BankTransactionRaw).where(
            BankTransactionRaw.tenant_id == tenant.id, BankTransactionRaw.line_key != None,  # noqa: E711
            BankTransactionRaw.status == "pending")
        .order_by(BankTransactionRaw.date, BankTransactionRaw.id)
    )).all()
    for tx in rows:
        flag = docs_from is not None and tx.date >= docs_from
        number = _TRANSFER.search(tx.counterparty)
        if tx.amount < 0:
            refund = _nearest(tx, [p for p in refunds if Decimal(p.amount_gross) == tx.amount
                                   and p.bank_transaction_id is None
                                   and abs((tx.date - p.paid_on).days) <= TRANSFER_DAYS])
            if refund is not None:
                prove(session, refund, tx)
                report.matched.append(await _match(session, tx, refund))
            continue
        source = source_of(tx.counterparty)
        if number:
            payment = await _transfer(session, tx, number.group(1))
        elif source != SOURCE_EFT:
            payment = await _payout(session, tx, source)
        else:
            payment = await _guest_transfer(session, tx, docs_from)
        if payment is not None and payment.bank_transaction_id == tx.id:
            await rp.settle_review(session, tenant.id, f"bank_line:{tx.id}", "Solved by a later document")
            report.matched.append(await _match(session, tx, payment))
            continue
        if payment is not None:
            continue  # asked about it
        line = Match(tx.id, tx.date, tx.amount, tx.counterparty)
        if number:
            report.unsolved.append(line)
            if flag:
                await rp.add_review(
                    session, tenant_id=tenant.id, dedupe_key=f"bank_line:{tx.id}", bank_transaction_id=tx.id,
                    origin="bank", kind="transfer_unsolved",
                    message=(f"Transfer {number.group(1)} of {tx.date:%d %b %Y}, {tx.amount:,.2f}: the open card "
                             "payments do not explain it, or more than one combination does. "
                             "A card payment may not be recorded yet."),
                )
            continue
        if source == SOURCE_BOOKING_PAYOUT or await _known_elsewhere(session, tx):
            # The platform's statement explains the first, and its absence is
            # already on the list of documents.
            continue
        report.unknown.append(line)
        if flag:
            await rp.add_review(
                session, tenant_id=tenant.id, dedupe_key=f"bank_line:{tx.id}", bank_transaction_id=tx.id,
                origin="bank", kind="bank_in_unknown",
                message=f"{tx.amount:,.2f} came in on {tx.date:%d %b %Y}: {tx.counterparty}",
                proposed_value=tx.amount,
            )
    await _missing_payouts(session, tenant, today, docs_from)
    await session.flush()
    return report


async def _match(session: AsyncSession, tx: BankTransactionRaw, payment: RentalPayment) -> Match:
    bookings = await _bookings_of(session, payment.id)
    label = SOURCE_LABELS.get(payment.source, payment.source)
    if payment.source == SOURCE_NB_TRANSFER:
        label = f"{label} {payment.external_id}"
    return Match(tx.id, tx.date, tx.amount, label, bookings)


#: Two statements that follow each other leave out the days the bank was shut.
SPAN_GAP_DAYS = 3


async def covered_spans(session: AsyncSession, tenant_id: int) -> list[tuple[date, date]]:
    """From when to when the bank documents read so far reach, those that follow
    each other joined. Every form shows the money that came in."""
    spans: list[tuple[date, date]] = []
    for start, end in sorted((r.period_start, r.period_end) for r in await _bank_reads(session, tenant_id)
                             if r.period_start and r.period_end):
        if spans and start <= spans[-1][1] + timedelta(days=1 + SPAN_GAP_DAYS):
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans


async def _missing_payouts(session: AsyncSession, tenant: Tenant, today: date, docs_from: Optional[date]) -> None:
    """A payout the platform reports, on a day a bank document covers, and no line."""
    if docs_from is None:
        return
    spans = await covered_spans(session, tenant.id)
    for source in (SOURCE_BOOKING_PAYOUT, SOURCE_AIRBNB_PAYOUT):
        for payment in await _open_payments(session, tenant.id, source):
            until = payment.paid_on + timedelta(days=PAYOUT_MISSING_DAYS)
            if (payment.state == STATE_BANK_CONFIRMED or payment.paid_on < docs_from or until > today
                    or not any(s <= payment.paid_on and e >= until for s, e in spans)):
                continue
            bookings = await _bookings_of(session, payment.id)
            await rp.add_review(
                session, tenant_id=tenant.id, dedupe_key=f"payout_missing:{payment.id}", payment_id=payment.id,
                booking_id=bookings[0] if len(bookings) == 1 else None, origin="bank", kind="payout_missing",
                message=(f"{SOURCE_LABELS[source]} of {payment.paid_on:%d %b %Y}, {rp.net_of(payment):,.2f}, "
                         f"is not on the bank account up to {until:%d %b %Y}."),
            )


async def assign(session: AsyncSession, tx: BankTransactionRaw, booking: Booking, user_id: int) -> RentalPayment:
    """A person says which stay a line belongs to: the payment is the line."""
    source = source_of(tx.counterparty)
    payment = RentalPayment(
        tenant_id=tx.tenant_id, source=source, external_id=f"bank-{tx.id}", paid_on=tx.date,
        amount_gross=tx.amount, amount_net=tx.amount, fee=ZERO if source == SOURCE_EFT else None,
        currency=tx.currency, origin="bank", state=STATE_ANNOUNCED, created_by_user_id=user_id,
        note=tx.counterparty,
    )
    session.add(payment)
    await session.flush()
    prove(session, payment, tx)
    payment.bank_confirmed_by_user_id = user_id
    await rp.attach_by_hand(session, payment, booking)
    return payment


async def use_bank_amount(session: AsyncSession, payment: RentalPayment, tx: BankTransactionRaw) -> None:
    """Amount and day of the bank, because a person asked for it."""
    payment.amount_gross = Decimal(tx.amount) + Decimal(payment.fee or 0)
    payment.amount_net = tx.amount
    payment.paid_on = tx.date
    rows = (await session.exec(
        select(RentalPaymentAllocation).where(RentalPaymentAllocation.payment_id == payment.id)
    )).all()
    if len(rows) == 1:
        rows[0].amount = payment.amount_gross
        session.add(rows[0])
    prove(session, payment, tx)
