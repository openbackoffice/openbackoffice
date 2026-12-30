"""FIN-PL-1: profit and loss of one company.

What is pinned down, in the order it matters:

  1. One example year, added up by hand, comes out of the API to the cent, and
     the Excel file holds the same numbers.
  2. Nothing counts twice: the channel manager's transfer, a stay paid through
     our own invoice, a voided sale, a replaced invoice version.
  3. One company's money never shows in another's, and a reader without Staff,
     Rentals or Point of sale gets a result that SAYS what it leaves out.
  4. Two currencies are two results.
  5. The sheet in the accounting folder is refiled when, and only when, its
     content changed.

Every test builds companies of its own. The two shared ones carry rows of other
tests, and this is the one screen that would add those up too.
"""
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import count
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
import pytest_asyncio
from sqlmodel import select

from app.core.timezone import business_day_bounds, business_today
from app.models.accounting_filing import AccountingFiling
from app.models.booking import Booking
from app.models.booking_payment import BookingPayment
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.payment import Payment
from app.models.property import Property
from app.models.property_ledger import PropertyLedgerEntry
from app.models.rental_payment import RentalPayment, RentalPaymentAllocation
from app.models.sale import Sale
from app.models.tenant import Tenant
from app.models.user import User
from app.models.user_permission import UserTenantPermission
from app.services import accounting_filing as af
from app.services import profit_loss, profit_loss_sheet
from tests.conftest import auth_headers, create_user_with_modules

URL = "/api/v1/profit-loss"
YEAR = 2023
D = Decimal
_n = count(1)


class Books:
    """Rows for one test, taken out again afterwards, youngest first."""

    def __init__(self, session, admin: User):
        self.s, self.admin, self.rows, self.tenants = session, admin, [], []

    async def add(self, row):
        self.s.add(row)
        await self.s.commit()
        await self.s.refresh(row)
        self.rows.append(row)
        return row

    async def company(self, name="Alpha Ltd", currency="EUR", **kw) -> Tenant:
        n = next(_n)
        t = Tenant(name=f"pl_test_{n}", display_name=name, invoice_prefix=f"PL{n}", currency=currency, **kw)
        self.s.add(t)
        await self.s.commit()
        await self.s.refresh(t)
        self.tenants.append(t)
        self.s.add(UserTenantPermission(user_id=self.admin.id, tenant_id=t.id))
        await self.s.commit()
        return t

    async def work_in(self, user: User, tenant: Tenant) -> None:
        user.default_tenant_id = tenant.id
        self.s.add(user)
        await self.s.commit()

    async def invoice(self, t, total, paid=(), vat=0, status="paid", currency=None, **kw) -> Invoice:
        inv = await self.add(Invoice(
            tenant_id=t.id, invoice_number=f"PL-{next(_n)}", status=status,
            issue_date=date(YEAR, 1, 5), due_date=date(YEAR, 2, 5), currency=currency or t.currency,
            subtotal_amount=D(total) - D(vat), vat_amount=D(vat), total_amount=D(total), **kw,
        ))
        for day, amount in paid:
            await self.add(Payment(tenant_id=t.id, invoice_id=inv.id, amount=D(amount), paid_on=day))
        return inv

    async def bill(self, t, total, paid=(), status="paid", who="Supplier", currency=None, **kw) -> IncomingInvoice:
        inv = await self.add(IncomingInvoice(
            tenant_id=t.id, counterparty_name=who, amount=D(total), currency=currency or t.currency,
            issue_date=date(YEAR, 1, 5), due_date=date(YEAR, 2, 5), status=status, **kw,
        ))
        for day, amount in paid:
            await self.add(Payment(tenant_id=t.id, incoming_invoice_id=inv.id, amount=D(amount), paid_on=day))
        return inv

    async def stay(self, t, **kw) -> Booking:
        prop = await self.add(Property(tenant_id=t.id, name=f"House {next(_n)}"))
        return await self.add(Booking(
            property_id=prop.id, check_in=date(YEAR, 3, 1), check_out=date(YEAR, 3, 4), **kw,
        ))

    async def stay_money(self, t, source, gross, day, fee=None, booking=None, share=None) -> RentalPayment:
        p = await self.add(RentalPayment(
            tenant_id=t.id, source=source, paid_on=day, amount_gross=D(gross),
            fee=None if fee is None else D(fee), currency=t.currency,
        ))
        if booking:
            await self.add(RentalPaymentAllocation(
                tenant_id=t.id, payment_id=p.id, booking_id=booking.id, amount=D(share or gross),
            ))
        return p

    async def bitcoin(self, t, booking, amount, day, status="settled") -> BookingPayment:
        return await self.add(BookingPayment(
            tenant_id=t.id, booking_id=booking.id, status=status, currency=t.currency,
            list_amount=D(amount), discount_percent=D(0), discount_amount=D(0), amount=D(amount),
            methods="BTC-LN", settled_at=datetime(day.year, day.month, day.day, 12),
        ))

    async def sale(self, t, total, sold_at, vat=0, real=True, **kw) -> Sale:
        return await self.add(Sale(
            recorded_at=sold_at if real else None,
            tenant_id=t.id, receipt_number=f"PLS-{next(_n)}", sold_at=sold_at, currency=t.currency,
            subtotal_amount=D(total) - D(vat), vat_amount=D(vat), total_amount=D(total), **kw,
        ))

    async def employee(self, t, *contracts, active=True, name="Pat Example") -> Employee:
        first, last = name.split()
        emp = await self.add(Employee(
            tenant_id=t.id, first_name=first, last_name=last, employment_type="full_time",
            is_active=active, working_days_per_week=5, working_hours_per_day=D("8"),
        ))
        for v, c in enumerate(contracts, start=1):
            await self.add(EmploymentContract(employee_id=emp.id, version=v, **c))
        return emp


@pytest_asyncio.fixture
async def books(fixture_session, admin_user, tenants):
    s = fixture_session
    b = Books(s, admin_user)
    home = admin_user.default_tenant_id
    yield b
    ids = [t.id for t in b.tenants]
    for row in (await s.exec(select(AccountingFiling).where(AccountingFiling.tenant_id.in_(ids)))).all():
        await s.delete(row)
    await s.commit()
    for row in reversed(b.rows):
        await s.delete(row)
        await s.commit()
    # Throw-away accounts stay (deleting a user is its own feature), but leave
    # the company before it goes.
    for u in (await s.exec(select(User).where(User.default_tenant_id.in_(ids)))).all():
        u.default_tenant_id = home
        s.add(u)
    for row in (await s.exec(
        select(UserTenantPermission).where(UserTenantPermission.tenant_id.in_(ids))
    )).all():
        await s.delete(row)
    await s.commit()
    for t in b.tenants:
        await s.delete(t)
    await s.commit()


async def _get(client, headers, t, year=YEAR, path="", status=200, **params):
    r = await client.get(f"{URL}{path}", headers=headers, params={"tenant": t.id, "year": year, **params})
    assert r.status_code == status, r.text
    return r.json() if "json" in r.headers.get("content-type", "") else r.content


def _rows(result, section):
    return {r["label"]: D(r["total"]) for r in result["currencies"][0][section]}


def _codes(result):
    return {n["code"] for n in result["notes"]}


def _note(result, code):
    [note] = [n for n in result["notes"] if n["code"] == code]
    return note


# ── The example, added up by hand ────────────────────────────────────────────
#
#   INCOME
#     Invoice A, 11 500 with 1 500 VAT       10 Feb  5 000.00   5 Mar  6 500.00
#     Invoice B,  2 300 with   300 VAT, part 20 Dec  1 000.00             -> 12 500.00
#     Stays: card 3 000 (14 Mar), transfer 2 000 (2 Apr), refund -500
#            (10 Apr)                                                     ->  4 500.00
#     Till: 250 on the evening of 31 December                             ->    250.00
#                                                                  total   17 250.00
#   EXPENSES
#     Till slip, fuel                        15 Mar    600.00
#     Plumber, repairs                        3 May  1 200.00
#     Bill nobody gave a category            30 Jun    800.00
#     Fee on the card payment                14 Mar     90.00
#     Wage 9 000 a month from 16 November: 15 of 30 days, then December
#                                            4 500.00 + 9 000.00 = 13 500.00
#                                                                  total   16 190.00
#   RESULT   17 250.00 - 16 190.00 =  1 060.00
#
#   NOT COUNTED  a solar system, 5 000, marked as an investment (1 Aug)
#   IGNORED      the channel manager's transfer of the card payment (2 910),
#                a voided sale (100), a sale half an hour into the new year (70)
#   OPEN         Invoice B 1 300 + an unpaid invoice 4 000 = 5 300 to receive,
#                an approved bill of 750 to pay
#   VAT          1 500 + 300 x 1 000 / 2 300 (130.43) + 32.61 at the till = 1 663.04

@pytest_asyncio.fixture
async def example(books):
    t = await books.company("Alpha Ltd")
    await books.invoice(t, 11500, [(date(YEAR, 2, 10), 5000), (date(YEAR, 3, 5), 6500)], vat=1500)
    await books.invoice(t, 2300, [(date(YEAR, 12, 20), 1000)], vat=300, status="sent")
    await books.invoice(t, 4000, status="overdue")
    await books.invoice(t, 9999, status="draft")
    stay = await books.stay(t)
    await books.stay_money(t, "paybridge_card", 3000, date(YEAR, 3, 14), fee=90, booking=stay)
    await books.stay_money(t, "nb_transfer", 2910, date(YEAR, 3, 16), booking=stay)
    await books.stay_money(t, "eft", 2000, date(YEAR, 4, 2), booking=stay)
    await books.stay_money(t, "refund", -500, date(YEAR, 4, 10), booking=stay)
    _, midnight = business_day_bounds(date(YEAR, 12, 31), date(YEAR, 12, 31))
    half_hour = timedelta(minutes=30)
    await books.sale(t, 250, midnight - half_hour, vat="32.61")
    await books.sale(t, 70, midnight + half_hour)
    await books.sale(t, 100, midnight - half_hour, voided_at=midnight)
    await books.bill(t, 600, [(date(YEAR, 3, 15), 600)], who="Fuel Station",
                     document_kind="payment_slip", expense_category="fuel_travel")
    await books.bill(t, 1200, [(date(YEAR, 5, 3), 1200)], who="Plumber",
                     expense_category="repairs_maintenance")
    await books.bill(t, 800, [(date(YEAR, 6, 30), 800)], who="Somebody")
    await books.bill(t, 5000, [(date(YEAR, 8, 1), 5000)], who="Solar Co", profit_loss_treatment="investment")
    await books.bill(t, 750, status="approved")
    await books.employee(t, {"start_date": date(YEAR, 11, 16), "salary_amount": D(9000)})
    return t


@pytest.mark.asyncio
async def test_the_example_added_up_by_hand(client, admin_user, books, example):
    await books.work_in(admin_user, example)
    r = await _get(client, auth_headers(admin_user), example)

    assert [c["currency"] for c in r["currencies"]] == ["EUR"]
    cur = r["currencies"][0]
    assert _rows(r, "income") == {"Invoices": D("12500"), "Stays": D("4500"), "Point of sale": D("250")}
    assert _rows(r, "expenses") == {
        "Wages (estimated)": D("13500"), "Repairs and maintenance": D("1200"),
        "Uncategorised": D("800"), "Fuel and travel": D("600"), "Platform and payment fees": D("90"),
    }
    [(label, amount)] = _rows(r, "excluded").items()
    assert label.endswith(", money out") and amount == D("5000")
    assert (D(cur["income_total"]), D(cur["expense_total"]), D(cur["result"])) == (
        D("17250"), D("16190"), D("1060"))
    # January to December, by hand from the list above.
    assert [D(m) for m in cur["result_months"]] == [D(x) for x in (
        0, 5000, 6500 + 3000 - 600 - 90, 1500, -1200, -800, 0, 0, 0, 0, -4500, 1250 - 9000)]
    assert (D(cur["receivable"]), D(cur["payable"])) == (D("5300"), D("750"))
    assert D(cur["vat_in_income"]) == D("1663.04")
    assert (r["result_name"], r["missing"]) == ("Result", [])
    assert _codes(r) == {"wages_estimated"}


@pytest.mark.asyncio
async def test_every_number_opens_into_the_lines_it_is_made_of(client, admin_user, books, example):
    await books.work_in(admin_user, example)
    h = auth_headers(admin_user)
    cur = (await _get(client, h, example))["currencies"][0]
    for section, rows in (
        ("income", cur["income"]), ("expense", cur["expenses"]), ("excluded", cur["excluded"]),
    ):
        for row in rows:
            lines = await _get(
                client, h, example, path="/lines", section=section, key=row["key"], currency="EUR")
            assert len(lines) == row["lines"]
            assert sum(D(l["amount"]) for l in lines) == D(row["total"]), row["label"]
            for m in range(1, 13):
                part = [l for l in lines if date.fromisoformat(l["day"]).month == m]
                assert sum(D(l["amount"]) for l in part) == D(row["months"][m - 1])
    march = await _get(client, h, example, path="/lines", section="expense", currency="EUR", month=3)
    assert {(l["party"], D(l["amount"])) for l in march} == {("Fuel Station", D(600)), ("Card payment", D(90))}


NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _sheets(data: bytes) -> dict[str, list[list]]:
    """The filled cells of each sheet, row by row. By hand because no Excel
    READER is a dependency; text and numbers are all this file contains."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        strings = ["".join(t.text or "" for t in si.iter(f"{NS}t"))
                   for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(f"{NS}si")]
        names = [s.get("name") for s in ET.fromstring(z.read("xl/workbook.xml")).iter(f"{NS}sheet")]
        for i, name in enumerate(names, start=1):
            out[name] = []
            for row in ET.fromstring(z.read(f"xl/worksheets/sheet{i}.xml")).iter(f"{NS}row"):
                cells = [(c.get("t"), c.find(f"{NS}v")) for c in row.findall(f"{NS}c")]
                out[name].append([
                    strings[int(v.text)] if kind == "s" else float(v.text)
                    for kind, v in cells if v is not None
                ])
    return out


def _grid(data: bytes, sheet="By month") -> dict[str, list[float]]:
    """label -> twelve months and the total."""
    return {r[0]: r[1:] for r in _sheets(data)[sheet] if len(r) == 14 and isinstance(r[1], float)}


def _entries(data: bytes) -> list[tuple[str, str, str, float]]:
    """(type, category, who, amount) of every line in the file."""
    return [
        (r[2], r[3], r[4], next(x for x in r[5:] if isinstance(x, float)))
        for r in _sheets(data)["Entries"] if len(r) > 6 and isinstance(r[0], float)
    ]


@pytest.mark.asyncio
async def test_the_excel_file_holds_the_same_numbers(client, admin_user, books, example):
    await books.work_in(admin_user, example)
    h = auth_headers(admin_user)
    cur = (await _get(client, h, example))["currencies"][0]
    data = await _get(client, h, example, path="/xlsx")
    assert list(_sheets(data)) == ["By month", "Entries"]
    want = {
        r["label"]: [*r["months"], r["total"]]
        for r in (*cur["income"], *cur["expenses"], *cur["excluded"])
    }
    want |= {
        "Total income": [*cur["income_months"], cur["income_total"]],
        "Total expenses": [*cur["expense_months"], cur["expense_total"]],
        "Result": [*cur["result_months"], cur["result"]],
    }
    assert _grid(data) == {k: [float(x) for x in v] for k, v in want.items()}
    assert _grid(data)["Result"][-1] == 1060.0

    sign = {"Income": 1, "Expense": -1, "Not counted": 0}
    assert round(sum(sign[kind] * amount for kind, _, _, amount in _entries(data)), 2) == 1060.0


@pytest.mark.asyncio
async def test_the_excel_file_names_no_employee(client, admin_user, books, example):
    await books.employee(
        example, {"start_date": date(YEAR, 12, 1), "salary_amount": D(1000)}, name="Sam Other")
    await books.work_in(admin_user, example)
    data = await _get(client, auth_headers(admin_user), example, path="/xlsx")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        text = z.read("xl/sharedStrings.xml").decode()
    assert "Example" not in text and "Other" not in text
    # One line a month, with both people in it.
    assert [a for _, _, who, a in _entries(data) if who == "All employees"] == [4500.0, 10000.0]


# ── What would count twice ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_stay_paid_through_our_own_invoice_counts_once(client, admin_user, books):
    t = await books.company()
    inv = await books.invoice(t, 1000, [(date(YEAR, 3, 1), 1000)])
    stay = await books.stay(t, collection="own_invoice", invoice_id=inv.id)
    await books.stay_money(t, "eft", 1000, date(YEAR, 3, 1), booking=stay)
    await books.bitcoin(t, stay, 40, date(YEAR, 3, 1))
    r = await _get(client, auth_headers(admin_user), t)
    assert _rows(r, "income") == {"Invoices": D(1000)}
    assert _rows(r, "excluded") == {"Counted through the stay's invoice, money in": D(1040)}


@pytest.mark.asyncio
async def test_a_stay_paid_in_bitcoin_counts_and_an_unsettled_attempt_does_not(client, admin_user, books):
    t = await books.company()
    stay = await books.stay(t)
    await books.bitcoin(t, stay, 300, date(YEAR, 5, 1))
    await books.bitcoin(t, stay, 999, date(YEAR, 5, 1), status="expired")
    r = await _get(client, auth_headers(admin_user), t)
    assert _rows(r, "income") == {"Stays": D(300)}


@pytest.mark.asyncio
async def test_a_payout_for_two_stays_splits_where_one_of_them_was_invoiced(client, admin_user, books):
    t = await books.company()
    inv = await books.invoice(t, 400, [(date(YEAR, 6, 1), 400)])
    invoiced = await books.stay(t, collection="own_invoice", invoice_id=inv.id)
    plain = await books.stay(t)
    p = await books.stay_money(
        t, "booking_payout", 1000, date(YEAR, 6, 2), fee=150, booking=invoiced, share=400)
    await books.add(RentalPaymentAllocation(
        tenant_id=t.id, payment_id=p.id, booking_id=plain.id, amount=D(600)))
    r = await _get(client, auth_headers(admin_user), t)
    assert _rows(r, "income") == {"Invoices": D(400), "Stays": D(600)}
    assert _rows(r, "expenses") == {"Platform and payment fees": D(150)}


@pytest.mark.asyncio
async def test_a_replaced_invoice_version_is_no_second_income(client, admin_user, books):
    t = await books.company()
    new = await books.invoice(t, 500, [(date(YEAR, 2, 1), 500)])
    await books.invoice(t, 500, [(date(YEAR, 2, 1), 500)], superseded_by_id=new.id)
    r = await _get(client, auth_headers(admin_user), t)
    assert _rows(r, "income") == {"Invoices": D(500)}


@pytest.mark.asyncio
async def test_a_bill_for_a_fee_the_payout_already_lost_is_pointed_out(client, admin_user, books):
    t = await books.company()
    await books.stay_money(t, "booking_payout", 1000, date(YEAR, 7, 2), fee="107.17")
    bill = await books.bill(t, "107.17", [(date(YEAR, 8, 6), "107.17")], who="Platform")
    h = auth_headers(admin_user)
    r = await _get(client, h, t)
    [item] = _note(r, "possible_double")["items"]
    # Settled where it is asked: both answers are what /classify takes.
    assert (item["source"], item["source_id"]) == ("incoming_invoice", bill.id)
    assert [c["treatment"] for c in item["choices"]] == ["already_deducted", "counted"]
    # Pointed out, not decided: it still counts until a person says otherwise.
    assert D(r["currencies"][0]["expense_total"]) == D("214.34")

    for treatment, total in (("already_deducted", "107.17"), ("counted", "214.34")):
        assert (await client.put(f"{URL}/classify", headers=h, json={
            "source": "incoming_invoice", "id": bill.id, "treatment": treatment,
        })).status_code == 204
        r = await _get(client, h, t)
        assert D(r["currencies"][0]["expense_total"]) == D(total)
        assert "possible_double" not in _codes(r)


@pytest.mark.asyncio
async def test_a_bill_booked_as_an_investment_in_rentals_is_not_a_running_cost(client, admin_user, books):
    t = await books.company()
    bill = await books.bill(t, 7000, [(date(YEAR, 5, 1), 7000)])
    prop = await books.add(Property(tenant_id=t.id, name="Investment House"))
    await books.add(PropertyLedgerEntry(
        property_id=prop.id, entry_type="investment", category="renovation", amount=D(7000),
        entry_date=date(YEAR, 5, 1), incoming_invoice_id=bill.id,
    ))
    h = auth_headers(admin_user)
    r = await _get(client, h, t)
    assert _rows(r, "expenses") == {} and list(_rows(r, "excluded").values()) == [D(7000)]
    # A person may overrule it.
    await client.put(f"{URL}/classify", headers=h, json={
        "source": "incoming_invoice", "id": bill.id, "treatment": "counted"})
    r = await _get(client, h, t)
    assert _rows(r, "expenses") == {"Uncategorised": D(7000)} and _rows(r, "excluded") == {}


@pytest.mark.asyncio
async def test_an_investment_in_the_other_companys_property_is_still_one(client, admin_user, books):
    """One company pays, the house belongs to the other. Real data, 2026-12-19:
    all three such bills counted as a running cost of the one that paid."""
    payer, owner = await books.company(), await books.company()
    bill = await books.bill(payer, 7000, [(date(YEAR, 5, 1), 7000)])
    prop = await books.add(Property(tenant_id=owner.id, name="The other company's house"))
    await books.add(PropertyLedgerEntry(
        property_id=prop.id, entry_type="investment", category="furnishing", amount=D(7000),
        entry_date=date(YEAR, 5, 1), incoming_invoice_id=bill.id,
    ))
    h = auth_headers(admin_user)
    r = await _get(client, h, payer)
    assert _rows(r, "expenses") == {} and list(_rows(r, "excluded").values()) == [D(7000)]
    # It is the payer's money, so the owner of the house sees none of it.
    r = await _get(client, h, owner)
    assert all(_rows(r, s) == {} for s in ("income", "expenses", "excluded"))


@pytest.mark.asyncio
async def test_hand_typed_ledger_entries_are_named_not_added(client, admin_user, books):
    t = await books.company()
    prop = await books.add(Property(tenant_id=t.id, name="Ledger House"))
    await books.add(PropertyLedgerEntry(
        property_id=prop.id, entry_type="income", category="other", amount=D(100),
        entry_date=date(YEAR, 5, 1),
    ))
    r = await _get(client, auth_headers(admin_user), t)
    [item] = _note(r, "ledger_typed")["items"]
    # Which entry it is, and the house it is in (walk-through, 2026-12-19).
    assert item["text"] == f"Ledger House: income of 1 May {YEAR}, EUR 100.00, other"
    assert item["link"] == f"/rentals/{prop.id}"
    assert D(r["currencies"][0]["income_total"]) == 0


@pytest.mark.asyncio
async def test_a_payment_without_its_fee_opens_the_stay_it_is_on(client, admin_user, books):
    t = await books.company()
    stay = await books.stay(t)
    await books.stay_money(t, "paybridge_card", 300, date(YEAR, 3, 1), booking=stay)
    await books.stay_money(t, "paybridge_card", 200, date(YEAR, 3, 2))
    await books.stay_money(t, "paybridge_card", 100, date(YEAR, 3, 3), fee=3, booking=stay)
    # Two stays in one payout are one payment.
    payout = await books.stay_money(t, "booking_payout", 900, date(YEAR, 3, 4), booking=stay, share=400)
    second = await books.stay(t)
    await books.add(RentalPaymentAllocation(
        tenant_id=t.id, payment_id=payout.id, booking_id=second.id, amount=D(500)))
    h = auth_headers(admin_user)
    note = _note(await _get(client, h, t), "fees_unknown")
    assert note["text"].startswith("The fee on 3 payments ")
    assert [i["link"] for i in note["items"]] == [
        f"/rentals/bookings/{stay.id}#payments", "/rentals/payments", f"/rentals/bookings/{stay.id}#payments"]
    # The file has no links, so it says which ones they are.
    text = [c for row in _sheets(await _get(client, h, t, path="/xlsx"))["By month"] for c in row]
    assert any("EUR 200.00, no stay yet" in str(c) for c in text)


# ── Currencies ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_two_currencies_are_two_results(client, admin_user, books):
    t = await books.company(currency="CHF")
    await books.invoice(t, 1000, [(date(YEAR, 1, 10), 1000)])
    await books.invoice(t, 700, [(date(YEAR, 1, 11), 700)], currency="EUR")
    await books.bill(t, 300, [(date(YEAR, 1, 12), 300)], currency="EUR")
    await books.bill(t, 50, status="approved", currency="USD")
    h = auth_headers(admin_user)
    r = await _get(client, h, t)
    # The company's own first, and a currency with nothing but an open bill too.
    assert [(c["currency"], D(c["result"]), D(c["payable"])) for c in r["currencies"]] == [
        ("CHF", D(1000), D(0)), ("EUR", D(400), D(0)), ("USD", D(0), D(50))]
    assert list(_sheets(await _get(client, h, t, path="/xlsx"))) == ["By month CHF", "By month EUR", "Entries"]


# ── Wages ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_wages_follow_the_contract_chain(client, admin_user, books):
    t = await books.company()
    # A raise on 1 July: the first version ends the day before although nobody
    # typed an end date. The second one ends on 10 September: 10 of 30 days.
    await books.employee(
        t, {"start_date": date(YEAR - 1, 1, 1), "salary_amount": D(1000)},
        {"start_date": date(YEAR, 7, 1), "end_date": date(YEAR, 9, 10), "salary_amount": D(1500)},
        active=False,
    )
    await books.work_in(admin_user, t)
    r = await _get(client, auth_headers(admin_user), t)
    [row] = r["currencies"][0]["expenses"]
    assert [D(m) for m in row["months"]] == [D(x) for x in (1000,) * 6 + (1500, 1500, 500, 0, 0, 0)]


@pytest.mark.asyncio
async def test_wages_stop_at_the_current_month_and_gaps_are_named(client, admin_user, books):
    t = await books.company()
    today = business_today()
    since = {"start_date": date(today.year - 1, 1, 1), "salary_amount": D(100)}
    await books.employee(t, since)
    await books.employee(t, name="Without Contract")
    await books.employee(t, since, active=False, name="Left Somewhen")
    await books.work_in(admin_user, t)
    h = auth_headers(admin_user)
    r = await _get(client, h, t, year=today.year)
    assert _rows(r, "expenses") == {"Wages (estimated)": D(100) * today.month}
    assert {"wages_estimated", "wages_without_contract", "wages_without_end"} <= _codes(r)
    # And none at all for a year that has not begun.
    r = await _get(client, h, t, year=today.year + 1)
    assert _rows(r, "expenses") == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("active", [True, False])
async def test_wages_run_to_the_recorded_end_of_employment(client, admin_user, books, active):
    """END-EMP-1. An open-ended contract counts up to the end date, whether or
    not the record has turned inactive, and the months before it stay."""
    t = await books.company()
    emp = await books.employee(
        t, {"start_date": date(YEAR - 1, 1, 1), "salary_amount": D(1000)}, active=active)
    emp.employment_end_date = date(YEAR, 9, 15)
    books.s.add(emp)
    await books.s.commit()
    await books.work_in(admin_user, t)
    r = await _get(client, auth_headers(admin_user), t)
    [row] = r["currencies"][0]["expenses"]
    assert [D(m) for m in row["months"]] == [D(1000)] * 8 + [D(500)] + [D(0)] * 3
    assert "wages_without_end" not in _codes(r)


# ── Companies and rights ─────────────────────────────────────────────────────

async def _someone(client, admin_user, t, **modules) -> dict:
    return await create_user_with_modules(
        client, auth_headers(admin_user), t.id, f"pl{next(_n)}@example.com", modules)


@pytest.mark.asyncio
async def test_one_company_never_shows_in_another(client, admin_user, books, example):
    other = await books.company("Beta Ltd")
    await books.invoice(other, 77, [(date(YEAR, 1, 2), 77)])
    r = await _get(client, auth_headers(admin_user), other)
    assert _rows(r, "income") == {"Invoices": D(77)}
    assert _rows(r, "expenses") == {} and _rows(r, "excluded") == {}
    assert D(r["currencies"][0]["receivable"]) == 0

    # Somebody who may only hold Beta gets a 404 for Alpha, on every route.
    h = await _someone(client, admin_user, other, finance="manage", staff="manage")
    await _get(client, h, other)
    for path, params in (("", {}), ("/lines", {"section": "income", "currency": "EUR"}), ("/xlsx", {})):
        await _get(client, h, example, path=path, status=404, **params)
    bill = await books.bill(example, 10, [(date(YEAR, 1, 2), 10)])
    r = await client.put(f"{URL}/classify", headers=h, json={
        "source": "incoming_invoice", "id": bill.id, "treatment": "private"})
    assert r.status_code == 404
    await books.s.refresh(bill)
    assert bill.profit_loss_treatment is None


@pytest.mark.asyncio
async def test_all_companies_at_once_is_refused(client, admin_user):
    r = await client.get(URL, headers=auth_headers(admin_user), params={"tenant": "all"})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_without_the_other_modules_the_result_says_what_it_lacks(client, admin_user, books, example):
    h = await _someone(client, admin_user, example, finance="manage")
    r = await _get(client, h, example)
    assert r["missing"] == ["stays", "sales"]
    assert r["result_name"] == "Result without stays and sales"
    assert _codes(r) >= {"no_rentals", "no_pos"}
    assert _rows(r, "income") == {"Invoices": D(12500)}
    # Not in the lines and not in the file either: what is withheld must not
    # leak through the door next to the closed one.
    assert await _get(client, h, example, path="/lines", section="expense", currency="EUR",
                      key="expense:platform_fees") == []
    grid = _grid(await _get(client, h, example, path="/xlsx"))
    assert "Stays" not in grid and "Result without stays and sales" in grid


@pytest.mark.asyncio
async def test_finance_sees_the_wages_and_only_staff_sees_whose(client, admin_user, books, example):
    """the operator, 2026-12-19: whoever has Finance sees the staff costs of every
    company they may see. The amount is Finance's, the person is Staff's."""
    await books.employee(
        example, {"start_date": date(YEAR, 12, 1), "salary_amount": D(1000)}, name="Sam Other")
    other = await books.company("Beta Ltd")

    async def wages(h):
        r = await _get(client, h, example)
        assert r["missing"] == [], r["missing"]
        assert _rows(r, "expenses")["Wages (estimated)"] == D(14500)
        lines = await _get(client, h, example, path="/lines", section="expense", currency="EUR",
                           key="expense:wages")
        return r, lines

    async def someone(**modules):
        """Works in Beta and may see Alpha."""
        h = await create_user_with_modules(
            client, auth_headers(admin_user), other.id, f"pl{next(_n)}@example.com", modules,
            tenant_ids=[other.id, example.id])
        return h

    with_staff = await someone(finance="view", staff="view", rentals="view", pos="view")
    r, lines = await wages(with_staff)
    assert {l["party"] for l in lines} == {"Pat Example", "Sam Other"}

    finance_only = await someone(finance="view", rentals="view", pos="view")
    r, lines = await wages(finance_only)
    assert [(l["party"], D(l["amount"]), l["source"], l["source_id"]) for l in lines] == [
        ("All employees", D(10000), "wages", None), ("All employees", D(4500), "wages", None)]
    for leaked in ("Pat Example", "Sam Other"):
        assert leaked not in json.dumps([r, lines])


@pytest.mark.asyncio
async def test_a_sale_nobody_recorded_is_named_not_added(client, admin_user, books):
    t = await books.company()
    noon = business_day_bounds(date(YEAR, 5, 2), date(YEAR, 5, 2))[0] + timedelta(hours=12)
    await books.sale(t, 50, noon)
    await books.sale(t, 30, noon, real=False)
    await books.sale(t, 20, noon + timedelta(days=3), real=False)
    # Somebody decided these two, so there is nothing left to ask.
    await books.sale(t, 900, noon, real=False, recorded_via="internal")
    await books.sale(t, 800, noon, real=False, recorded_via="before_rule")
    h = auth_headers(admin_user)
    note = _note(await _get(client, h, t), "sales_undecided")
    assert note["text"].startswith("2 paid sales at the till, EUR 50.00, are not included")
    assert note["link"] is None   # the journal would show the company worked in
    await books.work_in(admin_user, t)
    r = await _get(client, h, t)
    assert _rows(r, "income") == {"Point of sale": D(50)}
    assert _note(r, "sales_undecided")["link"] == f"/pos/journal?from={YEAR}-05-02&to={YEAR}-05-05"


@pytest.mark.asyncio
async def test_a_module_switched_off_is_named_while_its_money_is_still_there(
    client, admin_user, books, example, monkeypatch,
):
    """Found in the browser, 2026-12-19: with Rentals off the stays vanished and
    the page called what was left the result."""
    from app.core import instance

    on = instance.enabled_modules() - {"rentals", "pos"}
    monkeypatch.setattr(instance, "_enabled_modules", frozenset(on))
    await books.work_in(admin_user, example)
    h = auth_headers(admin_user)
    r = await _get(client, h, example)
    assert r["missing"] == ["stays", "sales"]
    assert [n["code"] for n in r["notes"]].count("module_off") == 2
    # A company that never used either of them is missing nothing.
    other = await books.company("Beta Ltd")
    await books.work_in(admin_user, other)
    assert (await _get(client, h, other))["missing"] == []


@pytest.mark.asyncio
async def test_finance_is_needed_and_classifying_needs_manage(client, admin_user, books, example):
    outsider = await _someone(client, admin_user, example, staff="manage", rentals="manage")
    for path in ("", "/xlsx"):
        await _get(client, outsider, example, path=path, status=403)
    reader = await _someone(client, admin_user, example, finance="view")
    await _get(client, reader, example)
    bill = await books.bill(example, 10, [(date(YEAR, 1, 2), 10)])
    r = await client.put(f"{URL}/classify", headers=reader, json={
        "source": "incoming_invoice", "id": bill.id, "treatment": "private"})
    assert r.status_code == 403


# ── Classifying ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_classify_moves_the_money_and_nothing_else(client, admin_user, books):
    t = await books.company()
    bill = await books.bill(t, 800, [(date(YEAR, 6, 30), 800)])
    inv = await books.invoice(t, 5000, [(date(YEAR, 1, 2), 5000)])
    h = auth_headers(admin_user)

    async def put(**body):
        return (await client.put(f"{URL}/classify", headers=h, json=body)).status_code

    assert await put(source="incoming_invoice", id=bill.id, category="insurance") == 204
    assert await put(source="invoice", id=inv.id, treatment="loan") == 204
    r = await _get(client, h, t)
    assert _rows(r, "expenses") == {"Insurance": D(800)}
    assert _rows(r, "income") == {}
    [(label, amount)] = _rows(r, "excluded").items()
    assert label.endswith(", money in") and amount == D(5000)
    # A field that is not sent stays as it is.
    assert await put(source="incoming_invoice", id=bill.id, treatment="private") == 204
    await books.s.refresh(bill)
    assert (bill.expense_category, bill.status, bill.amount) == ("insurance", "paid", D(800))

    assert await put(source="incoming_invoice", id=bill.id, category="no_such_thing") == 400
    assert await put(source="incoming_invoice", id=bill.id, treatment="no_such_thing") == 400
    assert await put(source="invoice", id=inv.id, category="insurance") == 400
    assert await put(source="invoice", id=0, treatment="loan") == 404
    assert await put(source="invoice", id=inv.id, amount=3) == 422


@pytest.mark.asyncio
async def test_open_amounts_agree_with_the_dashboard(client, admin_user, books, example):
    """`open_amounts` keeps its own copy of the two status lists, because a
    service does not import a route. This is what holds the copies together."""
    from app.api.v1 import dashboard

    assert set(profit_loss.OPEN_RECEIVABLE) == set(dashboard.RECEIVABLE_STATUSES)
    assert set(profit_loss.OPEN_PAYABLE) == set(dashboard.PAYABLE_STATUSES)
    r = await client.get("/api/v1/dashboard/outstanding", headers=auth_headers(admin_user))
    mine = next(x for x in r.json()["tenants"] if x["tenant_id"] == example.id)
    assert (D(mine["incoming"]["total"]), D(mine["outgoing"]["total"])) == (D(5300), D(750))


# ── The sheet in the accounting folder ───────────────────────────────────────

ROOT = "onedrive:Books/Alpha/Accounting"


@pytest.fixture
def outbox(monkeypatch, tmp_path) -> Path:
    from app.core import config
    monkeypatch.setattr(config.settings, "accounting_outbox_path", str(tmp_path))
    return tmp_path


def _sheet_jobs(outbox: Path) -> list[dict]:
    jobs = [json.loads(p.read_text()) for p in sorted((outbox / "jobs").glob("*.json"))]
    return [j for j in jobs if j["target"].startswith(ROOT) and "Profit_and_Loss" in j["target"]]


async def _this_years_books(books) -> Tenant:
    year = business_today().year
    t = await books.company(settings={af.ACCOUNTING_ROOT_SETTINGS_KEY: ROOT})
    await books.invoice(t, 100, [(date(year, 1, 2), 100)])
    await books.employee(t, {"start_date": date(year, 1, 1), "salary_amount": D(10)})
    return t


async def _filing(books, t) -> AccountingFiling:
    f = await af.profit_loss_filing(books.s, t.id, business_today().year)
    await books.s.refresh(f)
    return f


@pytest.mark.asyncio
async def test_the_job_files_a_year_only_when_it_changed(books, outbox):
    t = await _this_years_books(books)
    year = business_today().year
    await profit_loss_sheet.run_tick()
    [job] = _sheet_jobs(outbox)   # last year is empty, so it gets no file
    assert (job["action"], job["target"]) == ("replace", f"{ROOT}/{year}/Profit_and_Loss_{year}.xlsx")
    filing = await _filing(books, t)
    data = (outbox / "files" / str(filing.id) / f"Profit_and_Loss_{year}.xlsx").read_bytes()
    # Complete, whoever looks: the folder's sheet has no reader whose rights it
    # could follow, and the wage is one sum.
    assert _grid(data)["Wages (estimated)"][-1] == 10.0 * business_today().month

    for status in ("filed", "failed"):
        job_file = outbox / "jobs" / f"{filing.id}.json"
        job_file.unlink(missing_ok=True)
        (outbox / "results").mkdir(exist_ok=True)
        (outbox / "results" / f"{filing.id}.json").write_text(json.dumps(
            {"id": filing.id, "status": status, "error": None if status == "filed" else "locked"}))
        await af.sync(books.s)
        await profit_loss_sheet.run_tick()
        assert _sheet_jobs(outbox) == [], f"refiled an unchanged sheet after {status}"

    await books.bill(t, 40, [(date(year, 1, 3), 40)])
    await profit_loss_sheet.run_tick()
    assert [j["id"] for j in _sheet_jobs(outbox)] == [filing.id], "one row per year, reused"


@pytest.mark.asyncio
async def test_a_failed_sheet_is_built_again_on_retry(client, admin_user, books, outbox):
    t = await _this_years_books(books)
    await profit_loss_sheet.run_tick()
    filing = await _filing(books, t)
    filing.status, filing.error = "failed", "locked"
    books.s.add(filing)
    await books.s.commit()
    (outbox / "jobs" / f"{filing.id}.json").unlink()
    h = auth_headers(admin_user)
    r = await client.post(f"/api/v1/accounting-filings/{filing.id}/retry", headers=h)
    assert (r.status_code, r.json()["status"]) == (200, "queued")
    assert len(_sheet_jobs(outbox)) == 1
    sheet = (await _get(client, h, t, year=business_today().year))["sheet"]
    assert (sheet["id"], sheet["status"]) == (filing.id, "queued")


@pytest.mark.asyncio
async def test_no_folder_no_file(books, outbox):
    t = await books.company()
    year = business_today().year
    await books.invoice(t, 100, [(date(year, 1, 2), 100)])
    await profit_loss_sheet.run_tick()
    assert await af.profit_loss_filing(books.s, t.id, year) is None


def test_the_words_people_read_have_no_dash():
    for text in (profit_loss_sheet.MEANING, *profit_loss.SOURCE_LABELS.values(), profit_loss.WAGES_LABEL):
        assert not re.search(r"[–—]| - ", text), text
