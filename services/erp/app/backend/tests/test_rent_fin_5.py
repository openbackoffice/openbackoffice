"""
RENT-FIN-5: documents dropped in or come by mail, what they prove about the
rentals' money, and the questions they leave.

The documents are built by `rental_doc_samples` (invented values, 2033). Every
company here is the test's own, with its own account, listing and reservation
numbers: the intake looks across ALL companies for the one a document names.
"""
import io
import random
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlmodel import select

from app.models.accounting_filing import AccountingFiling
from app.models.bank_transaction import BankTransactionRaw
from app.models.booking import Booking
from app.models.incoming_invoice import IncomingInvoice
from app.models.rental_document import RentalDocumentRead, RentalExpectedDocument
from app.models.rental_payment import RentalPayment, RentalPaymentAllocation, RentalPaymentReview
from app.models.tenant import Tenant
from app.services import rental_bank_match as bank, rental_doc_intake as intake, rental_documents as rd
from app.services import rental_payments as rp
from tests import rental_doc_samples as doc
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_rent_fin_2 import ROOT, _company, _mail_with_pdf, _n, _property, db, filing_on  # noqa: F401

_digits = random.Random()
TODAY = date(2033, 4, 10)
MARCH = date(2033, 3, 1)


def _number(size: int) -> str:
    return "7" + "".join(_digits.choice("123456789") for _ in range(size - 1))


class World:
    """One company with one listing."""

    def __init__(self, db, company: Tenant, unit, user):
        self.db, self.co, self.unit, self.user = db, company, unit, user
        self.listing = _number(8)
        self.account = company.bank_account_number

    async def booking(self, arrive: date, nights: int, value: str | None, *, channel="booking_com",
                      collection="platform_collects", guest="Erin Example", ref: str | None = None) -> Booking:
        b = Booking(property_id=self.unit.id, check_in=arrive, check_out=arrive + timedelta(days=nights),
                    guest_name=guest, channel=channel, collection=collection, status="confirmed",
                    channel_ref=ref or (f"HM{_number(8)}" if channel == "airbnb" else _number(10)),
                    booking_value=D(value) if value else None)
        self.db.add(b)
        await self.db.commit()
        return b

    async def payment(self, source: str, on: date, gross: str, booking: Booking | None = None, **extra) -> RentalPayment:
        p = RentalPayment(tenant_id=self.co.id, source=source, external_id=extra.pop("external_id", f"t-{_n()}"),
                          paid_on=on, amount_gross=D(gross), currency="XXX", origin=extra.pop("origin", "manual"),
                          state=extra.pop("state", "announced"), **extra)
        self.db.add(p)
        await self.db.flush()
        if booking is not None:
            self.db.add(RentalPaymentAllocation(tenant_id=self.co.id, payment_id=p.id, booking_id=booking.id,
                                                amount=D(gross), fee=p.fee))
        await self.db.commit()
        return p

    async def drop(self, *files: bytes, allowed=None, today=TODAY, bank_rights=True) -> list[intake.Result]:
        named = [(f"scan-{n}.pdf", f) for n, f in enumerate(files)]
        return await intake.drop(self.db, named, allowed=allowed or [self.co.id], user_id=self.user.id,
                                 today=today, may_see_bank=bank_rights)

    async def all(self, model, *where):
        return list((await self.db.exec(
            select(model).where(model.tenant_id == self.co.id, *where).order_by(model.id)
            .execution_options(populate_existing=True))).all())

    async def reviews(self, kind: str | None = None) -> list[RentalPaymentReview]:
        return [r for r in await self.all(RentalPaymentReview) if kind in (None, r.kind)]

    async def expected(self, rule: str, key: str, day: date, **extra) -> RentalExpectedDocument:
        row = RentalExpectedDocument(tenant_id=self.co.id, rule=rule, dedupe_key=key, title=key,
                                     month=extra.pop("month", day.replace(day=1)), file_day=day,
                                     available_from=day, due_on=day, **extra)
        self.db.add(row)
        await self.db.commit()
        return row


@pytest.fixture
async def world(db, admin_user, fern42_user, filing_on):  # noqa: F811
    async def make(**settings) -> World:
        co = await _company(db, admin_user, fern42_user, **settings)
        co.bank_account_number = f"0{_number(9)}"
        co.registration_no = f"2033/{_number(6)}/07"
        db.add(co)
        await db.commit()
        return World(db, co, await _property(db, co.id), admin_user)
    return make


@pytest.fixture
def admin_headers(admin_user):
    return auth_headers(admin_user)


@pytest.fixture
async def admin_headers_for(client, admin_headers):
    async def make(tenant_id: int) -> dict:
        return await create_user_with_modules(client, admin_headers, tenant_id, f"rf5{_n()}@example.com",
                                              {"rentals": "manage", "finance": "manage"})
    return make


FIVE = [D("6120.50"), D("-842.30"), D("-128.53"), D("-145.62"), D("5004.05")]
MORE = [D("11500.00"), D("-1582.40"), D("-241.50"), D("-273.59"), D("9402.51")]


def _stay(b: Booking, paid_on: date, amounts: list[D], payout_id="7k3MqRtZbWxLcD9F"):
    return (b.channel_ref, b.check_in, b.check_out, paid_on, payout_id, "", amounts)


# ── Payout statement ─────────────────────────────────────────────


async def test_two_payouts_with_one_payout_id_become_two_payments(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 9), 3, "11500.00")
    data = doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE), _stay(b, date(2033, 3, 17), MORE)])
    [r] = await w.drop(data)
    assert (r.status, r.attention) == ("filed", [])
    assert r.filed_as == f"2033/03_March/01_Sales_Invoices_Debtors/BK_Payout_2033-03_{w.listing}.pdf"
    rows = await w.all(RentalPayment)
    assert [(p.paid_on, p.amount_gross, p.fee, p.amount_net, p.origin) for p in rows] == [
        (date(2033, 3, 10), D("6120.50"), D("1116.45"), D("5004.05"), "document"),
        (date(2033, 3, 17), D("11500.00"), D("2097.49"), D("9402.51"), "document")]
    shares = await w.all(RentalPaymentAllocation)
    assert [(s.booking_id, s.amount, s.fee) for s in shares] == [
        (a.id, D("6120.50"), D("1116.45")), (b.id, D("11500.00"), D("2097.49"))]
    await w.db.refresh(w.unit)
    assert w.unit.booking_com_ref == w.listing  # learned


async def test_the_same_document_again_changes_nothing(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    stays = [_stay(a, date(2033, 3, 10), FIVE)]
    await w.drop(doc.payout(w.listing, MARCH, stays))
    data = doc.payout(w.listing, MARCH, stays)
    [first] = await w.drop(data)   # other bytes, same content
    [again] = await w.drop(data)   # the same bytes
    [german] = await w.drop(doc.payout(w.listing, MARCH, stays, "de"))
    for r in (first, again, german):
        assert r.status == "known" and r.done[0].startswith("Already filed") and r.filed_as
    assert len(await w.all(RentalPayment)) == 1
    assert len(await w.all(AccountingFiling)) == 1


async def test_the_same_file_of_any_kind_is_known_the_second_time(world):
    w = await world()
    a = await w.booking(date(2033, 3, 8), 2, "3620.00", channel="direct", collection="we_collect")
    ledger = [(date(2033, 3, 1), D("10.00"), "CREDIT TRANSFER", "A"), (date(2033, 3, 5), D("5.00"), "CREDIT TRANSFER", "B")]
    files = [_bank(w, ledger, "multi", end=date(2033, 3, 31)), _bank(w, ledger, "list"),
             doc.proforma("Erin Example", a.check_in, a.check_out, D("3620.00"), account=w.account)]
    await w.drop(*files)
    filed = len(await w.all(AccountingFiling))
    again = await w.drop(*files)
    assert [(r.status, r.attention, len(r.done)) for r in again] == [("known", [], 1)] * 3
    assert filed == len(await w.all(AccountingFiling)) == 2
    assert len(await w.all(RentalDocumentRead)) == 3


async def test_a_statement_of_the_running_month_is_used_but_not_filed(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    data = doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)])
    [r] = await w.drop(data, today=date(2033, 3, 20))
    assert r.status == "read" and r.filed_as is None
    assert len(await w.all(RentalPayment)) == 1 and not await w.all(AccountingFiling)
    [later] = await w.drop(data)
    assert later.status == "filed" and len(await w.all(RentalPayment)) == 1


async def test_a_statement_without_deductions_records_a_fee_of_zero(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE[:1])]))
    [p] = await w.all(RentalPayment)
    assert (p.fee, p.amount_net, p.note) == (D("0.00"), D("6120.50"), intake.NOT_DEDUCTED)
    assert (await w.all(RentalPaymentAllocation))[0].fee == D("0.00")


async def test_a_payout_already_recorded_is_compared_not_doubled(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 9), 3, "11500.00")
    await w.payment("booking_payout", date(2033, 3, 10), "6120.50", a, fee=D("1116.45"), amount_net=D("5004.05"))
    await w.payment("booking_payout", date(2033, 3, 17), "11500.00", b, fee=D("2000.00"), amount_net=D("9500.00"))
    [r] = await w.drop(doc.payout(w.listing, MARCH, [
        _stay(a, date(2033, 3, 10), FIVE), _stay(b, date(2033, 3, 17), MORE)]))
    rows = await w.all(RentalPayment)
    assert [p.fee for p in rows] == [D("1116.45"), D("2000.00")]  # what was typed stays
    [q] = await w.reviews()
    assert q.kind == "payout_differs" and f"#{b.id}" in q.message and "9,402.51" in q.message
    assert r.attention == [q.message]


async def test_a_reservation_not_known_yet_gets_the_printed_share_later(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    late = Booking(property_id=w.unit.id, check_in=date(2033, 3, 6), check_out=date(2033, 3, 8), guest_name="Late",
                   channel="booking_com", collection="platform_collects", status="confirmed",
                   channel_ref=_number(10), booking_value=None)
    [r] = await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE), _stay(late, date(2033, 3, 10), MORE)]))
    assert late.channel_ref in " ".join(r.attention)
    w.db.add(late)
    await w.db.commit()
    await rp.match_pending(w.db)
    await w.db.commit()
    shares = {s.booking_id: (s.amount, s.fee) for s in await w.all(RentalPaymentAllocation)}
    assert shares == {a.id: (D("6120.50"), D("1116.45")), late.id: (D("11500.00"), D("2097.49"))}


async def test_a_typed_value_is_questioned_never_changed_and_keep_is_for_good(world, client, admin_headers_for):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "7000.00")
    stays = [_stay(a, date(2033, 3, 10), FIVE)]
    await w.drop(doc.payout(w.listing, MARCH, stays))
    await w.db.refresh(a)
    assert a.booking_value == D("7000.00")
    [q] = await w.reviews()
    assert (q.kind, q.proposed_value, q.status) == ("value_differs", D("6120.50"), "open")
    headers = await admin_headers_for(w.co.id)
    r = await client.patch(f"/api/v1/rental-payments/review/{q.id}", headers=headers,
                           json={"action": "keep", "note": "Agreed with the guest"})
    assert r.status_code == 200 and (r.json()["status"], r.json()["resolution_note"]) == ("dismissed", "Agreed with the guest")
    # The same figures from another copy: no second question.
    read = (await w.all(RentalDocumentRead))[0]
    await w.db.delete(read)
    await w.db.commit()
    await w.drop(doc.payout(w.listing, MARCH, stays, "de"))
    assert [x.status for x in await w.reviews()] == ["dismissed"]
    await w.db.refresh(a)
    assert a.booking_value == D("7000.00")


async def test_apply_writes_the_proposed_value(world, client, admin_headers_for):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "7000.00")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    [q] = await w.reviews()
    r = await client.patch(f"/api/v1/rental-payments/review/{q.id}", headers=await admin_headers_for(w.co.id),
                           json={"action": "apply"})
    assert r.status_code == 200
    await w.db.refresh(a)
    assert a.booking_value == D("6120.50")


async def test_a_platform_surcharge_is_no_difference(world):
    """The commission is a plain percentage of our value, so the value is right
    whatever the platform put on top for the guest."""
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6000.00")
    amounts = [D("6010.00"), D("-900.00"), D("-120.00"), D("-153.00"), D("4837.00")]
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), amounts)]))
    assert await w.reviews() == []


async def test_nothing_is_asked_about_the_time_before_the_start(world):
    w = await world(**{rd.FROM_KEY: "2033-04-01"})
    a = await w.booking(date(2033, 3, 5), 3, "7000.00")
    [r] = await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    assert r.status == "filed" and len(await w.all(RentalPayment)) == 1
    assert await w.reviews() == []


# ── Whose document ───────────────────────────────────────────────


async def test_a_document_of_another_company_is_refused_without_naming_it(world):
    mine, other = await world(), await world()
    a = await other.booking(date(2033, 3, 5), 3, "6120.50")
    foreign = doc.payout(other.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)])
    nobody = doc.payout(_number(8), MARCH, [("7000000000", a.check_in, a.check_out, date(2033, 3, 10), "7k3MqRtZbWxLcD9F", "", FIVE)])
    [r] = await mine.drop(foreign)
    [s] = await mine.drop(nobody)
    assert r.status == s.status == "refused" and r.attention == s.attention and r.tenant_id is None
    for w in (mine, other):
        assert not await w.all(RentalPayment) and not await w.all(RentalDocumentRead)


async def test_the_company_comes_from_the_document_not_from_the_order(world):
    one, two = await world(), await world()
    a = await two.booking(date(2033, 3, 5), 3, "6120.50")
    [r] = await one.drop(doc.payout(two.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]),
                         allowed=[one.co.id, two.co.id])
    assert r.tenant_id == two.co.id and not await one.all(RentalPayment)


async def test_an_unknown_file_is_answered_and_not_kept(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    results = await w.drop(b"holiday photo", doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]),
                           doc.pdf("A letter"))
    assert sorted(r.status for r in results) == ["filed", "unknown", "unknown"]
    assert len(await w.all(RentalDocumentRead)) == 1


async def test_a_document_that_does_not_add_up_is_not_used(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    w.unit.booking_com_ref = w.listing
    await w.db.commit()
    [r] = await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)], total=D("1.00")))
    assert r.status == "unreadable" and "Nothing of it was used" in r.attention[0]
    assert not await w.all(RentalPayment) and not await w.all(AccountingFiling)


# ── Archives ─────────────────────────────────────────────────────


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_an_archive_is_opened_once_and_only_for_documents():
    found, refused = intake.unpack([("all.zip", _zip({
        "../../etc/one.pdf": b"%PDF-1", "__MACOSX/one.pdf": b"x", "inner.zip": _zip({"a.pdf": b"x"}),
        "run.exe": b"MZ", "sub/two.csv": b"a,b"}))])
    assert found == [("all.zip: one.pdf", b"%PDF-1"), ("all.zip: two.csv", b"a,b")]
    assert sorted(r.name for r in refused) == ["all.zip: inner.zip", "all.zip: run.exe"]
    assert all(r.status == "refused" for r in refused)
    assert "inside an archive" in refused[0].attention[0]


def test_an_archive_cannot_be_larger_than_it_says(monkeypatch):
    monkeypatch.setattr(intake, "MAX_TOTAL_BYTES", 1000)
    found, refused = intake.unpack([("z.zip", _zip({"a.pdf": b"0" * 600, "b.pdf": b"0" * 600}))])
    assert len(found) == 1 and "100 MB" in refused[0].attention[0]
    monkeypatch.setattr(intake.accounting_filing, "MAX_UPLOAD_BYTES", 500)
    asked = []
    read = zipfile.ZipExtFile.read
    monkeypatch.setattr(zipfile.ZipExtFile, "read", lambda self, n=-1: asked.append(n) or read(self, n))
    found, refused = intake.unpack([("z.zip", _zip({"a.pdf": b"0" * 600}))])
    assert not found and "25 MB" in refused[0].attention[0]
    assert asked == [501]  # never unpacked whole to find out
    found, refused = intake.unpack([("z.zip", _zip({f"{n}.pdf": b"x" for n in range(60)}))])
    assert len(found) == 50 and len(refused) == 10
    assert intake.unpack([("broken.zip", b"PK\x03\x04nope")])[1][0].status == "refused"


# ── Rows for the books ───────────────────────────────────────────


async def test_one_statement_closes_every_payout_row_it_covers(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    b = await w.booking(date(2033, 3, 9), 3, "11500.00")
    c = await w.booking(date(2033, 3, 20), 3, "11500.00")
    one = await w.expected("bk_payout", "p1", date(2033, 3, 10), booking_ids=[a.id], property_id=w.unit.id)
    two = await w.expected("bk_payout", "p2", date(2033, 3, 17), booking_ids=[b.id], property_id=w.unit.id)
    three = await w.expected("bk_payout", "p3", date(2033, 3, 24), booking_ids=[c.id], property_id=w.unit.id)
    [r] = await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE), _stay(b, date(2033, 3, 17), MORE)]))
    for row in (one, two, three):
        await w.db.refresh(row)
    assert [x.status for x in (one, two, three)] == ["filed", "filed", "open"]
    assert one.filing_id == two.filing_id is not None
    assert "2 expected documents closed" in r.done


async def test_a_document_uploaded_on_its_row_is_known_and_still_used(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    row = await w.expected("bk_payout", f"bk_payout:2033-03:{w.unit.id}", date(2033, 3, 31), booking_ids=[a.id], property_id=w.unit.id)
    report = await w.expected("airbnb_report", "airbnb_report:2033-03", date(2033, 3, 31))
    for doc_row in (row, report):
        await rd.upload(w.db, doc_row, filename="x.pdf", data=b"%PDF old", user_id=w.user.id)
    results = await w.drop(
        doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)], "de"),
        doc.airbnb_report(MARCH, date(2033, 3, 31), D("0.00"), D("0.00"), w.account[-4:], "en"))
    assert [r.status for r in results] == ["known", "known"]
    assert all("no second copy" in r.done[0] for r in results)
    assert len(await w.all(AccountingFiling)) == 2
    assert [p.fee for p in await w.all(RentalPayment)] == [D("1116.45")]


async def test_a_row_planned_after_its_document_closes_on_the_next_pass(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    rows = {r.rule: r for r in await w.all(RentalExpectedDocument)}
    assert rows["bk_payout"].status == "filed"
    # A person who reopens it means it.
    await rd.reopen(w.db, rows["bk_payout"])
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    assert {r.rule: r.status for r in await w.all(RentalExpectedDocument)}["bk_payout"] == "open"



# ── Airbnb ───────────────────────────────────────────────────────


async def test_an_airbnb_fee_lands_on_the_payment_and_on_its_share(world):
    from app.services import profit_loss  # noqa: F401  (the other reader of the fee)
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6000.00", channel="airbnb")
    p = await w.payment("airbnb_payout", date(2033, 3, 6), "5000.00", a, booking_ref=a.channel_ref, origin="mail")
    fees = doc.airbnb_fees([(a.channel_ref, a.check_in, D("869.57"), D("130.43"), False)])
    [r] = await w.drop(fees)
    await w.db.refresh(p)
    [share] = await w.all(RentalPaymentAllocation)
    assert (p.amount_gross, p.fee, p.amount_net) == (D("6000.00"), D("1000.00"), D("5000.00"))
    assert (share.amount, share.fee) == (D("6000.00"), D("1000.00"))
    money = await rp.money_for(w.db, a, TODAY)
    assert money.fees == p.fee  # the booking page and profit and loss agree
    assert await w.reviews() == [] and r.status == "filed"


async def test_a_fee_invoice_before_its_payout_waits_for_it(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6000.00", channel="airbnb")
    await w.drop(doc.airbnb_fees([(a.channel_ref, a.check_in, D("869.57"), D("130.43"), False)]))
    p = await w.payment("airbnb_payout", date(2033, 3, 6), "5000.00", a, booking_ref=a.channel_ref, origin="mail")
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    await w.db.refresh(p)
    assert p.fee == D("1000.00")


async def test_a_night_paid_by_card_belongs_to_the_value(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "7500.00", channel="airbnb")
    await w.payment("airbnb_payout", date(2033, 3, 6), "5000.00", a, booking_ref=a.channel_ref, origin="mail")
    await w.payment("paybridge_card", date(2033, 3, 7), "1500.00", a)
    await w.drop(doc.airbnb_fees([(a.channel_ref, a.check_in, D("869.57"), D("130.43"), False)]))
    assert await w.reviews() == []


async def test_a_cent_of_rounding_is_not_proposed(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "5500.00", channel="airbnb")
    await w.payment("airbnb_payout", date(2033, 3, 6), "4999.99", a, booking_ref=a.channel_ref, origin="mail")
    [r] = await w.drop(doc.airbnb_fees([(a.channel_ref, a.check_in, D("869.57"), D("130.43"), False)]))
    [q] = await w.reviews()
    assert q.proposed_value == D("6000.00") and q.message in r.attention[0]


async def test_the_airbnb_report_checks_the_month(world):
    w = await world()
    await w.payment("airbnb_payout", date(2033, 3, 6), "5000.00")
    tail = w.account[-4:]
    [ok] = await w.drop(doc.airbnb_report(MARCH, date(2033, 3, 31), D("6000.00"), D("1000.00"), tail))
    assert "agree with the report" in ok.done[0] and ok.filed_as.endswith("/ABNB_Report_2033-03.pdf")
    [off] = await w.drop(doc.airbnb_report(date(2033, 2, 1), date(2033, 2, 28), D("600.00"), D("100.00"), tail))
    assert "500.00" in off.attention[0] and [q.kind for q in await w.reviews()] == ["payout_differs"]


# ── Commission invoice ───────────────────────────────────────────


def _commission(w: World, sales: str, parts: list[str], netted=True, lang="en") -> bytes:
    return doc.commission(w.listing, _number(10), date(2033, 4, 3), MARCH, date(2033, 3, 31), D(sales),
                          [D(p) for p in parts], lang, netted)


async def test_a_commission_kept_from_the_payouts_is_checked_and_filed(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    row = await w.expected("bk_commission", f"bk_commission:2033-03:{w.unit.id}", date(2033, 4, 3), property_id=w.unit.id)
    results = await w.drop(_commission(w, "6120.50", ["842.30", "128.53", "145.62"]),
                           doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    assert [r.status for r in results] == ["filed", "filed"]  # the payout teaches the listing first
    invoice = results[1]
    assert "agrees with the payouts of March 2033" in " ".join(invoice.done)
    assert "/04_April/02_Purchase_Invoices_Expenses_Creditors/BK_Commission_2033-03_" in invoice.filed_as
    await w.db.refresh(row)
    assert row.status == "filed" and await w.reviews() == [] and not await w.all(IncomingInvoice)


async def test_a_stay_we_collect_for_explains_the_rest_of_the_invoice(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.booking(date(2033, 3, 12), 2, "4000.00", collection="we_collect")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    # 10 120.50 at one rate; the part on the collected stay was kept by nobody.
    rate = D("842.30") / D("6120.50")
    commission = (D("10120.50") * rate).quantize(D("0.01"))
    vat = ((commission + D("128.53")) * D("0.15")).quantize(D("0.01"))
    await w.drop(_commission(w, "10120.50", [str(commission), "128.53", str(vat)]))
    assert await w.reviews() == []


async def test_a_commission_that_fits_nothing_is_a_question(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    await w.drop(_commission(w, "9000.00", ["1350.00", "189.00", "230.85"]))
    assert [q.kind for q in await w.reviews()] == ["invoice_total_differs"]


async def test_a_commission_nobody_deducted_becomes_one_draft_in_finance(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    invoice = _commission(w, "6120.50", ["918.08", "128.53", "156.99"], netted=True)
    await w.drop(doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE[:1])]))
    [r] = await w.drop(invoice)
    await w.drop(invoice)
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    # The statement shows that nothing was kept, whatever the invoice's text says.
    [draft] = await w.all(IncomingInvoice)
    assert (draft.amount, draft.status, draft.due_date) == (D("1203.60"), "draft", date(2033, 4, 16))
    assert "draft in Finance" in " ".join(r.done) and await w.reviews() == []


# ── Pro forma ────────────────────────────────────────────────────


async def test_a_pro_forma_is_compared_and_never_filed(world):
    w = await world()
    a = await w.booking(date(2033, 3, 8), 2, "3620.00", channel="direct", collection="we_collect", guest="Érin Example")
    args = ("Erin Example", date(2033, 3, 8), date(2033, 3, 10))
    [same] = await w.drop(doc.proforma(*args, D("3620.00"), account=w.account))
    assert same.status == "read" and same.done == [f"Agrees with #{a.id}"]
    [days] = await w.drop(doc.proforma(args[0], date(2033, 3, 9), args[2], D("3620.00"), account=w.account))
    [total] = await w.drop(doc.proforma(*args, D("5000.00"), account=w.account))
    assert days.attention and total.attention
    assert [q.kind for q in await w.reviews()] == ["dates_differ", "value_differs"]
    # Days and amount together are two questions: answering one leaves the other.
    [both] = await w.drop(doc.proforma(args[0], date(2033, 3, 9), args[2], D("4000.00"), account=w.account))
    assert len(both.attention) == 1 and "4,000.00" in both.attention[0] and "09 Mar" in both.attention[0]
    worth, when = (await w.reviews())[2:]
    assert (worth.kind, worth.proposed_value, when.kind) == ("value_differs", D("4000.00"), "dates_differ")
    assert "Mar" not in worth.message and "4,000.00" not in when.message
    assert not await w.all(AccountingFiling) and not await w.all(RentalPayment)


# ── Bank: pure ───────────────────────────────────────────────────


def _net(cards: list[tuple[str, str]]) -> D:
    fee = (sum(D(a) * D(r) for a, r in cards) + D("3.00")) * D("1.15")
    return (sum(D(a) for a, _ in cards) - fee).quantize(D("0.01"))


def test_the_cards_behind_a_transfer_come_out_of_its_fee():
    amounts = [D("4100.00"), D("11300.00"), D("2750.00"), D("6400.00")]
    net = _net([("11300.00", "0.0325"), ("2750.00", "0.0275")])
    [s] = bank.solve_transfer(net, amounts)
    assert s.cards == (1, 2) and sum(s.fees) == D("14050.00") - net
    assert bank.solve_transfer(net + 1, amounts) == []


def test_two_equal_cards_are_two_solutions():
    amounts = [D("4100.00"), D("4100.00")]
    assert len(bank.solve_transfer(_net([("4100.00", "0.0295")]), amounts)) == 2


@pytest.mark.parametrize("text,guest,hit", [
    ("CREDIT TRANSFER ERIN EXAM", "Erin Example", True), ("ÉRIN EXAMPLE 2 NIGHTS", "Erin Example", True),
    ("ERIN OTHER", "Erin Example", False), ("ERI EXA", "Erin Example", False), ("EXAMPLE SUPPLIES", "Erin Example", False),
    ("CASH DEPOSIT", "Erin", False), ("", "Erin Example", False),
])
def test_a_bank_text_names_a_guest_only_with_two_words(text, guest, hit):
    assert bank.names_guest(text, guest) is hit


# ── Bank: with the ledger ────────────────────────────────────────


START, END = date(2033, 2, 21), date(2033, 3, 20)
OPENING = D("1000.00")


def _bank(w: World, ledger: doc.Ledger, form="monthly", start=START, end=END, opening=OPENING) -> bytes:
    account = f"0000{w.account}000"
    if form == "monthly":
        return doc.bank_monthly(ledger, opening, start, end, account=account)
    if form == "multi":
        return doc.bank_multi(ledger, opening, start, end, account=account)
    return doc.bank_list(ledger, opening, start, end, account=account)


async def test_the_bank_proves_payout_transfer_and_guest_payment(world):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    c = await w.booking(date(2033, 3, 8), 1, "4100.00", channel="direct", collection="we_collect", guest="Carl Card")
    e = await w.booking(date(2033, 3, 9), 1, "3620.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    card = await w.payment("paybridge_card", date(2033, 3, 8), "4100.00", c, origin="mail")
    eft = await w.payment("eft", date(2033, 3, 9), "3620.00", e)
    net = _net([("4100.00", "0.0295")])
    ledger = [
        (date(2033, 3, 9), D("3620.00"), "CREDIT TRANSFER", "EVE TRANSFER"),
        (date(2033, 3, 10), D("5004.05"), "INTERBANK CREDIT TRANSFER", f"NO.7K3MQRTZBWXLCD9F/ID.{w.listing}"),
        (date(2033, 3, 11), net, "CREDIT TRANSFER", "NIGHTSB 1000007"),
        (date(2033, 3, 12), D("-500.00"), "IB PAYMENT TO", "A Supplier"),
    ]
    results = await w.drop(_bank(w, ledger), doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]))
    statement = results[1]
    assert statement.attention == [] and len([d for d in statement.done if "for #" in d]) == 3
    lines = {t.id: t for t in await w.all(BankTransactionRaw)}
    rows = {p.source: p for p in await w.all(RentalPayment)}
    for source, amount in (("booking_payout", D("5004.05")), ("nb_transfer", net), ("eft", D("3620.00"))):
        assert rows[source].state == "bank_confirmed" and lines[rows[source].bank_transaction_id].amount == amount
    transfer = rows["nb_transfer"]
    await w.db.refresh(card)
    await w.db.refresh(eft)
    assert (transfer.external_id, transfer.amount_gross, transfer.fee) == ("1000007", D("4100.00"), D("4100.00") - net)
    assert card.settled_by_payment_id == transfer.id and card.fee == transfer.fee and card.state == "bank_confirmed"
    money = await rp.money_for(w.db, c, TODAY)
    assert money.fees == transfer.fee and money.paid == D("4100.00")  # the fee counts once, the card once
    assert await w.reviews() == []


async def test_overlapping_statements_keep_each_line_once(world):
    w = await world()
    ledger = [(date(2033, 3, 1), D("10.00"), "CREDIT TRANSFER", "A"), (date(2033, 3, 1), D("-10.00"), "IB PAYMENT TO", "B"),
              (date(2033, 3, 1), D("10.00"), "CREDIT TRANSFER", "C"), (date(2033, 3, 5), D("5.00"), "CREDIT TRANSFER", "D")]
    await w.drop(_bank(w, ledger[:3]))
    [r] = await w.drop(_bank(w, ledger, "multi", end=date(2033, 3, 31)))
    assert r.done[0] == "1 of 4 lines are new"
    assert len(await w.all(BankTransactionRaw)) == 4
    [again] = await w.drop(_bank(w, ledger, "list"))
    assert again.done[0] == "All 3 lines were known already"


async def test_a_transfer_two_cards_could_explain_is_asked_not_guessed(world):
    w = await world()
    for guest in ("One Guest", "Two Guest"):
        b = await w.booking(date(2033, 3, 8), 1, "4100.00", channel="direct", collection="we_collect", guest=guest)
        await w.payment("paybridge_card", date(2033, 3, 8), "4100.00", b, origin="mail")
    [r] = await w.drop(_bank(w, [(date(2033, 3, 11), _net([("4100.00", "0.0295")]), "CREDIT TRANSFER", "NIGHTSB 1000008")]))
    assert [q.kind for q in await w.reviews()] == ["transfer_unsolved"] and r.attention
    assert {p.source for p in await w.all(RentalPayment)} == {"paybridge_card"}


async def test_an_unsolved_transfer_is_solved_when_its_card_comes(world):
    w = await world()
    await w.drop(_bank(w, [(date(2033, 3, 11), _net([("4100.00", "0.0295")]), "CREDIT TRANSFER", "NIGHTSB 1000009")]))
    b = await w.booking(date(2033, 3, 8), 1, "4100.00", channel="direct", collection="we_collect")
    await w.payment("paybridge_card", date(2033, 3, 8), "4100.00", b, origin="mail")
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    [q] = await w.reviews("transfer_unsolved")
    assert q.status == "done" and "nb_transfer" in {p.source for p in await w.all(RentalPayment)}


async def test_a_guest_known_by_first_name_is_asked_about_across_the_start(world):
    w = await world(**{rd.FROM_KEY: "2033-03-10"})
    b = await w.booking(date(2033, 4, 9), 2, "5000.00", channel="direct", collection="we_collect", guest="Evelyn")
    p = await w.payment("eft", date(2033, 3, 11), "5000.00", b)          # recorded after the start,
    other = await w.booking(date(2033, 4, 1), 2, "900.00", channel="direct", collection="we_collect", guest="Evelyn")
    await w.payment("eft", date(2033, 3, 11), "900.00", other)
    await w.drop(_bank(w, [(date(2033, 3, 8), D("4950.00"), "INWARD", "EVELYN TRANSF")]))  # paid before it
    [q] = await w.reviews()
    assert (q.kind, q.payment_id) == ("bank_amount_differs", p.id)
    [r] = await w.drop(doc.proforma("Evelyn Transfer", b.check_in, b.check_out, D("5000.00"), account=w.account))
    assert r.done == [f"Agrees with #{b.id}"]


async def _amount_question(w: World) -> tuple[RentalPayment, RentalPaymentReview]:
    b = await w.booking(date(2033, 3, 9), 2, "5000.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    p = await w.payment("eft", date(2033, 3, 9), "5000.00", b)
    await w.drop(_bank(w, [(date(2033, 3, 11), D("4950.00"), "CREDIT TRANSFER", "EVE TRANSF 2 NIGHTS")]))
    [q] = await w.reviews()
    assert (q.kind, q.proposed_value) == ("bank_amount_differs", D("4950.00"))
    await w.db.refresh(p)
    assert (p.amount_gross, p.state) == (D("5000.00"), "announced")  # typed: not touched
    return p, q


async def test_use_bank_amount_takes_amount_and_day(world, client, admin_headers_for):
    w = await world()
    p, q = await _amount_question(w)
    r = await client.patch(f"/api/v1/rental-payments/review/{q.id}", headers=await admin_headers_for(w.co.id),
                           json={"action": "apply"})
    assert r.status_code == 200, r.text
    await w.db.refresh(p)
    [share] = await w.all(RentalPaymentAllocation)
    assert (p.amount_gross, p.paid_on, p.state, share.amount) == (D("4950.00"), date(2033, 3, 11), "bank_confirmed", D("4950.00"))


async def test_keep_as_is_ticks_the_payment_and_does_not_ask_again(world, client, admin_headers_for):
    w = await world()
    p, q = await _amount_question(w)
    r = await client.patch(f"/api/v1/rental-payments/review/{q.id}", headers=await admin_headers_for(w.co.id),
                           json={"action": "keep", "note": "Bank charges"})
    assert r.status_code == 200
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    await w.db.refresh(p)
    assert (p.amount_gross, p.state) == (D("5000.00"), "bank_confirmed") and p.bank_transaction_id
    assert [x.status for x in await w.reviews()] == ["dismissed"]


async def test_a_proven_tick_shows_its_line_and_is_no_switch(world, client, admin_headers_for):
    w = await world()
    b = await w.booking(date(2033, 3, 9), 1, "3620.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    p = await w.payment("eft", date(2033, 3, 9), "3620.00", b)
    await w.drop(_bank(w, [(date(2033, 3, 10), D("3620.00"), "CREDIT TRANSFER", "EVE TRANSFER")]))
    headers = await admin_headers_for(w.co.id)
    [line] = (await client.get(f"/api/v1/bookings/{b.id}/payments", headers=headers)).json()["payments"]
    assert (line["bank_line_on"], line["bank_line_amount"]) == ("2033-03-10", "3620.00")
    r = await client.patch(f"/api/v1/rental-payments/{p.id}", headers=headers, json={"state": "announced"})
    assert r.status_code == 409
    assert (await client.delete(f"/api/v1/rental-payments/{p.id}", headers=headers)).status_code == 204
    assert [t.status for t in await w.all(BankTransactionRaw)] == ["pending"]


async def test_an_unexplained_line_needs_finance(world, client, admin_headers, tenants):
    w = await world()
    b = await w.booking(date(2033, 3, 9), 2, "800.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    [r] = await w.drop(_bank(w, [(date(2033, 3, 11), D("800.00"), "CREDIT TRANSFER", "SECRET LOAN")]), bank_rights=False)
    assert "SECRET" not in str(vars(r)) and "1 bank line needs somebody" in r.attention[0]
    [q] = await w.reviews("bank_in_unknown")
    without = await create_user_with_modules(client, admin_headers, w.co.id, f"rf5a{_n()}@example.com", {"rentals": "manage"})
    owner = await create_user_with_modules(client, admin_headers, w.co.id, f"rf5b{_n()}@example.com",
                                           {"rentals": "manage", "finance": "manage"})
    for path in ("/api/v1/rental-payments/todo", "/api/v1/rental-payments/review"):
        assert "SECRET" not in (await client.get(path, headers=without)).text
        assert "SECRET" in (await client.get(path, headers=owner)).text
    assert "1 bank line needs somebody" in (await client.get("/api/v1/rental-payments/todo", headers=without)).text
    base = f"/api/v1/rental-payments/review/{q.id}"
    assert (await client.patch(base, headers=without, json={"action": "keep"})).status_code == 404
    assert (await client.get(f"{base}/stays", headers=without)).status_code == 404
    assert (await client.post(f"{base}/assign", headers=without, json={"booking_id": b.id})).status_code == 404

    choices = (await client.get(f"{base}/stays", headers=owner)).json()
    assert [c["booking_id"] for c in choices] == [b.id]
    done = await client.post(f"{base}/assign", headers=owner, json={"booking_id": b.id})
    assert done.status_code == 200 and D(done.json()["paid"]) == D("800.00")
    assert (await client.post(f"{base}/assign", headers=owner, json={"booking_id": b.id})).status_code in (409, 404)
    [p] = await w.all(RentalPayment)
    assert (p.source, p.state, p.origin) == ("eft", "bank_confirmed", "bank")


async def test_not_a_stay_is_remembered_for_the_same_payer(world, client, admin_headers_for):
    w = await world()
    await w.drop(_bank(w, [(date(2033, 3, 11), D("800.00"), "CREDIT TRANSFER", "TENANT RENT 0311")]))
    [q] = await w.reviews()
    await client.patch(f"/api/v1/rental-payments/review/{q.id}", headers=await admin_headers_for(w.co.id), json={"action": "dismiss"})
    await w.drop(_bank(w, [(date(2033, 3, 25), D("850.00"), "CREDIT TRANSFER", "TENANT RENT 0325")],
                       start=date(2033, 3, 21), end=date(2033, 4, 20), opening=D("1800.00")), today=date(2033, 4, 25))
    assert len(await w.reviews()) == 1


async def test_only_a_complete_month_closes_the_statement_row(world):
    w = await world()
    row = await w.expected("bank_statement", "bank_statement:2033-03", date(2033, 3, 21), owner_role="bank")
    ledger = [(date(2033, 2, 25), D("100.00"), "CREDIT TRANSFER", "A"), (date(2033, 3, 4), D("-70.00"), "IB PAYMENT TO", "B"),
              (date(2033, 3, 15), D("50.00"), "CREDIT TRANSFER", "C"), (date(2033, 4, 2), D("20.00"), "CREDIT TRANSFER", "D")]
    [r] = await w.drop(_bank(w, ledger, "list", end=date(2033, 4, 5)))
    await w.db.refresh(row)
    assert row.status == "open" and "70.00 of money out" in " ".join(r.attention)
    [full] = await w.drop(_bank(w, ledger, "multi", end=date(2033, 4, 5)))
    await w.db.refresh(row)
    assert row.status == "filed", full.attention


async def test_a_payout_that_never_reached_the_bank_is_reported_once(world):
    w = await world()
    a = await w.booking(date(2033, 3, 1), 3, "6120.50")
    await w.payment("booking_payout", date(2033, 3, 5), "6120.50", a, fee=D("1116.45"), amount_net=D("5004.05"))
    statement = _bank(w, [(date(2033, 3, 2), D("-5.00"), "FEE: X", "A"), (date(2033, 3, 18), D("-5.00"), "FEE: X", "B")])
    await w.drop(statement)
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    assert [q.kind for q in await w.reviews()] == ["payout_missing"]


# ── Mail ─────────────────────────────────────────────────────────


BANK_SENDER = "statements@standardbank.co.za"


async def _mail(w: World, root, data: bytes, sender: str, name: str = "statement.pdf"):
    m, att = await _mail_with_pdf(w.db, w.co.id, root, sender=sender, subject="Your statement", filename=name,
                                  text="x", received=datetime(2033, 3, 22, 8))
    (root / "att" / att.file_path).write_bytes(data)
    return m


def _locked(data: bytes, password: str) -> bytes:
    import fitz
    return fitz.open(stream=data, filetype="pdf").tobytes(
        encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)


async def test_a_mailed_statement_counts_only_when_it_is_protected(world, filing_on, caplog):  # noqa: F811
    w = await world()
    b = await w.booking(date(2033, 3, 9), 1, "3620.00", channel="direct", collection="we_collect", guest="Eve Transfer")
    p = await w.payment("eft", date(2033, 3, 9), "3620.00", b)
    statement = _bank(w, [(date(2033, 3, 9), D("3620.00"), "CREDIT TRANSFER", "EVE TRANSFER")])
    await _mail(w, filing_on, statement, BANK_SENDER)                       # anybody can write this
    await _mail(w, filing_on, _locked(statement, w.account), "x@example.com", "b.pdf")  # not the bank
    await rd.reconcile(w.db, TODAY, only=[w.co.id])
    await w.db.refresh(p)
    assert p.state == "announced" and not await w.all(BankTransactionRaw)
    await _mail(w, filing_on, _locked(statement, w.co.registration_no), BANK_SENDER, "c.pdf")
    for _ in range(2):
        await rd.reconcile(w.db, TODAY, only=[w.co.id])
    await w.db.refresh(p)
    assert p.state == "bank_confirmed" and len(await w.all(BankTransactionRaw)) == 1
    filings = await w.all(AccountingFiling)
    assert [f.target.rsplit("/", 1)[-1] for f in filings] == ["Statement_2033-03-20_No11.pdf"]
    assert w.co.registration_no not in caplog.text and w.account not in caplog.text


async def test_a_company_without_rentals_gets_its_statement_filed_and_no_questions(
    db, admin_user, fern42_user, filing_on,  # noqa: F811
):
    co = await _company(db, admin_user, fern42_user)
    co.bank_account_number, co.registration_no = f"0{_number(9)}", "2033/654321/07"
    await db.commit()
    w = World(db, co, None, admin_user)
    statement = _bank(w, [(date(2033, 3, 9), D("3620.00"), "CREDIT TRANSFER", "SOMEBODY")])
    await _mail(w, filing_on, _locked(statement, w.account), BANK_SENDER)
    await rd.reconcile(db, TODAY, only=[co.id])
    assert len(await w.all(BankTransactionRaw)) == 1 and len(await w.all(AccountingFiling)) == 1
    assert await w.reviews() == [] and not await w.all(RentalExpectedDocument)


async def test_a_mailed_commission_invoice_is_filed_once(world, filing_on):  # noqa: F811
    w = await world()
    await w.booking(date(2033, 3, 5), 3, "6120.50")
    data = _commission(w, "6120.50", ["842.30", "128.53", "145.62"])
    number = intake.reader.recognise(data).number
    await _mail(w, filing_on, data, "noreply@booking.com", f"invoice-{number}.pdf")
    for _ in range(2):
        await rd.reconcile(w.db, TODAY, only=[w.co.id])
    assert len(await w.all(AccountingFiling)) == 1
    [row] = [r for r in await w.all(RentalExpectedDocument) if r.rule == "bk_commission"]
    assert (row.status, row.doc_ref) == ("filed", number)


# ── The route ────────────────────────────────────────────────────


async def test_drop_answers_per_file_and_holds_to_the_companies(world, client, admin_headers, tenants):
    w = await world()
    a = await w.booking(date(2033, 3, 5), 3, "6120.50")
    archive = _zip({"one.pdf": doc.payout(w.listing, MARCH, [_stay(a, date(2033, 3, 10), FIVE)]), "two.pdf": b"%PDF nothing"})
    files = [("files", ("all.zip", archive, "application/zip")), ("files", ("note.txt", b"hello", "text/plain"))]
    umber, _ = tenants
    stranger = await create_user_with_modules(client, admin_headers, umber.id, f"rf5c{_n()}@example.com", {"rentals": "manage"})
    r = await client.post("/api/v1/rental-documents/drop", headers=stranger, files=files)
    assert r.status_code == 200 and sorted(x["status"] for x in r.json()) == ["refused", "unknown", "unknown"]
    assert w.co.display_name not in r.text and not await w.all(RentalPayment)
    viewer = await create_user_with_modules(client, admin_headers, w.co.id, f"rf5d{_n()}@example.com", {"rentals": "view"})
    assert (await client.post("/api/v1/rental-documents/drop", headers=viewer, files=files)).status_code == 403
    nobody = await create_user_with_modules(client, admin_headers, w.co.id, f"rf5e{_n()}@example.com", {"mail": "manage"})
    assert (await client.post("/api/v1/rental-documents/drop", headers=nobody, files=files)).status_code == 403
    mine = await create_user_with_modules(client, admin_headers, w.co.id, f"rf5f{_n()}@example.com", {"rentals": "manage"})
    r = await client.post("/api/v1/rental-documents/drop", headers=mine, files=files)
    # The route takes the real day, and March 2033 is not over yet.
    assert sorted(x["status"] for x in r.json()) == ["read", "unknown", "unknown"]
    assert len(await w.all(RentalPayment)) == 1
