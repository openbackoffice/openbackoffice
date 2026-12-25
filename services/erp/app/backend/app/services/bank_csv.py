"""
Generic bank-statement CSV parser: Date / Description / Amount / Reference / Balance
columns, header names matched case-insensitively. Deliberately bank-agnostic — the operator
had no real the bank ZA sample at Session 3b's scope-sync, so exact column mapping
for that portal's export format is deferred to a future dedicated "Bank-Adapter" session
(see docs/ROADMAP-PRE-FINANCE.md).
"""
import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y")


@dataclass
class ParsedRow:
    date: Optional[date]
    counterparty: str
    memo: Optional[str]
    amount: Optional[Decimal]
    balance_after: Optional[Decimal]
    raw: dict = field(default_factory=dict)
    error: Optional[str] = None


def _decode(raw_bytes: bytes) -> str:
    # utf-8-sig transparently strips a BOM if present, and decodes plain UTF-8 fine
    # otherwise. Latin-1 never raises (every byte value is a valid Latin-1 code point),
    # so it's the deliberate last-resort fallback for older Windows-exported CSVs.
    for encoding in ("utf-8-sig", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin-1", errors="replace")


def _parse_date(value: str) -> Optional[date]:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _parse_decimal(value: str) -> Optional[Decimal]:
    value = (value or "").strip()
    if not value:
        return None
    cleaned = value.replace(",", "").replace("R", "").replace(" ", "")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def parse_bank_csv(raw_bytes: bytes) -> list[ParsedRow]:
    text = _decode(raw_bytes)
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames:
        reader.fieldnames = [(h or "").strip().lower() for h in reader.fieldnames]

    rows: list[ParsedRow] = []
    for raw_row in reader:
        if not any((v or "").strip() for v in raw_row.values()):
            continue  # skip blank lines

        parsed_date = _parse_date(raw_row.get("date", ""))
        amount = _parse_decimal(raw_row.get("amount", ""))
        balance = _parse_decimal(raw_row.get("balance", ""))
        description = (raw_row.get("description") or "").strip()
        reference = (raw_row.get("reference") or "").strip() or None

        error = None
        if parsed_date is None:
            error = "Could not parse date"
        elif amount is None:
            error = "Could not parse amount"
        elif not description:
            error = "Missing description"

        rows.append(ParsedRow(
            date=parsed_date, counterparty=description, memo=reference,
            amount=amount, balance_after=balance, raw=dict(raw_row), error=error,
        ))
    return rows
