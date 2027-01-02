"""
RENT-FIN-2 (2026-12-03): the documents behind the rentals' money, their tasks,
filing from mail and by upload, and the CSV export.

The PDFs here are generated with the text layout measured on the channel
manager's and the platform's real invoices (`Invoice Date: dd/mm/yyyy`,
`Date:` / `Period:`); every value in them is invented. Dates sit in 2033 so no
other test's bookings fall into a planned month, and the planning tests use a
company of their own.
"""

import csv
import io
import itertools
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import fitz  # pymupdf
import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.core import config
from app.models.accounting_filing import AccountingFiling
from app.models.booking import Booking
from app.models.mail import Mail
from app.models.mail_attachment import MailAttachment
from app.models.property import Property
from app.models.rental_document import RentalDocumentTask, RentalExpectedDocument
from app.models.rental_payment import RentalPayment, RentalPaymentAllocation
from app.models.task import Task
from app.models.tenant import Tenant
from app.services import rental_documents as rd
from app.services import table_export as te
from tests.conftest import auth_headers, create_user_with_modules

_seq = itertools.count()
ROOT = "remote:Test Co/Accounting"


def _n() -> str:
    return f"{int(time.time() * 1000) % 10**6:06d}{next(_seq) % 1000:03d}"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture
def filing_on(monkeypatch, tmp_path):
    monkeypatch.setattr(config.settings, "accounting_outbox_path", str(tmp_path / "outbox"))
    monkeypatch.setattr(config.settings, "mail_attachments_dir", str(tmp_path / "att"))
    (tmp_path / "att").mkdir()
    return tmp_path


async def _company(db, admin_user, fern42_user, **extra) -> Tenant:
    t = Tenant(name=f"rf2_{_n()}", display_name="RF2 Test Co", settings={
        rd.OWNER_KEY: admin_user.id, rd.BANK_OWNER_KEY: fern42_user.id,
        rd.FROM_KEY: "2033-01-01", "accounting_root": ROOT, **extra,
    })
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return t


async def _property(db, tenant_id: int, parent_id: int | None = None) -> Property:
    p = Property(tenant_id=tenant_id, name=f"RF2 Unit {_n()}", type="studio", parent_id=parent_id)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


async def _booking(db, prop: Property, check_in: date, nights: int = 3, *,
                   channel: str = "booking_com", collection: str | None = "platform_collects",
                   status: str = "confirmed") -> Booking:
    b = Booking(property_id=prop.id, check_in=check_in, check_out=check_in + timedelta(days=nights),
                guest_name="Erin Example", channel=channel, collection=collection, status=status,
                booking_value=Decimal("3000.00"))
    db.add(b)
    await db.commit()
    await db.refresh(b)
    return b


def _pdf(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    y = 72
    for line in text.splitlines():
        page.insert_text((72, y), line)
        y += 14
    return doc.tobytes()


async def _mail_with_pdf(db, tenant_id: int, root: Path, *, sender: str, subject: str,
                         filename: str, text: str, received: datetime,
                         account: str = "box-one") -> tuple[Mail, MailAttachment]:
    m = Mail(tenant_id=tenant_id, account_key=account, imap_folder="INBOX",
             thread_id=f"rf2-{_n()}", subject=subject, from_addr=sender,
             to_addrs=["info@example.org"], body_text="see attachment", received_at=received,
             attachment_count=1)
    db.add(m)
    await db.flush()
    rel = f"{m.id}/{filename}"
    path = root / "att" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _pdf(text)
    path.write_bytes(data)
    att = MailAttachment(mail_id=m.id, file_path=rel, filename=filename,
                         mime_type="application/pdf", size_bytes=len(data))
    db.add(att)
    await db.commit()
    await db.refresh(m)
    await db.refresh(att)
    return m, att


async def _docs(db, tenant_id: int) -> list[RentalExpectedDocument]:
    return list((await db.exec(
        select(RentalExpectedDocument).where(RentalExpectedDocument.tenant_id == tenant_id)
        .order_by(RentalExpectedDocument.id).execution_options(populate_existing=True)
    )).all())


# ── Pure ─────────────────────────────────────────────────────────


def test_ref_of_reads_only_the_two_measured_names():
    assert rd.ref_of("N1234567.pdf") == "N1234567"
    assert rd.ref_of("invoice-1600000001.pdf") == "1600000001"
    assert rd.ref_of("statement-12345.pdf") is None
    assert rd.ref_of("Invoice_INV0001.pdf") is None


def test_upload_name_follows_the_convention():
    doc = RentalExpectedDocument(tenant_id=1, rule="bk_payout", dedupe_key="k", title="t",
                                 month=date(2033, 3, 1), file_day=date(2033, 3, 31), available_from=date(2033, 3, 10),
                                 due_on=date(2033, 3, 17))
    assert rd.upload_name(doc, "payout 8i07.pdf") == "BK_Payout_2033-03_payout 8i07.pdf"
    doc.rule = "bank_statement"
    assert rd.upload_name(doc, "../x/stmt.pdf") == "Statement_2033-03_stmt.pdf"


# ── Planning ─────────────────────────────────────────────────────


async def test_one_payout_statement_per_month_and_listing(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user)
    parent = await _property(db, co.id)
    studio_a = await _property(db, co.id, parent.id)
    studio_b = await _property(db, co.id, parent.id)
    # Out on Mon 7 March 2033 -> paid on Thursday 10 March; `c` a week later.
    a = await _booking(db, studio_a, date(2033, 3, 4))
    b = await _booking(db, studio_b, date(2033, 3, 5), nights=2)
    c = await _booking(db, studio_b, date(2033, 3, 11))
    guest_pays = await _booking(db, studio_a, date(2033, 3, 1), collection="we_collect")
    cancelled = await _booking(db, studio_b, date(2033, 3, 4), status="cancelled")

    specs = {s.key: s for s in await rd.plan(db, co, date(2033, 1, 1), date(2033, 4, 30))}
    payout = specs[f"bk_payout:2033-03:{parent.id}"]
    assert sorted(payout.booking_ids) == sorted([a.id, b.id, c.id])
    assert (payout.month, payout.file_day, payout.available_from, payout.due_on) == (
        date(2033, 3, 1), date(2033, 3, 31), date(2033, 4, 1), date(2033, 4, 10))
    assert not [s for s in await rd.plan(db, co, date(2033, 1, 1), date(2033, 3, 31)) if s.rule == "bk_payout"]
    # One commission invoice per check-out month and listed property, issued on the 3rd.
    commission = specs[f"bk_commission:2033-03:{parent.id}"]
    assert sorted(commission.booking_ids) == sorted([a.id, b.id, c.id, guest_pays.id])
    assert (commission.month, commission.available_from) == (date(2033, 3, 1), date(2033, 4, 3))
    assert cancelled.id not in payout.booking_ids + commission.booking_ids
    assert not any(guest_pays.id in s.booking_ids for s in specs.values() if s.rule == "bk_payout")


async def test_nothing_before_the_start_and_nothing_not_yet_due(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user, **{rd.FROM_KEY: "2033-05-01"})
    prop = await _property(db, co.id)
    await _booking(db, prop, date(2033, 4, 20))           # payout 28 April: before the start
    late = await _booking(db, prop, date(2033, 6, 20))    # payout in the future
    specs = await rd.plan(db, co, rd.docs_from(co), date(2033, 6, 1))
    assert not [s for s in specs if s.rule == "bk_payout"]
    assert not [s for s in specs if late.id in s.booking_ids]
    # The bank statement from the 21st of each month since the start.
    assert sorted(s.key for s in specs if s.rule == "bank_statement") == ["bank_statement:2033-05"]


async def test_airbnb_gets_one_report_per_finished_month(db, admin_user, fern42_user):
    """Airbnb has no document for a single payout, only a month's report, and
    that only once the month is over (the operator, 2026-12-19)."""
    co = await _company(db, admin_user, fern42_user)
    prop = await _property(db, co.id)
    a = await _booking(db, prop, date(2033, 3, 4), channel="airbnb")
    b = await _booking(db, prop, date(2033, 3, 20), channel="airbnb")

    async def reports(today: date) -> list[rd.Spec]:
        return [s for s in await rd.plan(db, co, date(2033, 1, 1), today) if s.rule == "airbnb_report"]

    assert await reports(date(2033, 3, 31)) == []
    [report] = await reports(date(2033, 4, 1))
    assert (report.rule, report.key) == ("airbnb_report", "airbnb_report:2033-03")
    assert report.booking_ids == [a.id, b.id]
    assert (report.file_day, report.available_from) == (date(2033, 3, 31), date(2033, 4, 1))

    # The fee invoices go by arrival, and come with it.
    [fees] = [s for s in await rd.plan(db, co, date(2033, 1, 1), date(2033, 4, 1)) if s.rule == "airbnb_fees"]
    assert (fees.key, sorted(fees.booking_ids)) == ("airbnb_fees:2033-03", sorted([a.id, b.id]))


async def test_the_month_is_the_one_the_money_came_in(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user)
    prop = await _property(db, co.id)
    b = await _booking(db, prop, date(2033, 3, 24))  # expected on 31 March
    paid = RentalPayment(tenant_id=co.id, source="booking_payout", external_id=f"rf2-{_n()}",
                         paid_on=date(2033, 4, 1), amount_gross=Decimal("500.00"), currency="XXX",
                         state="announced", origin="manual")
    await rd.reconcile(db, date(2033, 4, 2), only=[co.id])
    assert [d.dedupe_key for d in await _docs(db, co.id) if d.rule == "bk_payout"] == [f"bk_payout:2033-03:{prop.id}"]
    db.add(paid)
    await db.flush()
    db.add(RentalPaymentAllocation(tenant_id=co.id, payment_id=paid.id, booking_id=b.id, amount=Decimal("500.00")))
    await db.commit()
    await rd.reconcile(db, date(2033, 5, 2), only=[co.id])
    assert [d.dedupe_key for d in await _docs(db, co.id) if d.rule == "bk_payout"] == [f"bk_payout:2033-04:{prop.id}"]


async def test_what_is_no_longer_asked_for_goes_away(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user)
    prop = await _property(db, co.id)
    gone = await _booking(db, prop, date(2033, 3, 4))

    def row(rule: str, key: str, **extra) -> RentalExpectedDocument:
        return RentalExpectedDocument(tenant_id=co.id, rule=rule, dedupe_key=key, title=key, month=date(2033, 3, 1),
                                      file_day=date(2033, 3, 5), available_from=date(2033, 3, 5),
                                      due_on=date(2033, 3, 12), **extra)
    db.add_all([row("airbnb_payout", "airbnb_payout:1"), row("nb_recon", "nb_recon:2033-03"),
                row("bk_payout", f"bk_payout:2033-03-10:{prop.id}"),
                row("bk_payout", f"bk_payout:2033-03-17:{prop.id}", note="asked the platform"),
                row("bk_commission", "mail:bk_commission:1"), row("nb_recon", "nb_recon:2033-02", status="done")])
    await db.commit()
    await rd.reconcile(db, date(2033, 4, 5), only=[co.id])
    left = {d.dedupe_key: d.status for d in await _docs(db, co.id)}
    assert left.pop(f"bk_payout:2033-03:{prop.id}") == "open"
    assert {k: v for k, v in left.items() if k.startswith(("airbnb", "nb_", "mail", "bk_payout"))} == {
        f"bk_payout:2033-03-17:{prop.id}": "done", "mail:bk_commission:1": "open", "nb_recon:2033-02": "done"}
    gone.status = "cancelled"
    await db.commit()
    await rd.reconcile(db, date(2033, 4, 5), only=[co.id])
    assert f"bk_payout:2033-03:{prop.id}" not in {d.dedupe_key for d in await _docs(db, co.id)}


def test_first_run_sets_the_start_and_keeps_it():
    t = Tenant(name="x", display_name="X", settings={})
    assert rd.ensure_docs_from(t, date(2033, 12, 3)) == date(2033, 12, 1)
    assert rd.ensure_docs_from(t, date(2034, 2, 9)) == date(2033, 12, 1)


async def test_card_month_brings_the_processor_invoice(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user)
    await _property(db, co.id)
    db.add(RentalPayment(tenant_id=co.id, source="paybridge_card", external_id=f"rf2-{_n()}",
                         paid_on=date(2033, 2, 14), amount_gross=Decimal("500.00"), currency="XXX",
                         state="announced", origin="mail"))
    await db.commit()
    keys = {s.key for s in await rd.plan(db, co, date(2033, 1, 1), date(2033, 3, 1))}
    assert "paybridge_inv:2033-02" in keys and "paybridge_inv:2033-01" not in keys
    assert not [k for k in keys if k.startswith("nb_recon")]  # dropped, scope sync 2027-01-01


# ── The pass and its tasks ───────────────────────────────────────


async def _tasks(db, tenant_id: int) -> dict[tuple, Task]:
    rows = (await db.exec(select(RentalDocumentTask).where(RentalDocumentTask.tenant_id == tenant_id)
                          .execution_options(populate_existing=True))).all()
    return {(r.month, r.user_id): await db.get(Task, r.task_id, populate_existing=True) if r.task_id else None
            for r in rows}


async def test_one_task_per_month_and_person(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user)
    prop = await _property(db, co.id)
    await _booking(db, prop, date(2033, 1, 10))
    january = date(2033, 1, 1)
    await rd.reconcile(db, date(2033, 1, 21), only=[co.id])
    tasks = await _tasks(db, co.id)
    assert list(tasks) == [(january, fern42_user.id)]  # the bank statement has its own day and person
    await rd.reconcile(db, date(2033, 2, 3), only=[co.id])
    assert len(await _tasks(db, co.id)) == 1           # the documents are there, the visit is not due yet
    for _ in range(2):
        await rd.reconcile(db, date(2033, 2, 4), only=[co.id])
    tasks = await _tasks(db, co.id)
    assert sorted(tasks) == sorted([(january, fern42_user.id), (january, admin_user.id)])
    task = tasks[(january, admin_user.id)]
    assert (task.title, task.module, task.links) == ("Rental documents January 2033", "rentals", ["/rentals/payments"])
    assert task.due_date.date() == date(2033, 2, 10)
    for said in (f"payout statement January 2033, {prop.name}", "commission invoice January 2033", "Extranet"):
        assert said in task.description
    assert "Bank statement" not in task.description
    assert "Bank statement January 2033" in tasks[(january, fern42_user.id)].description


async def test_the_task_follows_the_list_and_the_erp_ticks_it_off(db, admin_user, fern42_user):
    co = await _company(db, admin_user, fern42_user)
    prop = await _property(db, co.id)
    await _booking(db, prop, date(2033, 1, 10))
    day, key = date(2033, 2, 5), (date(2033, 1, 1), admin_user.id)
    await rd.reconcile(db, day, only=[co.id])
    docs = {d.rule: d for d in await _docs(db, co.id)}
    await rd.close(db, docs["bk_payout"], "done", admin_user.id)
    task = (await _tasks(db, co.id))[key]
    assert task.completed_at is None and "payout" not in task.description
    await rd.close(db, docs["bk_commission"], "done", admin_user.id)
    assert (await _tasks(db, co.id))[key].completed_at is not None
    # Something of the month is open again: the ERP had ticked it, the ERP takes it back.
    await rd.reopen(db, docs["bk_payout"])
    task = (await _tasks(db, co.id))[key]
    assert task.completed_at is None and "commission" not in task.description
    # A text the person changed is theirs.
    task.description += "\nasked the hotline"
    await db.commit()
    await rd.reopen(db, docs["bk_commission"])
    assert (await _tasks(db, co.id))[key].description.endswith("asked the hotline")


@pytest.mark.parametrize("how", ["ticked", "deleted"])
async def test_a_task_the_person_is_done_with_does_not_come_back(db, admin_user, fern42_user, how):
    co = await _company(db, admin_user, fern42_user)
    await _booking(db, await _property(db, co.id), date(2033, 1, 10))
    day, key = date(2033, 2, 5), (date(2033, 1, 1), admin_user.id)
    await rd.reconcile(db, day, only=[co.id])
    task = (await _tasks(db, co.id))[key]
    if how == "ticked":
        task.completed_at = datetime.utcnow()
    else:
        await db.delete(task)
    await db.commit()
    before = len((await db.exec(select(Task.id).where(Task.tenant_id == co.id))).all())
    for _ in range(2):
        await rd.reconcile(db, day, only=[co.id])
    task = (await _tasks(db, co.id))[key]
    assert (task is None) == (how == "deleted") and (task is None or task.completed_at is not None)
    assert len((await db.exec(select(Task.id).where(Task.tenant_id == co.id))).all()) == before
    # The documents are still asked for, on the page.
    assert {d.status for d in await _docs(db, co.id) if d.rule.startswith("bk_")} == {"open"}


# ── Mail ─────────────────────────────────────────────────────────


NB_SENDER = "accounts@nightsbridge.co.za"
BK_SENDER = "noreply@booking.com"


async def test_mailed_invoice_is_filed_once_into_the_month_it_is_dated(
    db, admin_user, fern42_user, filing_on,
):
    co = await _company(db, admin_user, fern42_user)
    await _property(db, co.id)
    number = f"N9{_n()[:6]}"
    text = f"TAX INVOICE\nInvoice No: {number} Invoice Date: 01/10/2033\nTotal 759.00"
    # The statement of 2 November carries October's invoice, in both mailboxes.
    for account in ("box-one", "box-two"):
        await _mail_with_pdf(db, co.id, filing_on, sender=NB_SENDER, subject="Statement of Account",
                             filename=f"{number}.pdf", text=text, received=datetime(2033, 11, 2, 8),
                             account=account)
    await rd.reconcile(db, date(2033, 11, 2), only=[co.id])
    await rd.reconcile(db, date(2033, 11, 2), only=[co.id])

    filed = [d for d in await _docs(db, co.id) if d.doc_ref == number]
    assert len(filed) == 1 and filed[0].status == "filed"
    filing = await db.get(AccountingFiling, filed[0].filing_id)
    assert filing.target == f"{ROOT}/2033/10_October/02_Purchase_Invoices_Expenses_Creditors/{number}.pdf"
    assert (filing_on / "outbox" / "jobs" / f"{filing.id}.json").exists()


async def test_invoice_finance_already_filed_is_not_copied_again(db, admin_user, fern42_user, filing_on):
    co = await _company(db, admin_user, fern42_user)
    await _property(db, co.id)
    number = f"N8{_n()[:6]}"
    earlier = AccountingFiling(
        tenant_id=co.id, kind="purchase_invoice", action="copy", source=f"{number}.pdf",
        target=f"{ROOT}/2033/10_October/02_Purchase_Invoices_Expenses_Creditors/{number}.pdf",
        status="filed", dedupe_key=f"purchase:incoming:rf2-{_n()}",
    )
    db.add(earlier)
    await db.commit()
    await _mail_with_pdf(db, co.id, filing_on, sender=NB_SENDER, subject="Statement of Account",
                         filename=f"{number}.pdf", text=f"Invoice Date: 01/10/2033",
                         received=datetime(2033, 11, 2, 8))
    await rd.reconcile(db, date(2033, 11, 2), only=[co.id])
    doc = [d for d in await _docs(db, co.id) if d.doc_ref == number][0]
    assert doc.filing_id == earlier.id
    count = (await db.exec(select(AccountingFiling).where(AccountingFiling.target == earlier.target))).all()
    assert len(count) == 1


async def test_commission_invoice_mail_closes_its_month(db, admin_user, fern42_user, filing_on):
    co = await _company(db, admin_user, fern42_user)
    prop = await _property(db, co.id)
    await _booking(db, prop, date(2033, 7, 10))
    await rd.reconcile(db, date(2033, 8, 3), only=[co.id])
    number = f"16{_n()}"
    await _mail_with_pdf(
        db, co.id, filing_on, sender=BK_SENDER, subject=f"Booking.com Invoice {number}",
        filename=f"invoice-{number}.pdf",
        text=f"Invoice number: {number}\nDate: 03/08/2033\nPeriod: 01/07/2033 - 31/07/2033",
        received=datetime(2033, 8, 3, 9),
    )
    await rd.reconcile(db, date(2033, 8, 3), only=[co.id])
    doc = [d for d in await _docs(db, co.id) if d.rule == "bk_commission"]
    assert len(doc) == 1 and doc[0].status == "filed" and doc[0].doc_ref == number
    filing = await db.get(AccountingFiling, doc[0].filing_id)
    assert "/2033/08_August/02_Purchase_Invoices_Expenses_Creditors/" in filing.target


async def test_another_companys_mail_never_closes_this_companys_document(
    db, admin_user, fern42_user, filing_on,
):
    co = await _company(db, admin_user, fern42_user)
    other = await _company(db, admin_user, fern42_user)
    await _booking(db, await _property(db, co.id), date(2033, 7, 10))
    await _property(db, other.id)
    await rd.reconcile(db, date(2033, 8, 3), only=[co.id, other.id])
    number = f"17{_n()}"
    await _mail_with_pdf(
        db, other.id, filing_on, sender=BK_SENDER, subject=f"Booking.com Invoice {number}",
        filename=f"invoice-{number}.pdf", text="Date: 03/08/2033\nPeriod: 01/07/2033 - 31/07/2033",
        received=datetime(2033, 8, 3, 9),
    )
    await rd.reconcile(db, date(2033, 8, 3), only=[co.id, other.id])
    mine = [d for d in await _docs(db, co.id) if d.rule == "bk_commission"]
    assert mine[0].status == "open"
    theirs = [d for d in await _docs(db, other.id) if d.doc_ref == number]
    assert theirs and theirs[0].tenant_id == other.id


# ── API ──────────────────────────────────────────────────────────


async def _fern42_only(client: AsyncClient, admin_user, tenants) -> dict:
    """A Rentals user holding only the second company."""
    _, fern42 = tenants
    return await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id, f"rf2.fern42.{_n()}@example.com",
        {"rentals": "manage"}, tenant_ids=[fern42.id])


async def _open_doc(db, tenant_id: int, rule: str = "bk_commission") -> RentalExpectedDocument:
    doc = RentalExpectedDocument(
        tenant_id=tenant_id, rule=rule, dedupe_key=f"rf2-api-{_n()}", title="Commission May 2033",
        month=date(2033, 5, 1), file_day=date(2033, 6, 3), available_from=date(2033, 6, 3), due_on=date(2033, 6, 10),
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)
    return doc


@pytest.fixture
async def fern42_root(session_factory, tenants):
    """The shared company gets an accounting folder for one test, and loses it again."""
    _, fern42 = tenants
    async with session_factory() as s:
        t = await s.get(Tenant, fern42.id)
        before = dict(t.settings or {})
        t.settings = {**before, "accounting_root": ROOT}
        s.add(t)
        await s.commit()
        yield t
        t = await s.get(Tenant, fern42.id, populate_existing=True)
        t.settings = before
        s.add(t)
        await s.commit()


async def test_upload_files_by_convention(
    client: AsyncClient, db, admin_user, fern42_root, filing_on,
):
    fern42 = fern42_root
    doc = await _open_doc(db, fern42.id)
    headers = auth_headers(admin_user)
    r = await client.post(f"/api/v1/rental-documents/{doc.id}/upload", headers=headers,
                          files={"file": ("invoice-42.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "filed"
    assert body["filing_target"] == (
        f"{ROOT}/2033/06_June/02_Purchase_Invoices_Expenses_Creditors/BK_Commission_2033-05_invoice-42.pdf")

    again = await client.post(f"/api/v1/rental-documents/{doc.id}/upload", headers=headers,
                              files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert again.status_code == 400


async def test_done_and_reopen(client: AsyncClient, db, admin_user, tenants):
    _, fern42 = tenants
    doc = await _open_doc(db, fern42.id)
    headers = auth_headers(admin_user)
    r = await client.patch(f"/api/v1/rental-documents/{doc.id}", headers=headers,
                           json={"action": "done", "note": "Not issued this month"})
    assert r.status_code == 200 and r.json()["status"] == "done"
    assert r.json()["note"] == "Not issued this month"
    r = await client.patch(f"/api/v1/rental-documents/{doc.id}", headers=headers, json={"action": "reopen"})
    assert r.status_code == 200 and r.json()["status"] == "open"
    bad = await client.patch(f"/api/v1/rental-documents/{doc.id}", headers=headers, json={"action": "x"})
    assert bad.status_code == 422


async def test_documents_stay_inside_the_companies_a_user_holds(
    client: AsyncClient, db, admin_user, tenants,
):
    umber, fern42 = tenants
    theirs = await _open_doc(db, umber.id)
    mine = await _open_doc(db, fern42.id)
    headers = await _fern42_only(client, admin_user, tenants)
    listed = {d["id"] for d in (await client.get("/api/v1/rental-documents", headers=headers)).json()}
    assert mine.id in listed and theirs.id not in listed
    assert (await client.patch(f"/api/v1/rental-documents/{theirs.id}", headers=headers,
                               json={"action": "done"})).status_code == 404
    assert (await client.post(f"/api/v1/rental-documents/{theirs.id}/upload", headers=headers,
                              files={"file": ("x.pdf", b"%PDF", "application/pdf")})).status_code == 404


async def test_csv_export_of_payments_and_bookings(client: AsyncClient, db, admin_user, tenants):
    umber, fern42 = tenants
    rows = {}
    for tenant in (umber, fern42):
        prop = await _property(db, tenant.id)
        b = await _booking(db, prop, date(2034, 3, 4), channel="direct", collection="we_collect")
        p = RentalPayment(tenant_id=tenant.id, source="eft", external_id=f"rf2-csv-{_n()}",
                          paid_on=date(2034, 2, 20), amount_gross=Decimal("1200.00"), currency="XXX",
                          state="announced", origin="manual")
        db.add(p)
        await db.flush()
        db.add(RentalPaymentAllocation(tenant_id=tenant.id, payment_id=p.id, booking_id=b.id,
                                       amount=Decimal("1200.00")))
        rows[tenant.id] = (b, p)
    await db.commit()
    headers = await _fern42_only(client, admin_user, tenants)

    r = await client.get("/api/v1/rental-payments/export", headers=headers,
                         params={"kind": "payments", "date_from": "2034-02-01", "date_to": "2034-02-28"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Date,Company,Source,Reference,Gross,Fee,Net")
    assert rows[fern42.id][1].external_id in text
    assert rows[umber.id][1].external_id not in text
    assert "1200.00" in text

    r = await client.get("/api/v1/rental-payments/export", headers=headers,
                         params={"kind": "bookings", "date_from": "2034-03-01", "date_to": "2034-03-31"})
    lines = r.content.decode("utf-8-sig").splitlines()
    ids = {line.split(",")[0] for line in lines[1:]}
    assert str(rows[fern42.id][0].id) in ids
    assert str(rows[umber.id][0].id) not in ids

    bad = await client.get("/api/v1/rental-payments/export", headers=headers,
                           params={"kind": "other", "date_from": "2034-03-01", "date_to": "2034-03-31"})
    assert bad.status_code == 422


def _xlsx_cells(data: bytes) -> dict[str, str]:
    """Cell reference -> shown value (shared strings resolved, formulas as
    `=…`). No spreadsheet reader in the image: the file is a zip of XML."""
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        shared = [si.findtext("m:t", default="", namespaces=ns)
                  for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)]
        sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    cells = {}
    for c in sheet.iter(f"{{{ns['m']}}}c"):
        f, v = c.find("m:f", ns), c.find("m:v", ns)
        if f is not None:
            cells[c.get("r")] = "=" + (f.text or "")
        elif v is not None:
            cells[c.get("r")] = shared[int(v.text)] if c.get("t") == "s" else v.text
    return cells


async def test_export_has_one_row_per_stay_and_a_spreadsheet(
    client: AsyncClient, db, admin_user, tenants,
):
    """Walk-through 2026-12-03: a transfer for two stays put both into one
    cell. Now one row per stay, the amounts only on the first, and the same
    rows as a formatted XLSX with totals; still only the companies held."""
    umber, fern42 = tenants
    refs = {}
    for tenant in (umber, fern42):
        prop = await _property(db, tenant.id)
        first = await _booking(db, prop, date(2035, 6, 4), channel="direct", collection="we_collect")
        second = await _booking(db, prop, date(2035, 6, 20), channel="direct", collection="we_collect")
        p = RentalPayment(tenant_id=tenant.id, source="nb_transfer", external_id=f"rf2-x-{_n()}",
                          paid_on=date(2035, 5, 12), amount_gross=Decimal("1500.00"),
                          fee=Decimal("30.00"), amount_net=Decimal("1470.00"), currency="XXX",
                          state="bank_confirmed", origin="manual")
        db.add(p)
        await db.flush()
        for b, amount in ((first, "1000.00"), (second, "500.00")):
            db.add(RentalPaymentAllocation(tenant_id=tenant.id, payment_id=p.id, booking_id=b.id,
                                           amount=Decimal(amount)))
        refs[tenant.id] = (p.external_id, first.id, second.id)
    await db.commit()
    headers = await _fern42_only(client, admin_user, tenants)
    params = {"kind": "payments", "date_from": "2035-05-01", "date_to": "2035-05-31"}

    r = await client.get("/api/v1/rental-payments/export", headers=headers, params=params)
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    head, body = rows[0], [row for row in rows[1:] if refs[fern42.id][0] in row]
    assert len(body) == 2
    assert not any("\n" in cell for row in rows for cell in row)
    col = {name: i for i, name in enumerate(head)}
    assert [row[col["Booking"]] for row in body] == [str(refs[fern42.id][1]), str(refs[fern42.id][2])]
    assert body[0][col["Gross"]] == "1500.00" and body[1][col["Gross"]] == ""
    assert [row[col["For this stay"]] for row in body] == ["1000.00", "500.00"]
    assert not any(refs[umber.id][0] in row for row in rows)

    r = await client.get("/api/v1/rental-payments/export", headers=headers,
                         params={**params, "format": "xlsx"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith(te.XLSX_TYPE)
    assert 'filename="rental-payments_2035-05-01_2035-05-31.xlsx"' in r.headers["content-disposition"]
    cells = _xlsx_cells(r.content)
    values = set(cells.values())
    assert refs[fern42.id][0] in values and refs[umber.id][0] not in values
    assert cells["A1"] == "Date" and cells["E1"] == "Gross"
    gross = [v for k, v in cells.items() if k.startswith("E") and k != "E1" and not v.startswith("=")]
    assert gross == ["1500"]
    assert any(v.startswith("=SUBTOTAL(9,E2:E") for v in values)
    assert float(cells["A2"]) > 40000        # a real date (Excel serial), not text

    r = await client.get("/api/v1/rental-payments/export", headers=headers,
                         params={"kind": "bookings", "date_from": "2035-06-01",
                                 "date_to": "2035-06-30", "format": "xlsx"})
    cells = _xlsx_cells(r.content)
    booked = {v for k, v in cells.items() if k.startswith("A") and k != "A1"}
    assert {str(refs[fern42.id][1]), str(refs[fern42.id][2])} <= booked
    assert str(refs[umber.id][1]) not in booked

    bad = await client.get("/api/v1/rental-payments/export", headers=headers,
                           params={**params, "format": "pdf"})
    assert bad.status_code == 422


def test_totals_are_left_out_when_currencies_mix():
    table = te.Table("T", [te.Col("Amount", "money", total=True), te.Col("Currency")])
    table.add([Decimal("10"), "AAA"])
    table.add([Decimal("5"), "BBB"])
    table.totals = te.currencies_agree(["AAA", "BBB"])
    assert not any(v.startswith("=") for v in _xlsx_cells(te.to_xlsx(table)).values())
    table.totals = True
    assert "=SUBTOTAL(9,A2:A3)" in _xlsx_cells(te.to_xlsx(table)).values()


async def test_owner_settings_are_validated(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    r = await client.put(f"/api/v1/tenants/{fern42.id}", headers=headers,
                           json={"rental_docs_owner_user_id": 999999})
    assert r.status_code == 400
    r = await client.put(f"/api/v1/tenants/{fern42.id}", headers=headers,
                           json={"rental_docs_bank_owner_user_id": admin_user.id,
                                 "rental_docs_from": "2033-12-17"})
    assert r.status_code == 200, r.text
    assert r.json()["rental_docs_bank_owner_user_id"] == admin_user.id
    assert r.json()["rental_docs_from"] == "2033-12-01"
