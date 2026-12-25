"""FB5 — reading a supplier invoice out of a mail attachment.

The second intake route next to the watched OneDrive folder. the operator’s case
against the detour (FB5): "der umweg über den invoices ordner [ist] erstens
nicht immer sauber funktionierend und zweitens eigentlich redundant, wenn wir
invoices direkt an die im system gepflegte emailadressen bekommen".

What is worth testing here is NOT that a draft appears — the shared builder
`create_draft_from_scan` is already covered by the folder suite. It is the four
things only this route decides: which company the draft lands in, who the
counterparty is, what happens on a second press, and who is allowed to press at
all. The OCR call is monkeypatched at `scan_invoice_document` as imported INTO
the mail router — patching the service module would rebind a name this module
never reads (the `from … import` trap, see bot-edit-ist-ein-round-trip.md).
"""
import logging
from datetime import date
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlmodel import select

from tests.conftest import auth_headers, create_user_via_api
from tests.test_mail import ingest, make_raw  # the ingest helpers, unforked
from app.api.v1 import mail as mail_router
from app.core.config import settings
from app.models.company import Company
from app.models.incoming_invoice import IncomingInvoice
from app.models.mail_attachment import MailAttachment
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.user import User
from app.services.document_scanner import (
    DocumentNotRecognized,
    DocumentScanError,
    DocumentScanNotConfigured,
    ScannedInvoice,
)

pytestmark = pytest.mark.asyncio


# `db` and the attachment redirect are FIXTURES of test_mail.py, not of
# conftest, so importing its helpers does not bring them along. Redeclared here
# rather than promoted to conftest: this file needs the same two, and moving
# them would change what every other suite sees for the sake of one import.

@pytest.fixture(autouse=True)
def _attachments_tmp(tmp_path, monkeypatch):
    """Attachment bytes go to a temp dir, never /app/data."""
    monkeypatch.setattr(settings, "mail_attachments_dir", str(tmp_path / "mail-att"))


@pytest.fixture
async def db(session_factory):
    """A session opened in the TEST's own event loop — asyncpg futures cannot
    be awaited across loops, which is why this is not the session fixture."""
    async with session_factory() as s:
        yield s


def reading(**overrides) -> ScannedInvoice:
    fields = dict(
        counterparty_name="Riverbend Hardware",
        amount=Decimal("640.00"),
        currency="ZAR",
        issue_date=date(2026, 7, 4),
        due_date=date(2026, 8, 3),
        confidence="high",
    )
    fields.update(overrides)
    return ScannedInvoice(**fields)


def patch_scan(monkeypatch, result):
    """`result` is a ScannedInvoice, an exception to raise, or — for the FB10
    override — a 2-tuple ``(strict, override)`` dispatched on ``allow_non_invoice``
    so one fake can play both the classifier's refusal and the waived reading."""
    async def fake(data, filename, config, user_id=None, *, allow_non_invoice=False):  # noqa: ARG001
        chosen = result[1] if isinstance(result, tuple) and allow_non_invoice else (
            result[0] if isinstance(result, tuple) else result
        )
        if isinstance(chosen, Exception):
            raise chosen
        return chosen

    monkeypatch.setattr(mail_router, "scan_invoice_document", fake)
    # The provider lookup would otherwise hit the settings table and report
    # "not configured" before the fake scan is ever reached.
    async def fake_config(session):  # noqa: ARG001
        return object()

    monkeypatch.setattr(mail_router, "resolve_doc_ai", fake_config)


async def attachment_of(db, mail) -> MailAttachment:
    return (await db.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).one()


async def mail_with_pdf(db, tenants, *, subject: str, from_addr="billing@riverbend-hw.example"):
    mail = await ingest(db, tenants, make_raw(
        subject=subject, from_addr=from_addr, from_name="Riverbend Hardware",
        attachments=[("Invoice 4471.pdf", "application/pdf", b"%PDF-1.4 fake")],
    ))
    return mail, await attachment_of(db, mail)


async def test_reads_an_attachment_into_a_draft(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The happy path, and the tenant claim inside it.

    The draft lands in the company of the MAILBOX, not of the reader: the
    admin's active company is Umber and this message arrived at
    info@fern42.example, so a draft booked to Umber would be the bug. Reading the
    company off the scanned letterhead instead would be a coin flip on exactly
    the documents that matter — the folder watcher makes the same call.
    """
    _, fern42 = tenants
    patch_scan(monkeypatch, reading())
    mail, att = await mail_with_pdf(db, tenants, subject="Invoice attached")

    r = await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=auth_headers(admin_user)
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["already_existed"] is False

    draft = (await client.get(
        f"/api/v1/incoming-invoices/{body['invoice_id']}", headers=auth_headers(admin_user)
    )).json()
    assert draft["tenant_id"] == fern42.id
    assert draft["status"] == "draft"
    assert draft["counterparty_name"] == "Riverbend Hardware"
    assert draft["amount"] == "640.00"
    # The pointer back to where it came from — the third `external_ref` shape,
    # and the only navigable-in-app one.
    assert draft["external_ref"] == f"mail:{mail.id}/Invoice 4471.pdf"


async def test_second_press_returns_the_same_draft(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """Pressing twice is a normal thing to do, and the honest answer is "it is
    already there" plus where. A second draft of one bill is the mistake this
    whole feature exists to avoid, and a 409 would make the client show an
    error about work that is done."""
    patch_scan(monkeypatch, reading())
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="Invoice attached twice")

    first = await client.post(f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers)
    second = await client.post(f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers)
    assert second.status_code == 201
    assert second.json()["already_existed"] is True
    assert second.json()["invoice_id"] == first.json()["invoice_id"]


async def test_deleting_the_draft_allows_a_re_read(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """ON DELETE SET NULL, deliberately unlike the folder watcher's ledger.

    There, the record of a handled file must survive a deleted draft so an
    unattended pass cannot recreate what someone just threw away. Here nobody
    runs unattended — a person presses a button — so throwing away a bad draft
    and reading the attachment again IS the repair, and a ledger that refused
    would be a mystery.

    Writing this test is how FB5 found that `DELETE /incoming-invoices/{id}`
    did not exist at all: both FKs were written as SET NULL for an act no
    endpoint performed, so every misfired scan was permanent. The delete is
    part of this round; this test drives it end to end.
    """
    patch_scan(monkeypatch, reading())
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="Invoice to delete")

    first_id = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()["invoice_id"]
    assert (await client.delete(
        f"/api/v1/incoming-invoices/{first_id}", headers=headers
    )).status_code == 204
    assert (await client.get(
        f"/api/v1/incoming-invoices/{first_id}", headers=headers
    )).status_code == 404

    again = await client.post(f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers)
    assert again.status_code == 201
    assert again.json()["already_existed"] is False
    assert again.json()["invoice_id"] != first_id


async def test_an_approved_invoice_cannot_be_deleted(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The other half of the delete rule, and the reason it is safe to add:
    approving is somebody taking responsibility for the figures, and from that
    point the row is the accounting trail. The door back is Correct."""
    patch_scan(monkeypatch, reading())
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="Invoice to approve")

    invoice_id = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()["invoice_id"]
    approved = await client.put(
        f"/api/v1/incoming-invoices/{invoice_id}/status", headers=headers,
        json={"status": "approved"},
    )
    assert approved.status_code == 200, approved.text

    refused = await client.delete(f"/api/v1/incoming-invoices/{invoice_id}", headers=headers)
    assert refused.status_code == 409
    assert "draft" in refused.json()["detail"].lower()


async def test_the_senders_crm_link_becomes_the_counterparty(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The advantage this route has over the folder: the sender is known before
    the document is opened, so the CRM link beats name similarity. The scan
    below reads a name close to the contact but short of the auto-link's
    near-certainty — if the link were not used, the draft would come back with
    no counterparty id at all.

    Until 2026-10-21 the letterhead here was "R.H.S. (Pty) Ltd", a name that
    contradicts the link, and the link won anyway. That is the rule that linked
    a forwarded QMC Millbrook bill to the operator; the forwarding tests below hold the
    new one."""
    umber, fern42 = tenants
    company = Company(tenant_id=fern42.id, name="Riverbend Hardware Supplies",
                      primary_email="billing@riverhw-crm.example")
    db.add(company)
    await db.commit()
    await db.refresh(company)

    patch_scan(monkeypatch, reading(counterparty_name="Riverben Hardware Suppy"))
    headers = auth_headers(admin_user)
    mail, att = await mail_with_pdf(
        db, tenants, subject="Invoice from a known supplier",
        from_addr="billing@riverhw-crm.example",
    )
    # The auto-linker runs at ingest; assert it did, or this test would pass
    # for the wrong reason if matching ever silently stopped.
    detail = (await client.get(f"/api/v1/mail/{mail.id}", headers=headers)).json()
    assert [l["company_id"] for l in detail["contact_links"]] == [company.id]

    body = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{body['invoice_id']}", headers=headers
    )).json()
    assert draft["counterparty_company_id"] == company.id


async def _crm_person(db, tenant, *, first: str, last: str, email: str, company: str) -> Person:
    """A CRM person with a company relationship — the shape of an owner at
    Umber Works, and of a supplier's clerk at the supplier."""
    org = Company(tenant_id=tenant.id, name=company)
    person = Person(tenant_id=tenant.id, first_name=first, last_name=last, primary_email=email)
    db.add(org)
    db.add(person)
    await db.commit()
    await db.refresh(org)
    await db.refresh(person)
    db.add(Relationship(person_id=person.id, company_id=org.id, role="director"))
    await db.commit()
    return person


async def test_a_forwarded_bill_is_not_booked_to_the_forwarder(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The production case, 2026-10-21: QMC Millbrook's bill went to the operator, he
    forwarded it to info@, and the draft opened as his own name / Umber Works.
    His address is a CRM person, so the mail was linked to him, and the link
    beat a letterhead that named someone else entirely.

    The supplier here is NOT in the CRM, so the honest result is no link at all
    plus a reason that says why, not the forwarder."""
    umber, _ = tenants
    forwarder = await _crm_person(
        db, umber, first="Tom", last="Forwarder", email="tom@fwd-owner.example",
        company="Ridge Holding Forward",
    )
    patch_scan(monkeypatch, reading(counterparty_name="Hilltop Tyre Centre"))
    headers = auth_headers(admin_user)
    mail, att = await mail_with_pdf(
        db, tenants, subject="Fwd: Invoice", from_addr="tom@fwd-owner.example",
    )
    detail = (await client.get(f"/api/v1/mail/{mail.id}", headers=headers)).json()
    assert [l["person_id"] for l in detail["contact_links"]] == [forwarder.id]

    body = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{body['invoice_id']}", headers=headers
    )).json()
    assert draft["counterparty_name"] == "Hilltop Tyre Centre"
    assert draft["counterparty_person_id"] is None
    assert draft["counterparty_company_id"] is None
    # The reason is only rendered on a flagged draft, so the flag IS the
    # visibility of the reason.
    assert draft["needs_review"] is True
    assert "Tom Forwarder" in draft["review_reason"]
    assert "not taken as the supplier" in draft["review_reason"]


async def test_a_forwarded_bill_finds_the_supplier_by_its_letterhead(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """Same forward, but the supplier IS in the CRM: with the sender set aside,
    the letterhead match the folder watcher uses takes over and finds it."""
    umber, _ = tenants
    await _crm_person(
        db, umber, first="Tim", last="Forwarder", email="tim@fwd-owner.example",
        company="Ridge Holding Forward Two",
    )
    supplier = Company(tenant_id=umber.id, name="QMC Millbrook")
    db.add(supplier)
    await db.commit()
    await db.refresh(supplier)

    patch_scan(monkeypatch, reading(counterparty_name="QMC Millbrook (Pty) Ltd"))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(
        db, tenants, subject="Fwd: QMC invoice", from_addr="tim@fwd-owner.example",
    )
    body = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{body['invoice_id']}", headers=headers
    )).json()
    assert draft["counterparty_company_id"] == supplier.id
    assert draft["counterparty_person_id"] is None
    # Found by the letterhead, so nothing is left to check about the supplier.
    assert draft["needs_review"] is False


async def test_a_suppliers_clerk_still_counts_as_the_supplier(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The check must not throw away the normal case: a bill sent by a person
    at the supplier carries the COMPANY on the letterhead, never the clerk's
    name. The person's relationship to that company is what makes them agree."""
    _, fern42 = tenants
    clerk = await _crm_person(
        db, fern42, first="Jane", last="Clerk", email="jane@plains-timber.example",
        company="Plains Timber Merchants",
    )
    patch_scan(monkeypatch, reading(counterparty_name="Plains Timber Merchants (Pty) Ltd"))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(
        db, tenants, subject="Your timber invoice", from_addr="jane@plains-timber.example",
    )
    body = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{body['invoice_id']}", headers=headers
    )).json()
    assert draft["counterparty_person_id"] == clerk.id
    assert "not taken as the supplier" not in (draft["review_reason"] or "")


async def test_an_unread_letterhead_falls_back_to_the_sender(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """With no name read there is nothing to contradict the sender with, and the
    sender is the best answer left — the old behaviour, kept on purpose."""
    _, fern42 = tenants
    sender = await _crm_person(
        db, fern42, first="Sam", last="Sender", email="sam@unread-head.example",
        company="Unread Letterhead Traders",
    )
    patch_scan(monkeypatch, reading(counterparty_name=None))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(
        db, tenants, subject="Scan me", from_addr="sam@unread-head.example",
    )
    body = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )).json()
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{body['invoice_id']}", headers=headers
    )).json()
    assert draft["counterparty_person_id"] == sender.id


async def test_a_non_invoice_creates_nothing(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The scanner saying "this is not an invoice" is an ANSWER, not a failure.
    Unlike the folder pass there is no ledger row to leave visible — the person
    who pressed the button is looking at the screen, so the message is the
    record."""
    patch_scan(monkeypatch, DocumentNotRecognized("nope"))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="Not an invoice")

    before = len((await client.get("/api/v1/incoming-invoices?tenant=all", headers=headers)).json())
    r = await client.post(f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers)
    assert r.status_code == 422
    # FB10: detail is now the machine-readable object that unlocks the override.
    # The message is the scanner's own text passed straight through (mail.py no
    # longer substitutes its own prose) — here the mock's "nope".
    detail = r.json()["detail"]
    assert detail["error_code"] == "not_an_invoice"
    assert detail["message"] == "nope"
    after = len((await client.get("/api/v1/incoming-invoices?tenant=all", headers=headers)).json())
    assert after == before


async def test_unconfigured_provider_says_so(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """503, not 502: an admin can fix a missing provider, and somebody else's
    outage is a different screen to go to (the split mail_ai already makes)."""
    patch_scan(monkeypatch, DocumentScanNotConfigured("Document scanning is not configured."))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="No provider")

    r = await client.post(f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers)
    assert r.status_code == 503


async def test_mail_access_alone_is_not_enough(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The gate that matters. This endpoint sits on the MAIL router and writes
    a FINANCE row, which is the SEC-A-01 shape: a surface serving another
    module past its own gate. A user with the whole Mail module and no Finance
    write right must not be able to file a bill."""
    umber, fern42 = tenants
    patch_scan(monkeypatch, reading())
    created = await create_user_via_api(
        client, auth_headers(admin_user), fern42.id,
        email="fb5-mail-only@example.com", full_access=False,
    )
    # `accountant` as the LABEL and an explicit module map beside it: the
    # preset is only ever a label (permissions.py), the map is what is written,
    # and "custom" is not among the accepted labels.
    grant = await client.put(
        f"/api/v1/users/{created['id']}/permissions", headers=auth_headers(admin_user),
        json={
            "role_preset": "accountant",
            "modules": {"mail": "manage", "finance": "view"},
            "tenant_ids": [umber.id, fern42.id],
        },
    )
    assert grant.status_code == 200, grant.text
    token_user = User(id=created["id"], email=created["email"], name=created["name"],
                      role="user", password_hash="x", default_tenant_id=fern42.id)
    headers = auth_headers(token_user)

    _, att = await mail_with_pdf(db, tenants, subject="Invoice for a read-only user")
    # Reading the mail is fine — that is what the Mail module grants.
    assert (await client.get(
        f"/api/v1/mail/attachments/{att.id}/download", headers=headers
    )).status_code == 200
    # Turning it into a bill is not.
    r = await client.post(f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers)
    assert r.status_code == 403
    assert "Finance" in r.json()["detail"]


# ── FB10: quotation override and payment-slip settle ────────────────

async def test_default_read_tags_the_row_as_an_invoice(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The ordinary path files document_kind="invoice" — the badge only appears
    when something OTHER than a plain bill was recorded."""
    patch_scan(monkeypatch, reading())
    _, att = await mail_with_pdf(db, tenants, subject="A normal bill")
    r = await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=auth_headers(admin_user)
    )
    assert r.status_code == 201, r.text
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{r.json()['invoice_id']}", headers=auth_headers(admin_user)
    )).json()
    assert draft["document_kind"] == "invoice"


async def test_read_as_invoice_anyway_files_a_quotation(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The QU100001 case: the classifier refuses, a human overrides, and the
    row is filed as a quotation the person pays from — a draft, editable, not a
    new status."""
    # Strict → refuse; waived → the fields the model could still read.
    patch_scan(monkeypatch, (
        DocumentNotRecognized("This document does not look like an invoice."),
        reading(counterparty_name="Meridian", amount=Decimal("41250.00")),
    ))
    _, att = await mail_with_pdf(db, tenants, subject="Quotation QU100001")
    headers = auth_headers(admin_user)

    # Without the override it is turned away, nothing created.
    strict = await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
    )
    assert strict.status_code == 422
    assert strict.json()["detail"]["error_code"] == "not_an_invoice"

    # With it, a quotation draft appears.
    r = await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice?read_as=invoice", headers=headers
    )
    assert r.status_code == 201, r.text
    draft = (await client.get(
        f"/api/v1/incoming-invoices/{r.json()['invoice_id']}", headers=headers
    )).json()
    assert draft["document_kind"] == "quotation"
    assert draft["status"] == "draft"
    assert draft["amount"] == "41250.00"

    # The audit trail names the person who pressed the button (FB10 corrected the
    # blanket NULL — untrue for a mail click).
    row = await db.get(IncomingInvoice, r.json()["invoice_id"])
    assert row.created_by_user_id == admin_user.id


async def test_record_as_paid_expense_from_a_slip(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """An EFT slip is money already gone: one step files it and records the
    payment, landing the row fully paid without an approve click."""
    patch_scan(monkeypatch, (
        DocumentNotRecognized("This document does not look like an invoice."),
        reading(counterparty_name="Example Bank EFT", amount=Decimal("1500.00")),
    ))
    _, att = await mail_with_pdf(db, tenants, subject="Payment confirmation")
    headers = auth_headers(admin_user)

    # Step 1: file the slip as a payment_slip draft.
    created = await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice?read_as=payment_slip", headers=headers
    )
    assert created.status_code == 201, created.text
    inv_id = created.json()["invoice_id"]
    draft = (await client.get(f"/api/v1/incoming-invoices/{inv_id}", headers=headers)).json()
    assert draft["document_kind"] == "payment_slip"
    assert draft["status"] == "draft"

    # Step 2: confirm the three fields → approved + paid in one call.
    settled = await client.post(
        f"/api/v1/incoming-invoices/{inv_id}/record-payment", headers=headers,
        json={"amount": "1500.00", "paid_on": "2026-08-11", "paid_by": "Paid by Rupert"},
    )
    assert settled.status_code == 200, settled.text
    body = settled.json()
    assert body["payment_state"] == "paid"
    assert body["amount_paid"] == "1500.00"
    assert body["amount_outstanding"] == "0.00"
    # A slip has no future due date to invent — the payment date is used.
    assert body["due_date"] == "2026-08-11"

    # It is now settled, so the ordinary edit is refused (approved, not draft).
    edit = await client.put(
        f"/api/v1/incoming-invoices/{inv_id}", headers=headers,
        json={"counterparty_name": "x", "amount": "1500.00", "currency": "ZAR",
              "issue_date": "2026-08-11", "due_date": "2026-08-11", "line_items": []},
    )
    assert edit.status_code == 409


async def test_record_payment_rejects_a_non_draft(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """The one-step settle is draft-only, like every write here."""
    patch_scan(monkeypatch, (
        DocumentNotRecognized("nope"),
        reading(amount=Decimal("200.00")),
    ))
    _, att = await mail_with_pdf(db, tenants, subject="Slip")
    headers = auth_headers(admin_user)
    inv_id = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice?read_as=payment_slip", headers=headers
    )).json()["invoice_id"]

    first = await client.post(
        f"/api/v1/incoming-invoices/{inv_id}/record-payment", headers=headers,
        json={"amount": "200.00", "paid_on": "2026-08-11"},
    )
    assert first.status_code == 200, first.text
    # A second settle on the now-paid row is refused.
    second = await client.post(
        f"/api/v1/incoming-invoices/{inv_id}/record-payment", headers=headers,
        json={"amount": "200.00", "paid_on": "2026-08-11"},
    )
    assert second.status_code == 409


async def test_record_payment_refuses_a_zero_amount(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch
):
    """A slip whose total the scan could not read comes back as 0 — the confirm
    must not let it settle as a zero payment."""
    patch_scan(monkeypatch, (
        DocumentNotRecognized("nope"),
        reading(amount=None),
    ))
    _, att = await mail_with_pdf(db, tenants, subject="Unreadable slip")
    headers = auth_headers(admin_user)
    inv_id = (await client.post(
        f"/api/v1/mail/attachments/{att.id}/read-as-invoice?read_as=payment_slip", headers=headers
    )).json()["invoice_id"]
    r = await client.post(
        f"/api/v1/incoming-invoices/{inv_id}/record-payment", headers=headers,
        json={"amount": "0", "paid_on": "2026-08-11"},
    )
    assert r.status_code == 400


async def test_a_failed_scan_leaves_a_log_line(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch, caplog
):
    """Session RS, C.1 — the failure path must leave a trace.

    On 2026-08-12 a 2-page, 75 KB quotation turned "Read as invoice" into a
    Cloudflare 520 and left nothing behind: no `ai_usage_log` row (the request
    died before `call_chat` sent HTTP) and no application log, because all three
    error branches raised in silence. The OneDrive route had done it right for
    the identical error since FB10.

    ⚠️ FILTER ON THE LOGGER NAME. `caplog` also catches ai_client, ai_provider
    and SQLAlchemy, so an unfiltered assertion passes for the wrong reason on a
    chatty run and flickers on a quiet one.
    """
    patch_scan(monkeypatch, DocumentScanError("the provider returned 500"))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="Scan blows up")

    with caplog.at_level(logging.WARNING, logger="app.api.v1.mail"):
        r = await client.post(
            f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
        )
    assert r.status_code == 502

    records = [
        rec for rec in caplog.records
        if rec.name == "app.api.v1.mail" and rec.levelno >= logging.WARNING
    ]
    assert len(records) == 1, [(r.name, r.levelno, r.getMessage()) for r in records]
    assert str(att.id) in records[0].getMessage()


async def test_a_document_that_is_not_an_invoice_logs_at_info_not_warning(
    client: AsyncClient, db, tenants, admin_user: User, monkeypatch, caplog
):
    """The 422 is the EXPECTED answer on the strict path — it is what the
    override buttons exist for (FB10). At warning level it would sit next to
    the two levels that mean something and teach the reader to skim past them."""
    patch_scan(monkeypatch, DocumentNotRecognized("This is not an invoice."))
    headers = auth_headers(admin_user)
    _, att = await mail_with_pdf(db, tenants, subject="A letter")

    with caplog.at_level(logging.INFO, logger="app.api.v1.mail"):
        r = await client.post(
            f"/api/v1/mail/attachments/{att.id}/read-as-invoice", headers=headers
        )
    assert r.status_code == 422

    mine = [rec for rec in caplog.records if rec.name == "app.api.v1.mail"]
    assert [rec.levelno for rec in mine] == [logging.INFO]
    assert str(att.id) in mine[0].getMessage()
