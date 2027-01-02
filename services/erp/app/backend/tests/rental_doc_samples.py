"""Documents for the RENT-FIN-5 tests, rebuilt line by line after the real ones.

Every name, number and amount here is invented, and the year is 2033. What is
real is the LAYOUT: which line follows which, where a word is cut, how a
language writes a number. That is what the reader depends on, so a change here
is only right when a real document changed.
"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

D = Decimal
MONTHS = {
    "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
    "de": ["Jan.", "Feb.", "März", "Apr.", "Mai", "Juni", "Juli", "Aug.", "Sept.", "Okt.", "Nov.", "Dez."],
}
LONG = {
    "en": "January February March April May June July August September October November December".split(),
    "de": "Januar Februar März April Mai Juni Juli August September Oktober November Dezember".split(),
}


def pdf(*pages: str, password: str | None = None) -> bytes:
    """One text line of the PDF per line, in this order."""
    import fitz

    doc, font = fitz.open(), fitz.Font("helv")
    for text in pages:
        lines = text.strip("\n").split("\n")
        page = doc.new_page(width=900, height=40 + 12 * len(lines))
        writer = fitz.TextWriter(page.rect)
        for n, line in enumerate(lines):
            if line:
                writer.append((20, 20 + 12 * n), line, font=font, fontsize=9)
        writer.write_text(page)
    if password is None:
        return doc.tobytes()
    return doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)


def en(value: D) -> str:
    return f"{value:,.2f}"


def de(value: D) -> str:
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def day(d: date, lang: str = "en") -> str:
    dot = "." if lang == "de" else ""
    return f"{d.day}{dot} {MONTHS[lang][d.month - 1]} {d.year}"


# ── Platform ───────────────────────────────────────────────────────────────

def payout(prop: str, month: date, stays: list[tuple], lang: str = "en", total: D | None = None,
           currency: str = "ZAR") -> bytes:
    """`stays`: (ref, check_in, check_out, paid_on, payout_id, guest, amounts) —
    amounts is [gross, commission, payment fee, VAT, net] or [gross] alone."""
    title = {"en": "Payout summary for", "de": "Auszahlungsübersicht für"}[lang]
    label = {"en": "Accommodation number", "de": "Unterkunftsnummer"}[lang]
    word = {"en": "Reservation", "de": "Reservierung"}[lang]
    num = en
    rows = []
    for ref, a, b, paid, pid, guest, amounts in stays:
        # Each part of a day is a line of its own on a narrow column.
        split = [p for d in (a, b, paid) for p in day(d, lang).split(" ")] if len(amounts) == 5 \
            else [day(d, lang) for d in (a, b, paid)]
        rows += [word, ref, word, *split, *([guest] if guest else []), "Booking.com", "B.V.", pid, currency,
                 *[f"{x:.2f}" for x in amounts]]
    sums = [sum((s[6][i] for s in stays), D("0")) for i in range(len(stays[0][6]))]
    due = total if total is not None else sums[-1]
    return pdf("\n".join([
        "Listing of the company", "A Person", label, prop, "Booking.com B.V.", "1000 BP Amsterdam",
        f"{title} {LONG[lang][month.month - 1]} {month.year}", "Type", "Currency", "Gross", "amount", *rows,
        f"Totals ( {currency} )", *[f"{currency} {num(abs(s))}" for s in sums],
        "Total payout", f"{currency} {num(due)}", "1/1",
    ]))


def commission(prop: str, number: str, issued: date, month: date, last: date, sales: D, parts: list[D],
               lang: str = "en", netted: bool = True, total: D | None = None, currency: str = "ZAR") -> bytes:
    num = {"en": en, "de": de}[lang]
    due = total if total is not None else sum(parts, D("0"))
    words = {
        "en": ("Accommodation number:", "Invoice number:", "Date:", "Period:", "Room Sales", "Commission",
               "Reservations", "Payments service fee", "15% VAT on", "Total amount due"),
        "de": ("Unterkunftsnummer:", "Rechnungsnummer:", "Datum:", "Zeitraum:", "Zimmerverkäufe", "Kommission",
               "Buchungen", "Servicegebühr für Zahlungen", "15% MwSt. auf", "Fälliger Gesamtbetrag"),
    }[lang]
    pay_by = issued.replace(day=16)
    due_line = f"Payment due: {LONG['en'][pay_by.month - 1]} 16, {pay_by.year}" if lang == "en" \
        else f"Zahlung fällig: 16. {LONG['de'][pay_by.month - 1]} {pay_by.year}"
    note = {
        (True, "en"): "the amount of this invoice will be netted from your payout in accordance with",
        (True, "de"): "dass der Betrag dieser Rechnung von Ihrer Auszahlung abgezogen wird, gemäß",
        (False, "en"): "Please transfer the amount to the account below.",
        (False, "de"): "Bitte überweisen Sie den Betrag auf das Konto unten.",
    }[(netted, lang)]
    return pdf("\n".join([
        "1/2", "Company Pty Ltd", "VAT ZA: 1234567890", words[0], prop, words[1], number, words[2],
        f"{issued:%d/%m/%Y}", words[3], f"{month:%d/%m/%Y} - {last:%d/%m/%Y}", "INVOICE", words[4], words[5],
        words[6], f"{currency} {num(sales)}", f"{currency} {num(parts[0])}", words[7], f"{currency} {num(parts[1])}",
        f"{words[8]} {num(parts[0] + parts[1])}\u00a0{currency}", f"{currency} {num(parts[2])}",
        words[9], f"{currency} {num(due)}", due_line, note, "ACCOUNT: 00123456789",
    ]), "2/2\nOUR INVOICES ARE BASED ON DEPARTURE DATE")


# ── Airbnb ─────────────────────────────────────────────────────────────────

def airbnb_report(month: date, last: date, gross: D, fee: D, tail: str, lang: str = "de",
                  currency: str = "ZAR", total: D | None = None, month_title: bool = False) -> bytes:
    """`month_title`: the month's own report is headed "March 2033", the one over
    a range of days with both days."""
    net = total if total is not None else gross - fee
    if lang == "de":
        def m(v: D) -> str:
            return f"{de(v)}\u00a0R\u00a0{currency}"
        span = f"{month.day}. {LONG['de'][month.month - 1]} {month.year} – {last.day}. {LONG['de'][last.month - 1]} {last.year}"
        head = [span, "Aufstellung von Einkünften", "Airbnb-Steueridentifikationsnummer: 26-", "3051428",
                "Zusammenfassung", "Bruttoeinkünfte", "Anpassungen1", "Servicegebühren2", "Einbehaltene Steuer3",
                f"Gesamtbetrag ({currency})", "Einkünfte"]
    else:
        def m(v: D) -> str:
            return f"{'-' if v < 0 else ''}R\u00a0{en(abs(v))}\u00a0{currency}"
        span = f"{LONG['en'][month.month - 1]} {month.day}, {month.year} – {LONG['en'][last.month - 1]} {last.day}, {last.year}"
        head = [span, "Earnings report", "Airbnb tax identification number: 26-", "3051428", "Summary",
                "Gross earnings", "Adjustments1", "Service fees2", "Tax withheld3", f"Total ({currency})", "Earnings"]
    if month_title:
        head[0] = f"{LONG[lang][month.month - 1]} {month.year}"
    zero = D("0.00")
    return pdf("\n".join([
        *head, m(gross), m(zero), m(-fee), m(zero), m(net),
        "Private villa", *[m(zero)] * 5, "Unit One", m(gross), m(zero), m(-fee), m(zero), m(net),
        f"Company (Pty) Ltd, Checking {tail} ({currency})", m(net),
    ]), "PayPal: t••••e@example (EUR)\n0,00\u00a0€")


def airbnb_fees(rows: list[tuple], currency: str = "ZAR") -> bytes:
    """`rows`: (ref, check_in, base, vat, credit note?). Numbers wrap as on the original."""
    out = ["ADDRESS", "Dublin", "Airbnb Service Fee For Use of Online Platform", "TOTAL SERVICE FEE"]
    for n, (ref, arrive, base, vat, credit) in enumerate(rows):
        sign = "-" if credit else ""
        serial = f"AIUC-1700001{n:02d}-ZA-"
        out += [serial,
                f"20500{n:02d}" + ("-CN-1" if credit else ""), "2033-01-12", ref,
                "Credit Note" if credit else "Invoice", arrive.isoformat(),
                *[f"{sign}R\u00a0{en(v)}\u00a0{currency}" for v in (base, vat, base + vat)]]
    return pdf("\n".join(out))


# ── Pro forma ──────────────────────────────────────────────────────────────

def proforma(guest: str, arrive: date, leave: date, total: D, number: str = "3", account: str = "012345678",
             paid: D = D("0"), balance: D | None = None) -> bytes:
    made = ["Payments Made", "11/Jan/2033", f"(R {en(paid)})"] if paid else []
    rest = balance if balance is not None else total - paid
    return pdf("\n".join([
        "Subtotal", f"R {en(total)}", "Total", f"R {en(total)}", "Statement of Account",
        "Total Accommodation & Other", f"R {en(total)}", *made, "Balance Due", f"R {en(rest)}", guest,
        "Invoice For", number, "31/Jan/2033", "Invoice ID", "Invoice Date", "Company (Pty) Ltd", "From",
        "PRO FORMA INVOICE", "Accommodation", "Amount", f"{guest} / {arrive:%d %b %y} - {leave:%d %b %y} (BkID 41)",
        "2 adults x nights @ R 100.00 per night.", "Unit One: Self-catering: Unit One", f"R {en(total)}",
        "Bank Details", f"A/C No: {account}",
    ]))


def vendor_proforma(total: D) -> bytes:
    """The channel manager billing us: the same title, no guest and no stay."""
    return pdf("\n".join([
        "Channel Manager (Pty) Ltd", "PRO FORMA INVOICE", "Invoice No:", "P1000001", "Invoice Date:", "01/02/2033",
        "Customer:", "Company (Pty) Ltd", "Monthly subscription", f"R {en(total)}", "Total", f"R {en(total)}",
    ]))


# ── Card processor ─────────────────────────────────────────────────────────

def card_invoice(number: str, issued: date, cards: list[tuple[str, date, D]], transfers: list[tuple[str, date]] = (),
                 customer: str = "Company (Pty) Ltd", total: D | None = None) -> bytes:
    """`cards`: (payment number, day, fee without VAT). A transfer costs 3.00."""
    rows, base_sum, vat_sum = [], D("0"), D("0")
    lines = [("Credit Card fee", *c) for c in cards] + [("Bank charge", ref, d, D("3.00")) for ref, d in transfers]
    for label, ref, d, base in sorted(lines, key=lambda x: x[2]):
        vat = (base * D("0.15")).quantize(D("0.01"))
        rows += [d.isoformat(), f"{label} - {ref}", f"R {base:.2f}", f"R {vat:.2f}", f"R {base + vat:.2f}"]
        base_sum, vat_sum = base_sum + base, vat_sum + vat
    due = total if total is not None else base_sum + vat_sum
    return pdf("\n".join([
        "Channel Manager (Pty) Ltd", "TAX INVOICE", "VAT No: 4000000000", "Invoice No:", f"PB-{number}",
        "Invoice Date:", issued.isoformat(), "Customer:", customer, "Address:", "1 Some Street", "Cust ID :", "10001",
        "Cust VAT No:", "Date", "Reference", "Gross", "VAT", "Total", *rows,
        f"R {base_sum:.2f}", f"R {vat_sum:.2f}", f"R {due:.2f}",
    ]))


# ── Bank ───────────────────────────────────────────────────────────────────
# A ledger is [(day, amount, first text, second text)], oldest first. The
# balance is worked out, so a test cannot get it wrong by accident.

Ledger = list[tuple[date, D, str, str]]


def balances(ledger: Ledger, opening: D) -> list[D]:
    out, now = [], opening
    for _, value, _, _ in ledger:
        now += value
        out.append(now)
    return out


def bank_multi(ledger: Ledger, opening: D, start: date, end: date, account: str = "01 23 456 780 00",
               newest_first: bool = True, deposits: D | None = None) -> bytes:
    rows = list(zip(ledger, balances(ledger, opening)))
    if newest_first:
        rows.reverse()
    body = []
    for (d, value, one, two), bal in rows:
        body += [f"{d:%d %b %y}", one, two, f"{'- ' if value < 0 else ''}{en(abs(value))}", en(bal)]
    out = -sum((v for _, v, _, _ in ledger if v < 0), D("0"))
    got = deposits if deposits is not None else sum((v for _, v, _, _ in ledger if v > 0), D("0"))
    return pdf("\n".join([
        "Customer Care", "3 month statement", f"From: {start:%d %b %y}", f"To: {end:%d %b %y}", "Address:",
        f"Account number: {account}", "Transaction details", "Date", "Payments", "Deposits", "Balance",
        "STATEMENT OPENING BALANCE", f"{opening:.2f}", *body, "Please verify all transactions",
        "Statement Summary", "Payments", f"- R  {en(out)}", "Deposits", f"R  {en(got)}", "Today's debits",
    ]))


def bank_monthly(ledger: Ledger, opening: D, start: date, end: date, number: int = 11,
                 account: str = "01 234 567 8", wrong: D = D("0")) -> bytes:
    def page(rows, brought):
        body = []
        for (d, value, one, two), bal in rows:
            fee = ["##"] if "FEE" in one else ["9.30"] if "PAYMENT TO" in one else []
            body += [one, *fee, en(abs(value)) + ("-" if value < 0 else ""), f"{d:%m %d}", en(bal), two]
        return "\n".join([
            "Month-end Balance", "Details", "Service", "Balance", "BALANCE BROUGHT FORWARD", f"{start:%m %d}",
            en(brought), *body, "GEORGE", f"Statement / Invoice No. {number}",
            f"Statement from {start:%d} {LONG['en'][start.month - 1]} {start.year} to "
            f"{end:%d} {LONG['en'][end.month - 1]} {end.year}",
            "BUSINESS CURRENT ACCOUNT", "Account Number", account, "BANK STATEMENT / TAX INVOICE",
        ])
    bal = balances(ledger, opening)
    bal[-1] += wrong
    return pdf(page(list(zip(ledger, bal)), opening))


def bank_list(ledger: Ledger, opening: D, start: date, end: date, account: str = "0000012345678000",
              wrapped: bool = False) -> bytes:
    """Money in only, newest first, as the app's list prints it. `wrapped` is the
    other look: every line, and a description that runs over three lines."""
    def spaced(v: D) -> str:
        return f"{abs(v):,.2f}".replace(",", " ").replace(".", ",")
    body = []
    for (d, value, one, two), bal in reversed(list(zip(ledger, balances(ledger, opening)))):
        if wrapped:
            body += [f"{d:%d %b %Y}", f"{two} - {one.split()[0]} ", f"{' '.join(one.split()[1:])} {two[:-4]}",
                     two[-4:], f"{'+' if value > 0 else '-'}{spaced(value)}", spaced(bal)]
        elif value > 0:
            body += [f"{d:%d %b %Y}", f"{two} - {one}"[:45] + "...", f"+{spaced(value)}", spaced(bal)]
    return pdf("\n".join([
        "Customer Care", f"{end:%d} {LONG['en'][end.month - 1]} {end.year}", "Transactions", "Account holder:",
        "COMPANY (PTY) LTD", "Account:", f"Current Account {account}", "Transaction date range:",
        f"{start:%A}, {start:%d} {LONG['en'][start.month - 1]} {start.year} - "
        f"{end:%A}, {end:%d} {LONG['en'][end.month - 1]} {end.year}",
        "Available balance:", "R120 500,00", "Date", "Description", "In (R)", "Out (R)", "Bank fees (R)",
        "Balance (R)", *body, "# These fees are zero rated",
    ]))


def bank_export(ledger: Ledger, opening: D, fee_account: str | None = "012345678") -> bytes:
    """The spreadsheet export, newest first. It names its account only in fee lines."""
    import xlsxwriter

    buf = io.BytesIO()
    book = xlsxwriter.Workbook(buf, {"in_memory": True})
    sheet = book.add_worksheet("Transaction History")
    sheet.write_row(0, 0, ["Date", "Description", "In (R)", "Out (R)", "Bank fees (R)", "Balance (R)"])
    rows = list(reversed(list(zip(ledger, balances(ledger, opening)))))
    for n, ((d, value, one, two), bal) in enumerate(rows, 1):
        label = f"{one} {two}"
        if "FEE" in one and fee_account:
            label = f"{one} ACC   {fee_account}"
        sheet.write_string(n, 0, d.isoformat())
        sheet.write_string(n, 1, label)
        column = 2 if value > 0 else 4 if "FEE" in one else 3
        sheet.write_number(n, column, float(value))
        sheet.write_number(n, 5, float(bal))
    book.close()
    return buf.getvalue()
