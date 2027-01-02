"""RENT-FIN-5: what a document says, read from its text. No database."""
from datetime import date
from decimal import Decimal as D

import pytest

from app.services import rental_doc_reader as rr
from tests import rental_doc_samples as doc

PROP = "12345678"
LEDGER: doc.Ledger = [
    (date(2033, 2, 21), D("11980.25"), "CREDIT TRANSFER", "NIGHTSB 1000001"),
    (date(2033, 2, 23), D("-3500.00"), "IB PAYMENT TO", "A Supplier INV000071"),
    (date(2033, 2, 23), D("-0.80"), "FEE: PAYMENT CONFIRM - EMAIL", "012345678 09H53"),
    (date(2033, 2, 28), D("-120.00"), "MONTHLY MANAGEMENT FEE", "ACC   012345678"),
    (date(2033, 3, 3), D("5004.05"), "INTERBANK CREDIT TRANSFER", "NO.7K3MQRTZBWXLCD9F/ID.1234567"),
]
OPENING = D("1000.00")
START, END = date(2033, 2, 21), date(2033, 3, 20)


def _stays(one_amount: bool = False):
    five = [D("6120.50"), D("-842.30"), D("-128.53"), D("-145.62"), D("5004.05")]
    more = [D("11500.00"), D("-1582.40"), D("-241.50"), D("-273.59"), D("9402.51")]
    return [
        ("6000000001", date(2033, 3, 5), date(2033, 3, 8), date(2033, 3, 10), "7k3MqRtZbWxLcD9F", "",
         five[:1] if one_amount else five),
        ("6000000002", date(2033, 3, 9), date(2033, 3, 12), date(2033, 3, 17), "7k3MqRtZbWxLcD9F", "A Guest",
         more[:1] if one_amount else more),
    ]


@pytest.mark.parametrize("raw,value", [
    ("5,210.35", "5210.35"), ("24.100,40", "24100.40"), ("+14 820,45", "14820.45"),
    ("-R\u00a01,058.00", "-1058.00"), ("3,500.00-", "-3500.00"), ("21764.09", "21764.09"),
    ("- 41,000.00", "-41000.00"), ("1,234", "1234.00"), ("0,80", "0.80"),
])
def test_amounts_in_every_spelling(raw, value):
    assert rr.amount(raw) == D(value)


@pytest.mark.parametrize("a,b,same", [
    ("012345678", "01 234 567 8", True), ("0000012345678000", "012345678", True),
    ("01 23 456 780 00", "12345678", True), ("012345678", "012345679", False),
    ("012345678", "0123456789", False), ("", "", False), (None, "012345678", False), ("1234", "1234", False),
])
def test_one_account_in_many_spellings(a, b, same):
    assert rr.same_account(a, b) is same


@pytest.mark.parametrize("lang", ["en", "de"])
def test_payout_statement_with_two_payouts_and_one_payout_id(lang):
    got = rr.recognise(doc.payout(PROP, date(2033, 3, 1), _stays(), lang))
    assert (got.kind, got.ok, got.property_ref) == ("bk_payout", True, PROP)
    assert got.period_start == date(2033, 3, 1)
    assert [(s.ref, s.paid_on, s.gross, s.fee, s.net) for s in got.stays] == [
        ("6000000001", date(2033, 3, 10), D("6120.50"), D("1116.45"), D("5004.05")),
        ("6000000002", date(2033, 3, 17), D("11500.00"), D("2097.49"), D("9402.51")),
    ]
    assert got.stays[0].commission == D("842.30")
    assert got.total == D("14406.56")


@pytest.mark.parametrize("lang", ["en", "de"])
def test_payout_statement_without_deductions_has_no_fee(lang):
    got = rr.recognise(doc.payout(PROP, date(2033, 3, 1), _stays(one_amount=True), lang))
    assert got.ok and [s.fee for s in got.stays] == [None, None]
    assert got.fee is None and got.total == D("17620.50")


def test_payout_that_does_not_add_up_is_unreadable():
    got = rr.recognise(doc.payout(PROP, date(2033, 3, 1), _stays(), total=D("14406.00")))
    assert got.kind == "bk_payout" and not got.ok and "add up" in got.reason


@pytest.mark.parametrize("lang", ["en", "de"])
@pytest.mark.parametrize("netted", [True, False])
def test_commission_invoice(lang, netted):
    got = rr.recognise(doc.commission(
        PROP, "1600000001", date(2033, 4, 3), date(2033, 3, 1), date(2033, 3, 31), D("24100.40"),
        [D("3615.06"), D("550.20"), D("624.79")], lang, netted))
    assert (got.kind, got.ok, got.number, got.property_ref) == ("bk_commission", True, "1600000001", PROP)
    assert (got.issued_on, got.due_on) == (date(2033, 4, 3), date(2033, 4, 16))
    assert (got.period_start, got.period_end) == (date(2033, 3, 1), date(2033, 3, 31))
    assert (got.gross, got.total, got.netted) == (D("24100.40"), D("4790.05"), netted)


def test_commission_invoice_that_does_not_add_up():
    got = rr.recognise(doc.commission(
        PROP, "1600000001", date(2033, 4, 3), date(2033, 3, 1), date(2033, 3, 31), D("24100.40"),
        [D("3615.06"), D("550.20"), D("624.79")], total=D("5000.00")))
    assert not got.ok and "add up" in got.reason


@pytest.mark.parametrize("lang", ["de", "en"])
def test_airbnb_report_names_the_account_that_was_paid(lang):
    got = rr.recognise(doc.airbnb_report(date(2033, 3, 1), date(2033, 3, 31), D("13400.00"), D("2391.90"), "5678", lang))
    assert (got.kind, got.ok, got.account_tail) == ("airbnb_report", True, "5678")
    assert (got.period_start, got.period_end) == (date(2033, 3, 1), date(2033, 3, 31))
    assert (got.gross, got.fee, got.total) == (D("13400.00"), D("2391.90"), D("11008.10"))


@pytest.mark.parametrize("lang", ["en", "de"])
def test_airbnb_report_headed_with_its_month_says_the_same(lang):
    args = (date(2033, 2, 1), date(2033, 2, 28), D("9876.00"), D("1760.43"), "5678", lang)
    month, days = rr.recognise(doc.airbnb_report(*args, month_title=True)), rr.recognise(doc.airbnb_report(*args))
    assert month.ok, month.reason
    assert month.facts() == days.facts()


def test_airbnb_report_that_does_not_add_up():
    got = rr.recognise(doc.airbnb_report(date(2033, 3, 1), date(2033, 3, 31), D("13400.00"), D("2391.90"), "5678",
                                         total=D("10000.00")))
    assert not got.ok


def test_airbnb_fees_net_their_credit_notes():
    got = rr.recognise(doc.airbnb_fees([
        ("HMAAAAAAA1", date(2033, 3, 26), D("920.00"), D("138.00"), False),
        ("HMAAAAAAA2", date(2033, 3, 23), D("6100.00"), D("915.00"), False),
        ("HMAAAAAAA2", date(2033, 3, 23), D("6100.00"), D("915.00"), True),
    ]))
    assert got.kind == "airbnb_fees" and got.ok
    assert {f.ref: f.amount for f in got.fees} == {"HMAAAAAAA1": D("1058.00"), "HMAAAAAAA2": D("0.00")}
    assert got.total == D("1058.00")
    assert got.period_start == date(2033, 3, 23)


def test_proforma_with_and_without_a_payment():
    args = ("A Guest", date(2033, 3, 8), date(2033, 3, 9))
    got = rr.recognise(doc.proforma(*args, D("16200.00"), paid=D("9000.00")))
    assert (got.kind, got.ok, got.guest, got.unit) == ("proforma", True, "A Guest", "Unit One")
    assert (got.check_in, got.check_out, got.total, got.paid) == (*args[1:], D("16200.00"), D("9000.00"))
    assert got.account == "12345678" and got.number == "3"
    assert rr.recognise(doc.proforma(*args, D("3620.00"))).paid == D("0.00")
    assert not rr.recognise(doc.proforma(*args, D("3620.00"), balance=D("1.00"))).ok


def test_a_pro_forma_to_us_is_no_guests():
    assert rr.recognise(doc.vendor_proforma(D("840.00"))) is None


def test_card_invoice_names_every_fee():
    got = rr.recognise(doc.card_invoice("100001", date(2033, 3, 31),
                                        [("9000001", date(2033, 3, 4), D("313.49")), ("9000002", date(2033, 3, 9), D("55.00"))],
                                        [("1000001", date(2033, 3, 11))]))
    assert (got.kind, got.ok, got.number, got.issued_on) == ("paybridge_inv", True, "100001", date(2033, 3, 31))
    assert [(c.ref, c.day, c.amount) for c in got.cards] == [
        ("9000001", date(2033, 3, 4), D("360.51")), ("9000002", date(2033, 3, 9), D("63.25"))]
    assert [(c.ref, c.amount) for c in got.transfers] == [("1000001", D("3.45"))]
    assert got.total == D("427.21") and got.customer == "Company (Pty) Ltd"


def test_card_invoice_that_does_not_add_up():
    got = rr.recognise(doc.card_invoice("100001", date(2033, 3, 31), [("9000001", date(2033, 3, 4), D("313.49"))],
                                        total=D("400.00")))
    assert got.kind == "paybridge_inv" and not got.ok and "add up" in got.reason


def _bank(shape: str) -> bytes:
    return {
        "multi_new": lambda: doc.bank_multi(LEDGER, OPENING, START, END),
        "multi_old": lambda: doc.bank_multi(LEDGER, OPENING, START, END, newest_first=False),
        "monthly": lambda: doc.bank_monthly(LEDGER, OPENING, START, END),
        "export": lambda: doc.bank_export(LEDGER, OPENING),
    }[shape]()


@pytest.mark.parametrize("shape", ["multi_new", "multi_old", "monthly", "export"])
def test_every_bank_format_gives_the_same_lines(shape):
    got = rr.recognise(_bank(shape))
    assert got.kind == "bank_statement" and got.ok, got.reason
    assert [(l.day, l.amount, l.balance) for l in got.lines] == [
        (d, v, b) for (d, v, _, _), b in zip(LEDGER, doc.balances(LEDGER, OPENING))]
    assert rr.same_account(got.account, "012345678")
    assert "NIGHTSB 1000001" in got.lines[0].text


def test_list_holds_money_in_only_and_shows_what_is_missing():
    got = rr.recognise(doc.bank_list(LEDGER, OPENING, START, END))
    assert (got.form, got.ok, len(got.lines)) == ("list", True, 2)
    assert (got.period_start, got.period_end) == (START, END)
    assert rr.gaps(got.lines) == [(date(2033, 3, 3), D("-3620.80"))]


def test_a_list_with_wrapped_descriptions():
    got = rr.recognise(doc.bank_list(LEDGER, OPENING, START, END, wrapped=True))
    assert (got.form, got.ok) == ("list", True), got.reason
    assert [(l.day, l.amount, l.balance) for l in got.lines] == [
        (d, v, b) for (d, v, _, _), b in zip(LEDGER, doc.balances(LEDGER, OPENING))]
    assert got.lines[0].text == "NIGHTSB 1000001 - CREDIT TRANSFER NIGHTSB 1000001"


def test_a_statement_over_new_year_gets_both_years():
    ledger = [(date(2032, 12, 28), D("100.00"), "CREDIT TRANSFER", "A"), (date(2033, 1, 4), D("50.00"), "CREDIT TRANSFER", "B")]
    got = rr.recognise(doc.bank_monthly(ledger, OPENING, date(2032, 12, 21), date(2033, 1, 20), number=1))
    assert [l.day for l in got.lines] == [date(2032, 12, 28), date(2033, 1, 4)] and got.number == "1"


def test_a_broken_balance_or_total_is_unreadable():
    broken = rr.recognise(doc.bank_monthly(LEDGER, OPENING, START, END, wrong=D("1.00")))
    assert not broken.ok and "balance" in broken.reason
    short = rr.recognise(doc.bank_multi(LEDGER, OPENING, START, END, deposits=D("1.00")))
    assert not short.ok and "totals" in short.reason


def test_a_protected_file_opens_with_the_right_password_only():
    data = doc.pdf("3 month statement", password="2033/1")
    locked = rr.recognise(data, ["wrong"])
    assert (locked.kind, locked.ok) == ("locked", False) and "wrong" not in locked.reason
    assert rr.recognise(data, ["wrong", "2033/1"]) is None  # opened, and none of ours


@pytest.mark.parametrize("data", [
    b"", b"hello", b"PK\x03\x04broken", b"%PDF-1.4 broken", doc.pdf("An invoice from somebody else\nTotal\nR 1.00"),
])
def test_anything_else_is_none_of_ours(data):
    assert rr.recognise(data) is None


def test_facts_are_json():
    import json
    got = rr.recognise(_bank("monthly"))
    facts = json.loads(json.dumps(got.facts()))
    assert facts["line_count"] == 5 and "lines" not in facts and facts["period_end"] == "2033-03-20"
