"""What a document for the rentals' books says, read from its text (RENT-FIN-5).

`recognise(data)` takes the bytes of one file and returns a `Reading`, or None
when the file is not one of ours. Pure: no database, no file name, no model.

── Two rules ────────────────────────────────────────────────────────────────

**The content decides, never the file name.** The platform calls every month's
archive the same, and a browser adds " (1)".

**A reading proves itself or says that it could not.** Every format prints a
number twice: a payout statement its total, an invoice its lines and the amount
due, a bank statement the balance after each line. A reading whose numbers do
not add up comes back with `ok=False` and a reason a person can act on, and
nothing of it reaches the books. That is why fixed patterns are enough here and
a language model would be the wrong tool.

── The formats ──────────────────────────────────────────────────────────────

Measured on real files on 2027-01-01, English and German:

    bk_payout       Booking.com payout statement. Five amounts per stay, or
                    ONE: then nothing was deducted and the commission comes as
                    an invoice to be paid.
    bk_commission   Booking.com commission invoice
    airbnb_report   Airbnb earnings report of one month, all listings of the
                    account (private ones too: only what was paid to the
                    company's own account counts, see `to_accounts`)
    airbnb_fees     Airbnb service fee invoices, credit notes included
    bank_statement  four shapes of the same thing: the monthly statement, the
                    3/6 month statement, the spreadsheet export and the
                    "Transactions" list, which holds money in only
    proforma        the channel manager's pro forma invoice for a guest
    paybridge_inv   the card processor's monthly invoice: the fee of every card
                    payment and the charge of every transfer, by their numbers

⚠️ The payout ID printed on a statement is NOT a key: two payouts of one month
carried the same one. A payout is its day and its sum.
"""
from __future__ import annotations

import io
import logging
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

KIND_PAYOUT = "bk_payout"
KIND_COMMISSION = "bk_commission"
KIND_AIRBNB_REPORT = "airbnb_report"
KIND_AIRBNB_FEES = "airbnb_fees"
KIND_BANK = "bank_statement"
KIND_PROFORMA = "proforma"
KIND_CARD_FEES = "paybridge_inv"
#: A protected file nobody could open: recognised as nothing, but not "unknown".
KIND_LOCKED = "locked"

#: The shapes of a bank document (`Reading.form`).
BANK_MONTHLY = "monthly"
BANK_MULTI = "multi_month"
BANK_EXPORT = "export"
BANK_LIST = "list"

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
#: Sums of rounded lines may be a cent off the rounded total.
SUM_SLACK = Decimal("0.02")

MAX_PAGES = 60
MAX_SHEET_ROWS = 20_000
#: Unpacked. A spreadsheet is an archive, and a small one can unfold to anything.
MAX_SHEET_BYTES = 100 * 1024 * 1024


@dataclass
class Stay:
    """One reservation on a payout statement."""
    ref: str
    check_in: date
    check_out: date
    paid_on: date
    gross: Decimal
    #: What the platform kept. None: nothing was deducted, see the module text.
    fee: Optional[Decimal]
    net: Decimal
    payout_id: str
    commission: Optional[Decimal] = None


@dataclass
class Fee:
    """The service fee of one reservation, credit notes already netted."""
    ref: str
    amount: Decimal


@dataclass
class Charge:
    """One line of the card processor's invoice."""
    ref: str                  # the card payment's or the transfer's number
    day: date
    amount: Decimal           # with VAT


@dataclass
class BankLine:
    day: date
    amount: Decimal           # negative: money out
    balance: Decimal          # after this line
    text: str


@dataclass
class Reading:
    kind: str
    ok: bool = True
    reason: Optional[str] = None
    form: Optional[str] = None
    number: Optional[str] = None
    #: The platform's number of the listed property.
    property_ref: Optional[str] = None
    #: Digits only, leading zeros dropped.
    account: Optional[str] = None
    account_tail: Optional[str] = None
    issued_on: Optional[date] = None
    due_on: Optional[date] = None
    period_start: Optional[date] = None
    period_end: Optional[date] = None
    currency: Optional[str] = None
    total: Optional[Decimal] = None
    gross: Optional[Decimal] = None
    fee: Optional[Decimal] = None
    #: Commission invoice: the commission alone, and the tax line.
    commission: Optional[Decimal] = None
    vat: Optional[Decimal] = None
    stays: list[Stay] = field(default_factory=list)
    fees: list[Fee] = field(default_factory=list)
    lines: list[BankLine] = field(default_factory=list)
    cards: list[Charge] = field(default_factory=list)
    transfers: list[Charge] = field(default_factory=list)
    customer: Optional[str] = None
    #: Commission invoice: True when the document says the platform keeps the
    #: amount from the payout, so there is nothing to pay.
    netted: Optional[bool] = None
    #: Pro forma
    guest: Optional[str] = None
    unit: Optional[str] = None
    check_in: Optional[date] = None
    check_out: Optional[date] = None
    paid: Optional[Decimal] = None

    def facts(self) -> dict[str, Any]:
        """JSON-safe, without the bank lines (they have a table of their own)."""
        raw = asdict(self)
        raw.pop("lines")
        raw["line_count"] = len(self.lines)
        return {k: v for k, v in _plain(raw).items() if v not in (None, [], "")}


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


# ── Numbers and dates ──────────────────────────────────────────────────────

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "mär": 3, "mrz": 3, "apr": 4, "may": 5, "mai": 5,
    "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "okt": 10, "nov": 11,
    "dec": 12, "dez": 12,
}

#: "17 Jun 2026", "4. Mai 2026", "1. Dezember 2026"
_DAY = r"\d{1,2}\.? [^\W\d_]+\.? \d{4}"


def amount(raw: str) -> Decimal:
    """`1,234.50`, `12.345,60`, `+12 345,60`, `-R 1,234.50`, `1,500.00-`.

    The decimal mark is the last `.` or `,` followed by one or two digits at the
    end; everything else between the digits is grouping."""
    text = re.sub(r"[\s\u00a0\u202f]", "", raw)
    negative = "-" in text or "−" in text
    digits = re.sub(r"[^\d.,]", "", text).strip(".,")
    match = re.search(r"[.,](\d{1,2})$", digits)
    if match:
        whole, cents = digits[: match.start()], match.group(1)
    else:
        whole, cents = digits, "0"
    whole = re.sub(r"[.,]", "", whole) or "0"
    value = Decimal(f"{whole}.{cents}").quantize(CENT)
    return -value if negative else value


def day_of(raw: str) -> date:
    """A printed day with a month's name, English or German, 2 or 4 digit year."""
    match = re.match(r"\s*(\d{1,2})\.?[\s/]+([^\W\d_]{3})[^\W\d_]*\.?[\s/]+(\d{2,4})", raw)
    if not match:
        raise ValueError(f"not a day: {raw!r}")
    month = _MONTHS.get(match.group(2).lower())
    if month is None:
        raise ValueError(f"not a month: {raw!r}")
    year = int(match.group(3))
    return date(year + 2000 if year < 100 else year, month, int(match.group(1)))


def _slash_day(raw: str) -> date:
    d, m, y = raw.split("/")
    return date(int(y), int(m), int(d))


def account_digits(raw: Optional[str]) -> str:
    return re.sub(r"\D", "", raw or "").lstrip("0")


def same_account(a: Optional[str], b: Optional[str]) -> bool:
    """One account in two spellings. Banks print it with leading zeros, in
    groups, or with zeros appended, so apart from those the two must be equal."""
    x, y = sorted((account_digits(a), account_digits(b)), key=len)
    return len(x) >= 7 and y.startswith(x) and set(y[len(x):]) <= {"0"}


def _flat(text: str) -> str:
    return re.sub(r"[\s\u00a0\u202f]+", " ", text)


def _bad(reading: Reading, reason: str) -> Reading:
    reading.ok, reading.reason = False, reason
    return reading


def _close(a: Decimal, b: Decimal, slack: Decimal = SUM_SLACK) -> bool:
    return abs(a - b) <= slack


# ── Platform payout statement ──────────────────────────────────────────────

_PAYOUT_TITLE = re.compile(r"(?:Payout summary for|Auszahlungsübersicht für) ([^\W\d_]{3,}) (\d{4})", re.I)
_PAYOUT_ROW = re.compile(
    rf"(\d{{10}}) \S+ ({_DAY}) ({_DAY}) ({_DAY}) (.*?) ([A-Za-z0-9]{{16}}) ([A-Z]{{3}}) "
    r"((?:-?\d[\d.,]*(?: |$)){1,5})"
)
_PAYOUT_TOTAL = re.compile(r"[A-Z]{3} ([\d.,]+)")
_ACCOMMODATION = re.compile(r"(?:Accommodation number|Unterkunftsnummer):? ?(\d{6,10})")


def _read_payout(text: str) -> Optional[Reading]:
    flat = _flat(text)
    title = _PAYOUT_TITLE.search(flat)
    if not title:
        return None
    reading = Reading(KIND_PAYOUT)
    prop = _ACCOMMODATION.search(flat)
    reading.property_ref = prop.group(1) if prop else None
    month = _MONTHS.get(title.group(1)[:3].lower())
    if month is None or not reading.property_ref:
        return _bad(reading, "The month or the accommodation number could not be read.")
    reading.period_start = date(int(title.group(2)), month, 1)
    for row in _PAYOUT_ROW.finditer(flat):
        ref, arrive, leave, paid, _guest, payout_id, currency, numbers = row.groups()
        parts = [amount(n) for n in numbers.split()]
        if len(parts) == 1:
            stay = Stay(ref, day_of(arrive), day_of(leave), day_of(paid), parts[0], None, parts[0], payout_id)
        elif len(parts) == 5:
            gross, net = parts[0], parts[-1]
            kept = -sum(parts[1:4], ZERO)
            if not _close(gross - kept, net):
                return _bad(reading, f"The amounts of reservation {ref} do not add up.")
            stay = Stay(ref, day_of(arrive), day_of(leave), day_of(paid), gross, gross - net, net,
                        payout_id, commission=-parts[1])
        else:
            return _bad(reading, f"Reservation {ref} has {len(parts)} amounts, expected one or five.")
        reading.currency = currency
        reading.stays.append(stay)
    totals = _PAYOUT_TOTAL.findall(flat)
    if not reading.stays or not totals:
        return _bad(reading, "No payout was found on the statement.")
    reading.total = amount(totals[-1])
    reading.gross = sum((s.gross for s in reading.stays), ZERO)
    if any(s.fee is not None for s in reading.stays):
        reading.fee = sum((s.fee or ZERO for s in reading.stays), ZERO)
    if not _close(sum((s.net for s in reading.stays), ZERO), reading.total):
        return _bad(reading, "The stays do not add up to the total payout.")
    return reading


# ── Platform commission invoice ────────────────────────────────────────────

_INV_NO = re.compile(r"(?:Invoice number|Rechnungsnummer): ?(\d{6,})")
_INV_DATE = re.compile(r"(?<![^\W\d_])(?:Date|Datum): ?(\d\d/\d\d/\d{4})")
_INV_PERIOD = re.compile(r"(?:Period|Zeitraum): ?(\d\d/\d\d/\d{4}) - (\d\d/\d\d/\d{4})")
_INV_TOTAL = re.compile(r"(?:Total amount due|Fälliger Gesamtbetrag) ([A-Z]{3}) ([\d.,]+)")
_INV_DUE = re.compile(r"(?:Payment due: ([^\W\d_]+) (\d{1,2}), (\d{4})|Zahlung fällig: (\d{1,2}\. [^\W\d_]+ \d{4}))")
_INV_NETTED = re.compile(r"netted from your payout|Auszahlung abgezogen", re.I)
_INV_AMOUNTS = re.compile(r"[A-Z]{3} (\d[\d.,]*)")


def _read_commission(text: str) -> Optional[Reading]:
    flat = _flat(text)
    number, total = _INV_NO.search(flat), _INV_TOTAL.search(flat)
    if not number or not total or not _ACCOMMODATION.search(flat):
        return None
    reading = Reading(KIND_COMMISSION, number=number.group(1))
    reading.property_ref = _ACCOMMODATION.search(flat).group(1)  # type: ignore[union-attr]
    issued, period, due = _INV_DATE.search(flat), _INV_PERIOD.search(flat), _INV_DUE.search(flat)
    if not issued or not period:
        return _bad(reading, "The invoice date or its period could not be read.")
    reading.issued_on = _slash_day(issued.group(1))
    reading.period_start, reading.period_end = _slash_day(period.group(1)), _slash_day(period.group(2))
    reading.currency, reading.total = total.group(1), amount(total.group(2))
    if due:
        reading.due_on = day_of(due.group(4) or f"{due.group(2)} {due.group(1)} {due.group(3)}")
    reading.netted = bool(_INV_NETTED.search(flat))
    # Between the period and the total: room sales, then the lines that make up
    # the total (commission, payment fee, VAT). "15% VAT on 931.95 ZAR" has the
    # currency behind the number, so its base is not among them.
    block = flat[period.end(): total.start()]
    printed = [amount(a) for a in _INV_AMOUNTS.findall(block)]
    if len(printed) < 2 or not _close(sum(printed[1:], ZERO), reading.total):
        return _bad(reading, "The lines of the invoice do not add up to the amount due.")
    reading.gross, reading.commission = printed[0], printed[1]
    reading.vat = printed[-1] if len(printed) > 2 else ZERO
    return reading


# ── Airbnb ─────────────────────────────────────────────────────────────────

_ABNB_FEE = re.compile(
    r"(AIUC-\d+-[A-Z]{2}- ?\d+(?:- ?CN-\d+)?) (\d{4}-\d\d-\d\d) (HM[A-Z0-9]{8}) "
    r"(Invoice|Credit Note|Rechnung|Gutschrift) (\d{4}-\d\d-\d\d) "
    r"(-?\D{0,4}[\d.,]+) ([A-Z]{3}) (-?\D{0,4}[\d.,]+) [A-Z]{3} (-?\D{0,4}[\d.,]+) [A-Z]{3}"
)


def _read_airbnb_fees(text: str) -> Optional[Reading]:
    flat = _flat(text)
    printed = flat.count("AIUC-")
    if not printed:
        return None
    reading = Reading(KIND_AIRBNB_FEES)
    rows = list(_ABNB_FEE.finditer(flat))
    if len(rows) != printed:
        return _bad(reading, f"Only {len(rows)} of {printed} invoices on the file could be read.")
    per_ref: dict[str, Decimal] = defaultdict(lambda: ZERO)
    served: list[date] = []
    for row in rows:
        base, vat, total = amount(row.group(6)), amount(row.group(8)), amount(row.group(9))
        if not _close(base + vat, total, CENT):
            return _bad(reading, f"The amounts of invoice {row.group(1)} do not add up.")
        per_ref[row.group(3)] += total
        reading.currency = row.group(7)
        served.append(date.fromisoformat(row.group(5)))
    reading.fees = [Fee(ref, value) for ref, value in sorted(per_ref.items())]
    reading.total = sum(per_ref.values(), ZERO)
    # The check-in day of each line; the file is one month's.
    reading.period_start, reading.period_end = min(served), max(served)
    return reading


_ABNB_REPORT = re.compile(r"Aufstellung von Einkünften|Earnings (?:report|statement)", re.I)
_ABNB_PERIOD = re.compile(rf"({_DAY}|[^\W\d_]+ \d{{1,2}}, \d{{4}}) [–-] ({_DAY}|[^\W\d_]+ \d{{1,2}}, \d{{4}})")
#: The report of one month from the list has the month as its title instead.
_ABNB_MONTH = re.compile(r"^\s*([^\W\d_]{3,}) (\d{4}) (?:Aufstellung von Einkünften|Earnings (?:report|statement))", re.I)
_ABNB_SUMMARY = re.compile(
    r"(?:Gesamtbetrag|Total) ?\(([A-Z]{3})\) (?:Einkünfte|Earnings) "
    r"((?:-?[^\s\d-]{0,3} ?[\d.,]+ ?[^\d\s-]{0,3}(?: [A-Z]{3})? ?){5})"
)
#: An amount, with the sign and symbol on either side: `-1.234,50 R ZAR`, `R 1,234.50 ZAR`.
_ABNB_AMOUNT = re.compile(r"-?\D{0,3}?\d[\d.,]*[.,]\d\d")
#: "Company Ltd, Checking 1234 (ZAR) 12.345,60": the account an amount went to.
_ABNB_ACCOUNT = re.compile(r"(\d{4}) \(([A-Z]{3})\) (-?[^\s\d-]{0,3} ?[\d.,]+)")


def _english_or_german_day(raw: str) -> date:
    match = re.match(r"([^\W\d_]+) (\d{1,2}), (\d{4})", raw)
    return day_of(f"{match.group(2)} {match.group(1)} {match.group(3)}" if match else raw)


def _read_airbnb_report(text: str) -> Optional[Reading]:
    flat = _flat(text)
    if not _ABNB_REPORT.search(flat) or "irbnb" not in flat:
        return None
    reading = Reading(KIND_AIRBNB_REPORT)
    month, period, summary = _ABNB_MONTH.search(flat), _ABNB_PERIOD.search(flat), _ABNB_SUMMARY.search(flat)
    if not (month or period) or not summary:
        return _bad(reading, "The month or the summary of the report could not be read.")
    if month:
        reading.period_start = day_of(f"1 {month.group(1)} {month.group(2)}")
        following = (reading.period_start + timedelta(days=31)).replace(day=1)
        reading.period_end = following - timedelta(days=1)
    else:
        reading.period_start = _english_or_german_day(period.group(1))
        reading.period_end = _english_or_german_day(period.group(2))
    reading.currency = summary.group(1)
    numbers = [amount(a) for a in _ABNB_AMOUNT.findall(summary.group(2))]
    if len(numbers) != 5 or not _close(sum(numbers[:4], ZERO), numbers[4]):
        return _bad(reading, "The summary of the report does not add up.")
    reading.gross, reading.fee, reading.total = numbers[0], -numbers[2], numbers[4]
    for tail, currency, value in _ABNB_ACCOUNT.findall(flat):
        if currency == reading.currency and amount(value) == reading.total:
            reading.account_tail = tail
    if reading.account_tail is None:
        return _bad(reading, "The report does not show one account that got the whole amount.")
    return reading


# ── Pro forma ──────────────────────────────────────────────────────────────

_PRO_TITLE = re.compile(r"PRO ?FORMA INVOICE", re.I)
_PRO_STAY = re.compile(r"([^\n/]+?) / (\d{1,2} \w{3} \d{2}) - (\d{1,2} \w{3} \d{2}) \(BkID (\d+)\)\s*\n([^\n]*)\n([^\n:]*)")
_PRO_TOTAL = re.compile(r"(?<!\w)Total\s*\n[^\d\n]{0,4}([\d.,]+)")
_PRO_PAID = re.compile(r"Payments? Made\s*\n(.*?)\nBalance Due", re.I | re.S)
_PRO_PAYMENT = re.compile(r"\([^\d\n]{0,4}([\d.,]+)\)")
_PRO_BALANCE = re.compile(r"Balance Due\s*\n[^\d\n]{0,4}([\d.,]+)")
_PRO_NUMBER = re.compile(r"Invoice For\s*\n(\d+)\s*\n(\d{1,2}/\w{3}/\d{4})")
_PRO_ACCOUNT = re.compile(r"A/C No:\s*([\d ]{6,})")


def _read_proforma(text: str) -> Optional[Reading]:
    # The channel manager bills US with the same title. Only a guest's names a
    # booking.
    if not _PRO_TITLE.search(text) or "(BkID" not in text:
        return None
    reading = Reading(KIND_PROFORMA)
    stays, total = _PRO_STAY.findall(text), _PRO_TOTAL.search(text)
    if len(stays) != 1 or not total:
        return _bad(reading, "The stay or the total of the pro forma could not be read.")
    guest, arrive, leave, _bkid, _detail, unit = stays[0]
    reading.guest, reading.unit = guest.strip(), unit.strip() or None
    reading.check_in, reading.check_out = day_of(arrive), day_of(leave)
    reading.total = amount(total.group(1))
    number, paid, account = _PRO_NUMBER.search(text), _PRO_PAID.search(text), _PRO_ACCOUNT.search(text)
    if number:
        reading.number, reading.issued_on = number.group(1), day_of(number.group(2))
    reading.paid = sum((amount(p) for p in _PRO_PAYMENT.findall(paid.group(1))), ZERO) if paid else ZERO
    balance = _PRO_BALANCE.search(text)
    if not balance or not _close(reading.total - reading.paid, amount(balance.group(1)), CENT):
        return _bad(reading, "The total, the payments and the balance of the pro forma do not add up.")
    if account:
        reading.account = account_digits(account.group(1))
    return reading


# ── Card processor ─────────────────────────────────────────────────────────

_CARD_NUMBER = re.compile(r"Invoice No:\s*\nPB-(\d+)\s*\n")
_CARD_ISSUED = re.compile(r"Invoice Date:\s*\n(\d{4}-\d\d-\d\d)\s*\n")
_CARD_CUSTOMER = re.compile(r"Customer:\s*\n([^\n]+)\n")
_CARD_SUM = r"[^\d\n-]{0,4}(-?[\d ,]+\.\d\d)\s*\n"
_CARD_ROW = re.compile(rf"(\d{{4}}-\d\d-\d\d)\s*\n([^\n]+?) - (\w+)\s*\n{_CARD_SUM}{_CARD_SUM}{_CARD_SUM}")
_CARD_TOTALS = re.compile(rf"{_CARD_SUM}{_CARD_SUM}{_CARD_SUM}\s*$")


def _read_card_fees(text: str) -> Optional[Reading]:
    number = _CARD_NUMBER.search(text)
    if not number:
        return None
    reading = Reading(KIND_CARD_FEES, number=number.group(1))
    issued, customer, sums = _CARD_ISSUED.search(text), _CARD_CUSTOMER.search(text), _CARD_TOTALS.search(text)
    if not issued or not sums:
        return _bad(reading, "The invoice date or its totals could not be read.")
    reading.issued_on = date.fromisoformat(issued.group(1))
    reading.period_start, reading.period_end = reading.issued_on.replace(day=1), reading.issued_on
    reading.customer = customer.group(1).strip() if customer else None
    reading.gross, reading.vat, reading.total = (amount(sums.group(n)) for n in (1, 2, 3))
    added = ZERO
    for day, label, ref, base, vat, total in _CARD_ROW.findall(text):
        # VAT is rounded per line, the line's total is what it adds up to.
        if not _close(amount(base) + amount(vat), amount(total)):
            return _bad(reading, f"The amounts of the line for {ref} do not add up.")
        charge = Charge(ref, date.fromisoformat(day), amount(total))
        added += charge.amount
        if "card" in label.lower():
            reading.cards.append(charge)
        elif "bank" in label.lower():
            reading.transfers.append(charge)
    if not reading.cards and not reading.transfers:
        return _bad(reading, "No card payment was found on the invoice.")
    if not _close(added, reading.total) or not _close(reading.gross + reading.vat, reading.total):
        return _bad(reading, "The lines of the invoice do not add up to its total.")
    return reading


# ── Bank ───────────────────────────────────────────────────────────────────

_MONEY = r"[\d,]+\.\d\d"
_MULTI_TITLE = re.compile(r"(\d+) month statement\s*\nFrom: (\d\d \w{3} \d\d)\s*\nTo: (\d\d \w{3} \d\d)")
_MULTI_ROW = re.compile(rf"(\d\d \w{{3}} \d\d)\n([^\n]+)\n([^\n]+)\n(- ?)?({_MONEY})\n(- ?)?({_MONEY})(?=\n)")
_MULTI_ACCOUNT = re.compile(r"Account number:\s*([\d ]+)")
_MULTI_OPENING = re.compile(r"OPENING BALANCE\n(- ?)?([\d,.]+)")
_MULTI_OUT = re.compile(rf"\nPayments\n-? ?[^\d\n]*({_MONEY})")
_MULTI_IN = re.compile(rf"\nDeposits\n[^\d\n]*({_MONEY})")

_MONTH_TITLE = re.compile(r"Statement from (\d{1,2} [^\W\d_]+ \d{4}) to (\d{1,2} [^\W\d_]+ \d{4})")
_MONTH_ROW = re.compile(
    rf"\n([^\n]+)\n(?:(?:##?|{_MONEY})\n)?({_MONEY})(-?)\n(\d\d) (\d\d)\n({_MONEY})(-?)\n([^\n]+)"
)
_MONTH_NUMBER = re.compile(r"Statement / Invoice No\. ?(\d+)")
_MONTH_ACCOUNT = re.compile(r"Account Number\n([\d ]+)")
_MONTH_OPENING = re.compile(rf"BALANCE BROUGHT FORWARD\n\d\d \d\d\n({_MONEY})(-?)")

_LIST_TITLE = re.compile(r"\nTransactions\s*\n")
_LIST_RANGE = re.compile(
    r"Transaction date range:\s*\n(?:[^\W\d_]+, )?(\d{1,2} [^\W\d_]+ \d{4}) - (?:[^\W\d_]+, )?(\d{1,2} [^\W\d_]+ \d{4})"
)
_LIST_ACCOUNT = re.compile(r"\nAccount:\s*\n[^\d\n]*(\d{6,})")
#: A long description is cut with "..." or wraps over several lines.
_LIST_ROW = re.compile(
    r"(\d\d \w{3} \d{4})\n((?:(?![+-][\d ]+[.,]\d\d\n|\d\d \w{3} \d{4}\n)[^\n]+\n){1,8})"
    r"([+-][\d ]+[.,]\d\d)\n(-?[\d ]+[.,]\d\d)(?=\n)"
)
_LIST_DAY = re.compile(r"\n\d\d \w{3} \d{4}(?=\n)")


def _signed(minus: Optional[str], raw: str) -> Decimal:
    return -amount(raw) if minus else amount(raw)


def gaps(lines: Iterable[BankLine], opening: Optional[Decimal] = None) -> list[tuple[date, Decimal]]:
    """Where balance + amount is not the next balance, oldest line first: the
    day, and how much is missing (negative: money out that is not listed)."""
    found, balance = [], opening
    for line in lines:
        if balance is not None and balance + line.amount != line.balance:
            found.append((line.day, line.balance - line.amount - balance))
        balance = line.balance
    return found


def _oldest_first(lines: list[BankLine], opening: Optional[Decimal]) -> list[BankLine]:
    """Some exports print the newest line first, some the oldest. The chain of
    balances says which, the day does not (several lines share one)."""
    back = list(reversed(lines))
    return lines if len(gaps(lines, opening)) <= len(gaps(back, opening)) else back


def _proven_chain(reading: Reading, opening: Optional[Decimal]) -> Reading:
    reading.lines = _oldest_first(reading.lines, opening)
    if not reading.lines:
        return _bad(reading, "No transactions were found on the statement.")
    broken = gaps(reading.lines, opening)
    if broken:
        return _bad(reading, f"The running balance does not add up on {broken[0][0]:%d %b %Y}.")
    return reading


def _read_multi_month(text: str) -> Optional[Reading]:
    title = _MULTI_TITLE.search(text)
    if not title:
        return None
    account = _MULTI_ACCOUNT.search(text)
    reading = Reading(KIND_BANK, form=BANK_MULTI, period_start=day_of(title.group(2)),
                      period_end=day_of(title.group(3)),
                      account=account_digits(account.group(1)) if account else None)
    for day, first, second, out, value, below, balance in _MULTI_ROW.findall(text):
        reading.lines.append(BankLine(day_of(day), _signed(out, value), _signed(below, balance),
                                      f"{first.strip()} {second.strip()}"))
    opening, paid, got = _MULTI_OPENING.search(text), _MULTI_OUT.search(text), _MULTI_IN.search(text)
    if not opening or not paid or not got:
        return _bad(reading, "The opening balance or the totals of the statement could not be read.")
    if (-sum((l.amount for l in reading.lines if l.amount < 0), ZERO) != amount(paid.group(1))
            or sum((l.amount for l in reading.lines if l.amount > 0), ZERO) != amount(got.group(1))):
        return _bad(reading, "The transactions do not add up to the totals printed on the statement.")
    return _proven_chain(reading, _signed(opening.group(1), opening.group(2)))


def _read_monthly(text: str) -> Optional[Reading]:
    title = _MONTH_TITLE.search(text)
    opening = _MONTH_OPENING.search(text)
    if not title or not opening:
        return None
    start, end = day_of(title.group(1)), day_of(title.group(2))
    number, account = _MONTH_NUMBER.search(text), _MONTH_ACCOUNT.search(text)
    reading = Reading(KIND_BANK, form=BANK_MONTHLY, period_start=start, period_end=end, issued_on=end,
                      number=number.group(1) if number else None,
                      account=account_digits(account.group(1)) if account else None)
    for first, value, out, month, day, balance, below, second in _MONTH_ROW.findall(text):
        # The line prints no year; a statement over New Year has both.
        year = start.year if int(month) >= start.month else end.year
        reading.lines.append(BankLine(date(year, int(month), int(day)), _signed(out, value),
                                      _signed(below, balance), f"{first.strip()} {second.strip()}"))
    return _proven_chain(reading, _signed(opening.group(2), opening.group(1)))


def _read_list(text: str) -> Optional[Reading]:
    plain = text.replace("\u00a0", " ").replace("\u202f", " ")
    span = _LIST_RANGE.search(plain)
    if not span or not _LIST_TITLE.search(plain):
        return None
    account = _LIST_ACCOUNT.search(plain)
    reading = Reading(KIND_BANK, form=BANK_LIST, period_start=day_of(span.group(1)),
                      period_end=day_of(span.group(2)),
                      account=account_digits(account.group(1)) if account else None)
    for day, label, value, balance in _LIST_ROW.findall(plain):
        reading.lines.append(BankLine(day_of(day), amount(value), amount(balance),
                                      _flat(label.replace("\n", "")).strip()))
    body = plain[span.end():]
    if not reading.lines or len(reading.lines) != len(_LIST_DAY.findall(body)):
        return _bad(reading, "Not every transaction on the list could be read.")
    # A list may leave lines out (that is what makes it a list), so its chain may
    # break and cannot say which way round it is: the days do, newest first when
    # they are all the same. What is missing shows in the ledger.
    if reading.lines[0].day >= reading.lines[-1].day:
        reading.lines.reverse()
    return reading


_EXPORT_HEAD = ["date", "description", "in", "out", "bank fees", "balance"]


def _read_export(data: bytes) -> Optional[Reading]:
    import zipfile

    from openpyxl import load_workbook

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as parts:
            if sum(i.file_size for i in parts.infolist()) > MAX_SHEET_BYTES:
                return None
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # not a workbook after all, or a broken one: not ours
        return None
    try:
        sheet = book.worksheets[0]
        rows = sheet.iter_rows(max_row=MAX_SHEET_ROWS, max_col=12, values_only=True)
        columns: Optional[list[int]] = None
        reading = Reading(KIND_BANK, form=BANK_EXPORT)
        for row in rows:
            if columns is None:
                head = [re.sub(r"\s*\(.*?\)", "", str(c or "")).strip().lower() for c in row]
                if all(h in head for h in _EXPORT_HEAD):
                    columns = [head.index(h) for h in _EXPORT_HEAD]
                continue
            day, label, got, out, fee, balance = (row[i] for i in columns)
            if day is None and balance is None:
                continue
            try:
                when = day.date() if isinstance(day, datetime) else (
                    day if isinstance(day, date) else date.fromisoformat(str(day)[:10]))
                moved = sum((_cell(v) for v in (got, out, fee)), ZERO)
                reading.lines.append(BankLine(when, moved.quantize(CENT), _cell(balance), str(label or "").strip()))
            except (ValueError, InvalidOperation):
                return _bad(reading, f"Row {len(reading.lines) + 2} of the spreadsheet could not be read.")
    finally:
        book.close()
    if columns is None:
        return None
    _proven_chain(reading, None)
    if reading.lines:
        reading.period_start, reading.period_end = reading.lines[0].day, reading.lines[-1].day
    # The export names no account in its head; the bank's own fee lines do.
    named = {account_digits(a) for line in reading.lines for a in re.findall(r"\bACC\s+(\d{7,})", line.text)}
    if len(named) == 1:
        reading.account = named.pop()
    return reading


def _cell(value: Any) -> Decimal:
    if value is None or value == "":
        return ZERO
    if isinstance(value, str):
        return amount(value)
    return Decimal(str(value)).quantize(CENT)


# ── The way in ─────────────────────────────────────────────────────────────

_PDF_READERS = (
    _read_payout, _read_commission, _read_airbnb_fees, _read_airbnb_report,
    _read_proforma, _read_card_fees, _read_multi_month, _read_monthly, _read_list,
)


def _pdf_text(data: bytes, passwords: Iterable[str]) -> Optional[str]:
    """The text, or None when the file is protected and no password opens it.
    The passwords never reach a log line."""
    import fitz  # PyMuPDF

    with fitz.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass and not any(doc.authenticate(p) for p in passwords if p):
            return None
        pages = [doc[i].get_text() for i in range(min(len(doc), MAX_PAGES))]
    return "\n" + "\n".join(pages) + "\n"


def recognise(data: bytes, passwords: Iterable[str] = ()) -> Optional[Reading]:
    """What this file is and says, or None when it is none of ours."""
    if data[:4] == b"PK\x03\x04":
        return _read_export(data)
    if b"%PDF" not in data[:1024]:
        return None
    try:
        text = _pdf_text(data, list(passwords))
    except Exception:  # a damaged PDF is an unknown file, not an error
        logger.warning("rental documents: a PDF could not be opened")
        return None
    if text is None:
        return Reading(KIND_LOCKED, ok=False, reason="The file is protected by a password.")
    for read in _PDF_READERS:
        try:
            reading = read(text)
        except (ValueError, InvalidOperation) as exc:
            # The title matched, a date or number inside did not.
            logger.warning("rental documents: %s failed: %s", read.__name__, type(exc).__name__)
            continue
        if reading is not None:
            return reading
    return None
