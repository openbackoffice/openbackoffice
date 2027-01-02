"""RENT-FIN-5, part B: the card processor's invoice, a month's documents, and when
a payout is late. All names, numbers and amounts are invented, the year is 2033."""
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from app.models.accounting_filing import AccountingFiling
from app.models.rental_document import RentalDocumentRead, RentalExpectedDocument
from app.models.rental_payment import RentalPayment, RentalPaymentAllocation
from app.services import rental_bank_match as bank, rental_doc_intake as intake, rental_documents as rd
from app.services import rental_payments as rp
from tests import rental_doc_samples as doc
from tests.conftest import create_user_with_modules
from tests.test_rent_fin_2 import db, filing_on  # noqa: F401
from tests.test_rent_fin_5 import (  # noqa: F401
    MARCH, TODAY, _number, _stay, admin_headers, admin_headers_for, world)

LATE = date(2033, 5, 20)


def _ledger(*lines):
    return [(d, D(v), "CREDIT TRANSFER", text) for d, v, text in lines]


async def _status(w, booking, today=LATE) -> str:
    return (await rp.money_for(w.db, booking, today)).status


# ── The card processor's invoice ─────────────────────────────────


async def test_card_invoice_is_filed_and_closes_its_row(world):
    w = await world()
    card, number = _number(7), _number(6)
    await w.payment("paybridge_card", date(2033, 3, 9), "11500.00", external_id=card)
    row = await w.expected("paybridge_inv", "paybridge_inv:2033-03", date(2033, 3, 31))
    data = doc.card_invoice(number, date(2033, 3, 31), [(card, date(2033, 3, 9), D("316.25"))])
    [r] = await w.drop(data)
    assert (r.status, r.label) == ("filed", "PayBridge invoice")
    assert r.filed_as == f"2033/03_March/02_Purchase_Invoices_Expenses_Creditors/PB_Invoice_2033-03_{number}.pdf"
    await w.db.refresh(row)
    assert row.status == "filed" and r.attention == []
    assert (await w.drop(data))[0].status == "known"


async def test_card_invoice_of_nobodys_cards_goes_by_the_customers_name(world):
    w, other = await world(), await world()
    for co, name in ((w.co, f"Some {_number(6)} (Pty) Ltd"), (other.co, f"Other {_number(6)} (Pty) Ltd")):
        co.display_name = name
    await w.db.commit()
    card = [(_number(7), date(2033, 3, 9), D("316.25"))]
    both = [w.co.id, other.co.id]
    [r] = await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), card, customer=other.co.display_name), allowed=both)
    assert r.tenant_id == other.co.id
    [r] = await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), card, customer="Somebody else"), allowed=both)
    assert r.status == "refused"
    # The cards say more than the name.
    await w.payment("paybridge_card", date(2033, 3, 9), "11500.00", external_id=card[0][0])
    [r] = await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), card, customer=other.co.display_name), allowed=both)
    assert r.tenant_id == w.co.id


async def test_printed_fees_tell_two_combinations_apart(world):
    """Two cards of one amount: the transfer alone cannot say which it pays."""
    w = await world()
    one, two, number = _number(7), _number(7), _number(7)
    first = await w.payment("paybridge_card", date(2033, 3, 3), "5000.00", external_id=one)
    second = await w.payment("paybridge_card", date(2033, 3, 4), "5000.00", external_id=two)
    net = D("5000.00") - D("158.13") - D("3.45")   # 2.75 % with VAT, and the transfer
    statement = doc.bank_monthly(_ledger((date(2033, 3, 8), net, f"NIGHTSB {number}")), D("10.00"),
                                 date(2033, 2, 21), date(2033, 3, 20), account=w.account)
    await w.drop(statement)
    assert [r.kind for r in await w.reviews()] == ["transfer_unsolved"]
    await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), [
        (one, date(2033, 3, 3), D("147.50")), (two, date(2033, 3, 4), D("137.50"))], [(number, date(2033, 3, 8))]))
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    await w.db.refresh(first)
    await w.db.refresh(second)
    assert first.settled_by_payment_id is None and second.settled_by_payment_id is not None
    assert second.fee == D("161.58") and [r.status for r in await w.reviews()] == ["done"]


async def _paid_transfer(w, fee: str = "161.58"):
    card, number = _number(7), _number(7)
    transfer = await w.payment("nb_transfer", date(2033, 3, 8), "5000.00", external_id=number, fee=D(fee),
                               amount_net=D("5000.00") - D(fee))
    await w.payment("paybridge_card", date(2033, 3, 4), "5000.00", external_id=card, settled_by_payment_id=transfer.id)
    return card, number


async def test_fees_are_held_against_the_invoice(world):
    w = await world()
    card, number = await _paid_transfer(w)
    wrong, other = await _paid_transfer(w, "150.00")
    [r] = await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), [
        (card, date(2033, 3, 4), D("137.50")), (wrong, date(2033, 3, 4), D("137.50"))],
        [(number, date(2033, 3, 8)), (other, date(2033, 3, 8))]))
    assert f"Transfer {number}: fee of 161.57 agrees" in r.done
    assert r.attention == [f"Transfer {other}: the PayBridge invoice charges 161.57, recorded is 150.00."]
    [review] = await w.reviews()
    review.status = "dismissed"
    await w.db.commit()
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    assert [r.status for r in await w.reviews()] == ["dismissed"]  # asked once


async def test_a_transfer_waits_for_the_invoice_with_all_its_cards(world):
    w = await world()
    card, number = await _paid_transfer(w, "300.00")
    [r] = await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), [
        (await _paid_transfer(w))[:1] + (date(2033, 3, 4), D("137.50"))], [(number, date(2033, 3, 8))]))
    assert r.attention == [] and not await w.reviews()
    await w.drop(doc.card_invoice(_number(6), date(2033, 2, 28), [(card, date(2033, 2, 27), D("137.50"))]))
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    assert [r.kind for r in await w.reviews()] == ["invoice_total_differs"]


async def test_a_charged_card_nobody_recorded_is_a_question(world):
    w = await world()
    known, stranger = _number(7), _number(7)
    await w.payment("paybridge_card", date(2033, 3, 4), "5000.00", external_id=known)
    [r] = await w.drop(doc.card_invoice(_number(6), date(2033, 3, 31), [
        (known, date(2033, 3, 4), D("137.50")), (stranger, date(2033, 3, 5), D("50.00"))]))
    assert len(r.attention) == 1 and stranger in r.attention[0]
    assert [x.kind for x in await w.reviews()] == ["card_unknown"]


# ── A month's rows ───────────────────────────────────────────────

FIVE = [D("6120.50"), D("-842.30"), D("-128.53"), D("-145.62"), D("5004.05")]


async def test_the_months_statement_answers_its_row_whatever_the_plan_thought(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 20), 3, "6120.50")
    row = await w.expected("bk_payout", f"bk_payout:2033-03:{w.unit.id}", date(2033, 3, 31),
                           booking_ids=[a.id, b.id], property_id=w.unit.id)
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    await w.db.refresh(row)
    assert row.status == "filed"


async def test_a_statement_before_its_row_leaves_one(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    [row] = await w.all(RentalExpectedDocument)
    assert (row.dedupe_key, row.status, row.month) == (f"bk_payout:2033-03:{w.unit.id}", "filed", MARCH)
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    assert len([r for r in await w.all(RentalExpectedDocument) if r.rule == "bk_payout"]) == 1


async def test_files_by_payout_day_from_before_make_up_the_month(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 11), 3, "6120.50")
    days = [await w.expected("bk_payout", f"bk_payout:{d}:{w.unit.id}", d, booking_ids=[x.id], property_id=w.unit.id)
            for x, d in ((a, date(2033, 3, 10)), (b, date(2033, 3, 17)))]
    await rd.upload(w.db, days[0], filename="x.pdf", data=b"%PDF", user_id=w.user.id)
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    rows = {r.dedupe_key: r for r in await w.all(RentalExpectedDocument) if r.rule == "bk_payout"}
    assert rows[f"bk_payout:2033-03:{w.unit.id}"].status == "open"  # one of the two is not there
    days = [rows[f"bk_payout:2033-03-10:{w.unit.id}"]]
    days[0].booking_ids = [a.id, b.id]
    w.db.add(days[0])
    await w.db.commit()
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    rows = {r.dedupe_key: r for r in await w.all(RentalExpectedDocument) if r.rule == "bk_payout"}
    month = rows[f"bk_payout:2033-03:{w.unit.id}"]
    assert month.status == "filed" and month.filing_id == days[0].filing_id


async def test_a_statement_issued_again_is_filed_beside_the_first(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 12), 3, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    [r] = await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE), _stay(b, date(2033, 3, 17), FIVE)]))
    assert r.status == "filed"
    names = [f.target.rsplit("/", 1)[1] for f in await w.all(AccountingFiling)]
    assert names == [f"BK_Payout_2033-03_{w.listing}.pdf", f"BK_Payout_2033-03_{w.listing}_2.pdf"]


# ── Bank charges ─────────────────────────────────────────────────


async def _short(w, arrived="4950.00", **extra):
    """A stay of 5,000.00 whose guest's transfer arrived smaller."""
    b = await w.booking(date(2033, 3, 9), 2, "5000.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    return b, await w.payment("eft", date(2033, 3, 1), arrived, b, **{"fee": D("0.00"), "state": "bank_confirmed", **extra})


async def test_what_the_banks_kept_is_a_fee_and_not_a_debt(world, client, admin_headers_for, monkeypatch):
    from app.services import booking_bitcoin
    monkeypatch.setattr(booking_bitcoin, "local_today", lambda: date(2033, 3, 20))
    w = await world()
    b, p = await _short(w)
    headers = await admin_headers_for(w.co.id)
    todo = [i for i in (await client.get("/api/v1/rental-payments/todo", headers=headers)).json() if i["booking_id"] == b.id]
    assert [(i["kind"], i["amount"], i["charges_payment_id"]) for i in todo] == [("overdue", "50.00", p.id)]
    url = f"/api/v1/rental-payments/{p.id}/bank-charges"
    got = (await client.put(url, json={"amount": "50.00"}, headers=headers)).json()
    assert (got["status"], got["open"], got["paid"], got["fees"], got["net_received"], got["charges_payment_id"]) == (
        "paid", "0.00", "5000.00", "50.00", "4950.00", None)
    await w.db.refresh(p)
    assert (p.amount_gross, p.fee, p.amount_net, p.state) == (D("5000.00"), D("50.00"), D("4950.00"), "bank_confirmed")
    # Twice is once, and 0 takes it back.
    assert (await client.put(url, json={"amount": "50.00"}, headers=headers)).json()["paid"] == "5000.00"
    got = (await client.put(url, json={"amount": "0"}, headers=headers)).json()
    assert (got["open"], got["paid"], got["fees"], got["charges_payment_id"]) == ("50.00", "4950.00", "0.00", p.id)


async def test_only_a_small_rest_of_a_confirmed_transfer_is_bank_charges(world, client, admin_headers_for):
    w, other = await world(), await world()
    headers = await admin_headers_for(w.co.id)

    async def put(p, amount):
        r = await client.put(f"/api/v1/rental-payments/{p.id}/bank-charges", json={"amount": amount}, headers=headers)
        return r.status_code

    async def offered(b):
        return (await client.get(f"/api/v1/bookings/{b.id}/payments", headers=headers)).json()["charges_payment_id"]

    b, p = await _short(w)
    assert await offered(b) == p.id and await put(p, "50.01") == 409 and await put(p, "-1") == 422
    b, p = await _short(w, "4700.00")                       # 300 of 5,000 is money owed
    assert await offered(b) is None and await put(p, "300.00") == 409
    b, p = await _short(w, state="announced")
    assert await offered(b) is None and await put(p, "50.00") == 409
    b, p = await _short(w)
    w.db.add(RentalPaymentAllocation(tenant_id=w.co.id, payment_id=p.id, booking_id=(await _short(w))[0].id, amount=D("1.00")))
    await w.db.commit()
    assert await offered(b) is None and await put(p, "50.00") == 409   # pays two stays
    b = await w.booking(date(2033, 3, 9), 2, "5000.00", channel="direct", collection="we_collect")
    card = await w.payment("paybridge_card", date(2033, 3, 1), "4950.00", b, state="bank_confirmed")
    assert await offered(b) is None and await put(card, "50.00") == 409
    _, theirs = await _short(other)
    assert await put(theirs, "50.00") == 404


async def test_a_transfer_with_its_charges_is_found_by_what_arrives(world):
    w = await world()
    b = await w.booking(date(2033, 3, 9), 1, "5000.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    p = await w.payment("eft", date(2033, 3, 9), "5000.00", b, fee=D("50.00"), amount_net=D("4950.00"))
    await w.drop(doc.bank_monthly(_ledger((date(2033, 3, 10), "4950.00", "EVE TRANSFER")), D("10.00"),
                                  date(2033, 2, 21), date(2033, 3, 20), account=w.account))
    await w.db.refresh(p)
    assert p.state == "bank_confirmed" and p.amount_gross == D("5000.00") and not await w.reviews()


# ── When a payout is late ────────────────────────────────────────


async def test_nothing_recorded_is_expected_not_late(world):
    w = await world()
    assert await _status(w, await w.booking(date(2033, 3, 5), 3, "6120.50")) == "payout_expected"
    assert await _status(w, await w.booking(date(2033, 3, 5), 3, "6120.50", channel="airbnb")) == "payout_expected"


async def test_late_once_the_platforms_statements_do_not_show_it(world):
    w = await world()
    early = await w.booking(date(2033, 3, 5), 3, "6120.50")    # expected on the 10th, by the 17th
    across = await w.booking(date(2033, 3, 24), 3, "6120.50")  # by 7 April
    other = await w.booking(date(2033, 3, 1), 2, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(other, date(2033, 3, 10), FIVE)]), today=LATE)
    assert await _status(w, early) == "overdue"
    assert await _status(w, across) == "payout_expected"       # it can still be on April's
    april = await w.booking(date(2033, 4, 1), 2, "6120.50")
    await w.drop(doc.payout(w.listing, date(2033, 4, 1), [_stay(april, date(2033, 4, 7), FIVE)]), today=LATE)
    assert await _status(w, across) == "overdue"
    # A second listing: the stay may be booked there, so its statement counts too.
    w.db.add(type(w.unit)(tenant_id=w.co.id, name="Two", booking_com_ref=_number(8)))
    await w.db.commit()
    assert await _status(w, early) == "payout_expected"


async def test_another_companys_report_proves_nothing_here(world):
    w, other = await world(), await world()
    stay = await w.booking(date(2033, 3, 5), 3, "6120.50", channel="airbnb")
    for co in (w, other):
        await co.payment("airbnb_payout", date(2033, 3, 20), "3000.00")
    report = (MARCH, date(2033, 3, 31), D("3000.00"), D("0.00"))
    await other.drop(doc.airbnb_report(*report, other.account[-4:]), today=LATE)
    assert [r.tenant_id for r in await other.all(RentalDocumentRead)] == [other.co.id]
    assert await _status(w, stay) == "payout_expected"
    await w.drop(doc.airbnb_report(*report, w.account[-4:]), today=LATE)
    assert await _status(w, stay) == "overdue"


async def test_another_stay_on_a_recorded_payout_day_is_a_question(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    [r] = await w.drop(doc.payout(w.listing, MARCH, [_stay(b, date(2033, 3, 10), FIVE)]))
    assert "missing from the recorded payout" in r.attention[0]
    assert len(await w.all(RentalPayment)) == 1


@pytest.mark.parametrize("line,late", [(None, True), ("NO.7K3MQRTZBWXLCD9F/ID.1234567", False),
                                       ("Airbnb Payment", True)])
async def test_late_once_the_bank_does_not_show_it(world, line, late):
    w = await world()
    b = await w.booking(date(2033, 3, 5), 3, "6120.50")
    lines = [(date(2033, 2, 23), "10.00", "INTEREST")] + ([(date(2033, 3, 11), "777.00", line)] if line else [])
    await w.drop(doc.bank_monthly(_ledger(*lines), D("10.00"), date(2033, 2, 21), date(2033, 3, 14), account=w.account))
    assert await _status(w, b) == "payout_expected"            # read up to the 14th only
    await w.drop(doc.bank_monthly(_ledger((date(2033, 3, 23), "10.00", "INTEREST")), D("20.00"),
                                  date(2033, 3, 17), date(2033, 4, 14), account=w.account))
    assert await _status(w, b) == ("overdue" if late else "payout_expected")


async def test_bank_spans_join_over_a_weekend_only(world):
    w = await world()

    async def read(a: date, b: date) -> None:
        w.db.add(RentalDocumentRead(tenant_id=w.co.id, sha256=_number(20), filename="x", rule="bank_statement",
                                    period_start=a, period_end=b, outcome="filed", facts={}, origin="drop"))
        await w.db.commit()
    await read(date(2033, 1, 21), date(2033, 2, 20))
    await read(date(2033, 2, 23), date(2033, 3, 20))
    await read(date(2033, 4, 1), date(2033, 4, 20))
    await read(date(2033, 1, 25), date(2033, 1, 28))
    assert await bank.covered_spans(w.db, w.co.id) == [
        (date(2033, 1, 21), date(2033, 3, 20)), (date(2033, 4, 1), date(2033, 4, 20))]


# ── The page ─────────────────────────────────────────────────────


async def _month(client, headers, month: str = "") -> dict:
    r = await client.get("/api/v1/rental-documents/month" + (f"?month={month}" if month else ""), headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_month_shows_each_document_once_with_what_it_says(world, client, admin_headers_for):
    w = await world()
    headers = await admin_headers_for(w.co.id)
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.expected("bk_commission", f"bk_commission:2033-02:{w.unit.id}", date(2033, 3, 3),
                     month=date(2033, 2, 1), status="done", note="Not issued")
    await w.expected("bank_statement", "bank_statement:2033-03", date(2033, 3, 21))
    await w.expected("paybridge_inv", "paybridge_inv:2033-04", date(2033, 4, 30))
    await w.expected("bk_payout", f"bk_payout:2033-03-10:{w.unit.id}", date(2033, 3, 10), status="filed",
                     property_id=w.unit.id, booking_ids=[a.id])
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    got = await _month(client, headers)
    assert (got["month"], got["previous"], got["next"]) == ("2033-03-01", "2033-02-01", "2033-04-01")
    assert (got["docs_done"], got["docs_total"], got["payments_in"], got["payments_matched"]) == (1, 2, 1, 0)
    payout, statement = got["documents"]
    assert (payout["state"], payout["stays"], payout["amount"]) == ("filing", 1, "5004.05")
    assert (statement["state"], statement["detail"]) == ("to_fetch", rd.RULES["bank_statement"].where)
    [done] = (await _month(client, headers, "2033-02-15"))["documents"]
    assert (done["state"], done["detail"]) == ("done", "Not issued")
    assert (await _month(client, headers, "2034-01-01"))["documents"] == []


async def test_a_started_bank_month_says_what_is_missing_to_whom_it_may(world, client, admin_headers, admin_headers_for):
    w = await world()
    await w.expected("bank_statement", "bank_statement:2033-03", date(2033, 3, 21))
    lines = _ledger((date(2033, 3, 1), "10.00", "INTEREST"), (date(2033, 3, 4), "-450.00", "FUEL"),
                    (date(2033, 3, 9), "20.00", "INTEREST"))
    await w.drop(doc.bank_list(lines, D("900.00"), MARCH, date(2033, 3, 31), account=w.account))
    [row] = (await _month(client, await admin_headers_for(w.co.id)))["documents"]
    assert row["state"] == "incomplete" and row["detail"].startswith("450.00 of money out is missing since")
    rentals_only = await create_user_with_modules(client, admin_headers, w.co.id, f"rf5b{_number(8)}@example.com",
                                                  {"rentals": "manage"})
    [row] = (await _month(client, rentals_only))["documents"]
    assert row["state"] == "incomplete" and "450" not in row["detail"]


async def test_the_checklist_names_what_is_still_out_and_nothing_twice(world):
    w = await world()
    paid, out = [await w.booking(date(2033, 3, day), 3, "6120.50") for day in (1, 6)]
    payout = await w.payment("booking_payout", date(2033, 3, 10), "6120.50", booking=paid, state="bank_confirmed")
    await w.payment("paybridge_card", date(2033, 3, 4), "5000.00", external_id=_number(7), state="bank_confirmed")
    await w.payment("paybridge_card", date(2033, 3, 5), "700.00", external_id=_number(7))
    row = await w.expected("bank_statement", "bank_statement:2033-03", date(2033, 3, 31))
    lines = await rd.bank_checklist(w.db, row)
    assert [line for line in lines if f"#{paid.id}" in line] == []
    assert sum(f"#{out.id}" in line for line in lines) == 1
    assert any(line.startswith("✓ 10.03.2033 Booking.com payout") for line in lines), payout
    [cards] = [line for line in lines if "Card payments" in line]
    assert ": 1, 700.00 " in cards


async def test_a_rule_that_is_gone_leaves_no_line_in_the_month(world, client, admin_headers_for):
    w = await world()
    for rule in ("nb_recon", "paybridge_inv"):
        await w.expected(rule, f"{rule}:2033-03", date(2033, 3, 31), status="done")
    got = (await client.get("/api/v1/rental-documents/month?month=2033-03-01",
                            headers=await admin_headers_for(w.co.id))).json()
    assert [d["rule"] for d in got["documents"]] == ["paybridge_inv"] and got["docs_total"] == 1


async def test_the_month_holds_own_companies_only(world, client, admin_headers_for):
    mine, other = await world(), await world()
    headers = await admin_headers_for(mine.co.id)
    await other.expected("bank_statement", "bank_statement:2033-01", date(2033, 1, 21))
    await other.payment("booking_payout", date(2033, 3, 10), "50.00")
    await mine.expected("bank_statement", "bank_statement:2033-03", date(2033, 3, 21))
    got = await _month(client, headers)
    assert (got["month"], got["previous"], len(got["documents"]), got["payments_in"]) == ("2033-03-01", None, 1, 0)


async def test_what_only_waits_is_marked(world, client, admin_headers_for, monkeypatch):
    from app.services import booking_bitcoin
    monkeypatch.setattr(booking_bitcoin, "local_today", lambda: date(2033, 3, 20))
    w = await world()
    headers = await admin_headers_for(w.co.id)
    await w.booking(date(2033, 3, 5), 3, "6120.50")                                   # by the 17th, no document yet
    await w.booking(date(2033, 2, 20), 2, "700.00", channel="direct", collection="we_collect")
    todo = (await client.get("/api/v1/rental-payments/todo", headers=headers)).json()
    assert [(t["kind"], t["waiting"]) for t in todo] == [("overdue", False), ("payout_expected", True)]
