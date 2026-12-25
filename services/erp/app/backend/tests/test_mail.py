"""
Session 7 — mail backend: RFC-822 parsing (charsets), ingest idempotency,
thread grouping, CRM auto-link (exact + domain + free-mail guard), signature
rendering, reply header correctness, soft-delete filtering, tenant isolation,
and case-insensitive search.

No IMAP/SMTP server anywhere: parsing works on crafted raw bytes, ingest is
driven directly, and SMTP delivery is monkeypatched at mail_smtp._deliver
(the single blocking touchpoint, designed for exactly this).
"""
import base64
import email
import itertools
from dataclasses import replace
from datetime import datetime, timedelta
from email import policy
from email.message import EmailMessage
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import select

from tests.conftest import auth_headers
from app.core.config import settings
from app.models.company import Company
from app.models.mail import Mail
from app.models.mail_attachment import MailAttachment
from app.models.mail_contact_link import MailContactLink
from app.models.person import Person
from app.services import mail_crm_link, mail_smtp
from app.services.mail_accounts import MailAccount
from app.services.mail_imap import (
    ParsedAttachment,
    compute_thread_root,
    ingest_message,
    normalize_message_id,
    parse_rfc822,
    sanitize_filename,
    save_attachments_to_disk,
)

# Unique UIDs across the whole module — the DB constraint is per (account, uid, folder).
_uid = itertools.count(1000)


FARM_ACCOUNT = MailAccount(
    key="fern42", tenant_name="fern42",
    address="info@fern42.example", display_name="Fern42",
    imap_host="imap.test", imap_port=993,
    imap_user="info@fern42.example", imap_password="x",
    smtp_host="smtp.test", smtp_port=465,
    smtp_user="info@fern42.example", smtp_password="x",
)


def farm_account(tenant_id: int, **overrides) -> MailAccount:
    """FARM_ACCOUNT bound to the test database's Fern42 tenant. Since Session 18
    an account carries its tenant_id, and everything that resolves a mailbox
    (poll, send, permission check) reads it from there."""
    return replace(FARM_ACCOUNT, tenant_id=tenant_id, **overrides)


def patch_accounts(monkeypatch, *accounts: MailAccount) -> None:
    """Point the registry at fake accounts.

    Patched at the SERVICE module, not at the API module, so that everything
    built on top of it — visible_accounts, get_account, may_use_account — still
    runs for real. Those are exactly the parts the send/visibility tests are
    about; stubbing them out would test the stub.
    """
    from app.services import mail_accounts as registry

    async def _fake(session):  # noqa: ARG001
        return tuple(accounts)

    monkeypatch.setattr(registry, "get_mail_accounts", _fake)


@pytest.fixture(autouse=True)
def _attachments_tmp(tmp_path, monkeypatch):
    """Redirect attachment storage away from /app/data for every test."""
    monkeypatch.setattr(settings, "mail_attachments_dir", str(tmp_path / "mail-att"))


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession per test, opened in the TEST's own event loop —
    the session-scoped fixture_session belongs to the bootstrap loop and
    asyncpg futures cannot be awaited across loops (conftest pattern: only
    session fixtures use fixture_session; tests get their own sessions)."""
    async with session_factory() as s:
        yield s


def make_raw(
    subject="Hello",
    from_addr="alice@example.com",
    from_name="Alice",
    to=("info@fern42.example",),
    cc=(),
    message_id=None,
    in_reply_to=None,
    references=None,
    body="Hi there",
    html=None,
    attachments=(),  # (filename, mime, payload-bytes)
    date="Mon, 20 Jul 2026 10:00:00 +0200",
) -> bytes:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{from_name} <{from_addr}>" if from_name else from_addr
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Message-ID"] = message_id or f"<gen-{next(_uid)}@example.com>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg["Date"] = date
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    for filename, mime, payload in attachments:
        maintype, _, subtype = mime.partition("/")
        msg.add_attachment(payload, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes()


async def ingest(db, tenants, raw, uid=None, folder="INBOX"):
    _, fern42 = tenants
    mail = await ingest_message(
        db, FARM_ACCOUNT, fern42.id, folder, uid if uid is not None else next(_uid), raw
    )
    await db.commit()
    return mail


# ── Parsing ──────────────────────────────────────────────────────


def test_parse_rfc822_basic():
    raw = make_raw(
        subject="Booking question", from_addr="guest@example.com", from_name="Gill Guest",
        to=("info@fern42.example",), cc=("second@example.com",),
        message_id="<basic-1@example.com>", body="When is check-in?",
    )
    parsed = parse_rfc822(raw)
    assert parsed.subject == "Booking question"
    assert parsed.from_addr == "guest@example.com"
    assert parsed.from_name == "Gill Guest"
    assert parsed.to_addrs == ["info@fern42.example"]
    assert parsed.cc_addrs == ["second@example.com"]
    assert parsed.message_id == "basic-1@example.com"  # brackets normalized away
    assert "check-in" in parsed.body_text
    # Date header 10:00 +0200 → 08:00 naive UTC
    assert parsed.received_at == datetime(2026, 7, 20, 8, 0, 0)


def test_parse_charsets_umlaut_emoji_cyrillic():
    """RFC-2047 q-encoded subject (Umlaute + emoji) and base64 body (Cyrillic) —
    hand-crafted bytes so the test exercises OUR decode path, not stdlib roundtrip."""
    body = "Привет! Grüße aus Zürich 🌻"
    raw = (
        b"From: =?utf-8?b?0JjQstCw0L0g0J/QtdGC0YDQvtCy?= <ivan@example.org>\r\n"
        b"To: info@fern42.example\r\n"
        b"Subject: =?utf-8?q?Gr=C3=BC=C3=9Fe_aus_Z=C3=BCrich_=F0=9F=8C=BB?=\r\n"
        b"Message-ID: <cyr-1@example.org>\r\n"
        b"Date: Mon, 20 Jul 2026 10:00:00 +0200\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Content-Transfer-Encoding: base64\r\n"
        b"\r\n" + base64.b64encode(body.encode("utf-8")) + b"\r\n"
    )
    parsed = parse_rfc822(raw)
    assert parsed.subject == "Grüße aus Zürich 🌻"
    assert parsed.from_name == "Иван Петров"
    assert "Привет" in parsed.body_text
    assert "🌻" in parsed.body_text


def test_parse_quoted_printable_latin1():
    raw = (
        b"From: bob@example.org\r\n"
        b"To: info@fern42.example\r\n"
        b"Subject: Anfrage\r\n"
        b"Message-ID: <qp-1@example.org>\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=iso-8859-1\r\n"
        b"Content-Transfer-Encoding: quoted-printable\r\n"
        b"\r\n"
        b"Sch=F6ne Gr=FC=DFe aus M=FCnchen\r\n"
    )
    parsed = parse_rfc822(raw)
    assert "Schöne Grüße aus München" in parsed.body_text


def test_sanitize_filename():
    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert sanitize_filename("Rechnung 2026/07.pdf") == "07.pdf"  # path part stripped
    assert sanitize_filename("invoice<>:|?.pdf") == "invoice_____.pdf"
    assert sanitize_filename("") == "attachment"


# ── Thread grouping ──────────────────────────────────────────────


def test_compute_thread_root():
    # References wins, first id is the root
    assert compute_thread_root("c@x", "b@x", "<a@x> <b@x>") == "a@x"
    # No references → in-reply-to
    assert compute_thread_root("b@x", "a@x", None) == "a@x"
    # Fresh mail roots itself
    assert compute_thread_root("a@x", None, None) == "a@x"


@pytest.mark.asyncio
async def test_ingest_thread_grouping(db, tenants):
    root = await ingest(db, tenants, make_raw(
        subject="Trip", message_id="<t-root@x.example>",
    ))
    reply = await ingest(db, tenants, make_raw(
        subject="Re: Trip", message_id="<t-reply@x.example>",
        in_reply_to="<t-root@x.example>", references="<t-root@x.example>",
    ))
    # Client with sloppy References but correct In-Reply-To chain
    reply2 = await ingest(db, tenants, make_raw(
        subject="Re: Re: Trip", message_id="<t-reply2@x.example>",
        in_reply_to="<t-reply@x.example>",
    ))
    assert root.thread_id == "t-root@x.example"
    assert reply.thread_id == "t-root@x.example"
    assert reply2.thread_id == "t-root@x.example"  # resolved via stored parent


# ── Ingest: idempotency + attachments ────────────────────────────


@pytest.mark.asyncio
async def test_ingest_idempotent(db, tenants):
    uid = next(_uid)
    raw = make_raw(subject="Once only", message_id="<idem-1@x.example>")
    first = await ingest(db, tenants, raw, uid=uid)
    second = await ingest(db, tenants, raw, uid=uid)
    assert first is not None
    assert second is None
    count = (await db.exec(
        select(Mail).where(Mail.message_id == "idem-1@x.example")
    )).all()
    assert len(count) == 1


@pytest.mark.asyncio
async def test_ingest_attachment_to_disk(db, tenants):
    payload = b"%PDF-1.4 fake"
    mail = await ingest(db, tenants, make_raw(
        subject="With attachment", message_id="<att-1@x.example>",
        attachments=[("Invoice 07.pdf", "application/pdf", payload)],
    ))
    assert mail.attachment_count == 1
    att = (await db.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).one()
    assert att.filename == "Invoice 07.pdf"
    assert att.size_bytes == len(payload)
    from pathlib import Path
    stored = Path(settings.mail_attachments_dir) / att.file_path
    assert stored.is_file()
    assert stored.read_bytes() == payload


@pytest.mark.asyncio
async def test_inline_signature_image_is_stored_but_not_counted(db, tenants):
    """FB10 Teil 2: the count is what a PERSON would call an attachment.

    Measured on production — the operator’s reply to a supplier showed exactly one
    attachment, his Outlook signature logo, and it read as "the mail module
    swallowed my PDF". The part still has to be STORED (drop it and the body
    keeps a dead cid: reference), so the two facts are separated: stored, not
    counted.
    """
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Subject"] = "Reply with a signature logo"
    msg["From"] = "tobias@umberworks.example"
    msg["To"] = "info@fern42.example"
    msg["Message-ID"] = "<inline-1@x.example>"
    msg["Date"] = "Wed, 12 Aug 2026 18:16:05 +0200"
    msg.set_content("Please find attached the proof of payment.")
    msg.add_alternative(
        '<html><body><p>Please find attached.</p>'
        '<img src="cid:sig-logo@example"></body></html>',
        subtype="html",
    )
    # Attached to the HTML alternative, the way a mail client nests a signature.
    msg.get_payload()[1].add_related(
        b"\x89PNG fake", maintype="image", subtype="png",
        cid="<sig-logo@example>", filename="image001.png",
    )

    mail = await ingest(db, tenants, msg.as_bytes())
    rows = (await db.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).all()
    assert [r.filename for r in rows] == ["image001.png"]  # stored…
    assert mail.attachment_count == 0                       # …but not claimed


@pytest.mark.asyncio
async def test_real_attachment_still_counts_alongside_an_inline_image(db, tenants):
    """The other half: hiding inline images must not hide the document."""
    from email.message import EmailMessage

    msg = EmailMessage()
    msg["Subject"] = "Invoice plus signature"
    msg["From"] = "supplier@example.com"
    msg["To"] = "info@fern42.example"
    msg["Message-ID"] = "<inline-2@x.example>"
    msg["Date"] = "Wed, 12 Aug 2026 14:13:34 +0200"
    msg.set_content("Our invoice is attached.")
    msg.add_alternative(
        '<html><body><p>Attached.</p><img src="cid:logo2@example"></body></html>',
        subtype="html",
    )
    msg.get_payload()[1].add_related(
        b"\x89PNG fake", maintype="image", subtype="png",
        cid="<logo2@example>", filename="image001.png",
    )
    msg.add_attachment(
        b"%PDF-1.4 fake", maintype="application", subtype="pdf",
        filename="QUOTATION QU100001.PDF",
    )

    mail = await ingest(db, tenants, msg.as_bytes())
    rows = (await db.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).all()
    assert {r.filename for r in rows} == {"image001.png", "QUOTATION QU100001.PDF"}
    assert mail.attachment_count == 1


@pytest.mark.asyncio
async def test_zero_byte_part_is_not_stored_at_all(db, tenants):
    """PayGate's payment confirmation ships an empty tracking pixel; storing it
    produced a chip whose download hands back nothing."""
    mail = await ingest(db, tenants, make_raw(
        subject="Payment Confirmation", message_id="<empty-1@x.example>",
        attachments=[("payfast-by-network.png", "image/png", b"")],
    ))
    rows = (await db.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).all()
    assert rows == []
    assert mail.attachment_count == 0


# ── CRM auto-link ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_auto_link_exact_person(db, tenants):
    umber, _ = tenants
    person = Person(
        tenant_id=umber.id, first_name="Petra", last_name="Prüfer",
        primary_email="petra@pruefer-consult.example",
    )
    db.add(person)
    await db.commit()
    await db.refresh(person)

    mail = await ingest(db, tenants, make_raw(
        from_addr="Petra@Pruefer-Consult.example",  # case-insensitive match
        message_id="<crm-p1@x.example>",
    ))
    links = (await db.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    assert [(l.person_id, l.match_type) for l in links] == [(person.id, "exact_from")]


@pytest.mark.asyncio
async def test_auto_link_company_domain(db, tenants):
    umber, _ = tenants
    company = Company(
        tenant_id=umber.id, name="Riverbend Tours",
        website="https://www.riverbend-tours.example/contact",
    )
    db.add(company)
    await db.commit()
    await db.refresh(company)

    mail = await ingest(db, tenants, make_raw(
        from_addr="bookings@riverbend-tours.example",  # no exact match anywhere
        message_id="<crm-d1@x.example>",
    ))
    links = (await db.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    assert [(l.company_id, l.match_type) for l in links] == [(company.id, "domain")]


@pytest.mark.asyncio
async def test_auto_link_free_mail_never_domain_matches(db, tenants):
    umber, _ = tenants
    company = Company(
        tenant_id=umber.id, name="Gmail Shop", primary_email="gmailshop@gmail.com",
    )
    db.add(company)
    await db.commit()

    mail = await ingest(db, tenants, make_raw(
        from_addr="stranger@gmail.com", message_id="<crm-f1@x.example>",
    ))
    links = (await db.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail.id)
    )).all()
    assert links == []  # same free-mail domain must NOT link the stranger


# ── Signature + send/reply ───────────────────────────────────────


def test_signature_differs_per_user():
    from app.models.user import User as UserModel
    tobias = UserModel(email="t@x", name="Tobias Hazel", job_title="Director", phone="+27 82 000 0000")
    sabrina = UserModel(email="s@x", name="Sabrina Sampson")
    html_t, text_t = mail_smtp.render_signature(tobias, FARM_ACCOUNT)
    html_s, text_s = mail_smtp.render_signature(sabrina, FARM_ACCOUNT)
    assert "Tobias Hazel" in text_t and "Director" in text_t and "+27 82 000 0000" in text_t
    assert "Sabrina Sampson" in text_s and "Director" not in text_s
    assert html_t != html_s
    assert "Fern42" in text_t and "info@fern42.example" in text_t


@pytest.fixture
def smtp_capture(monkeypatch):
    sent = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: sent.append(msg))
    return sent


@pytest.mark.asyncio
async def test_send_reply_headers_and_sent_record(db, tenants, fern42_user, smtp_capture):
    _, fern42 = tenants
    parent = await ingest(db, tenants, make_raw(
        subject="Question", from_addr="guest@example.com",
        message_id="<q-1@example.com>", references="<q-0@example.com>",
    ))
    sent_mail = await mail_smtp.send_mail(
        db, FARM_ACCOUNT, fern42_user, fern42.id,
        to_addrs=["guest@example.com"], subject="Re: Question",
        body_html="<p>Check-in is at 14:00.</p>", reply_to_mail=parent,
    )
    await db.commit()

    # Wire headers
    assert len(smtp_capture) == 1
    wire = smtp_capture[0]
    assert wire["In-Reply-To"] == "<q-1@example.com>"
    assert wire["References"] == "<q-0@example.com> <q-1@example.com>"
    assert wire["From"] == "Fern42 <info@fern42.example>"
    assert "Check-in is at 14:00." in wire.get_body(preferencelist=("html",)).get_content()

    # Sent record
    assert sent_mail.imap_folder == "Sent"
    assert sent_mail.uid is None
    assert sent_mail.thread_id == parent.thread_id == "q-0@example.com"
    assert sent_mail.sent_by_user_id == fern42_user.id
    assert sent_mail.read_at is not None
    # Signature landed in the stored body too
    assert "Fern42" in sent_mail.body_text
    # Parent marked replied
    await db.refresh(parent)
    assert parent.replied_at is not None


# ── API level ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_inbox_soft_delete_and_search(client: AsyncClient, db, tenants, fern42_user):
    kept = await ingest(db, tenants, make_raw(
        subject="Braai SUPPLIES order", body="Charcoal and firelighters",
        message_id="<api-1@x.example>",
    ))
    deleted = await ingest(db, tenants, make_raw(
        subject="Braai cancelled", message_id="<api-2@x.example>",
    ))
    headers = auth_headers(fern42_user)

    # soft-delete the second via PATCH
    r = await client.patch(f"/api/v1/mail/{deleted.id}", headers=headers, json={"soft_deleted": True})
    assert r.status_code == 200, r.text

    r = await client.get("/api/v1/mail/inbox", headers=headers, params={"search": "braai"})
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["items"]]
    assert kept.id in ids
    assert deleted.id not in ids

    # search hits the BODY case-insensitively too
    r = await client.get("/api/v1/mail/inbox", headers=headers, params={"search": "CHARCOAL"})
    assert kept.id in [m["id"] for m in r.json()["items"]]

    # and the sender, by name and by address (BOT-1e: "what did <name> write?")
    by_sender = await ingest(db, tenants, make_raw(
        subject="Quote", body="See attached.", from_name="Quincy Sender",
        from_addr="quincy@sender.example", message_id="<api-3@x.example>",
    ))
    for term in ("quincy sender", "quincy@sender"):
        r = await client.get("/api/v1/mail/inbox", headers=headers, params={"search": term})
        assert [m["id"] for m in r.json()["items"]] == [by_sender.id], term


@pytest.mark.asyncio
async def test_inbox_read_and_star_flow(client: AsyncClient, db, tenants, fern42_user):
    mail = await ingest(db, tenants, make_raw(
        subject="Flags", message_id="<flags-1@x.example>",
    ))
    headers = auth_headers(fern42_user)

    r = await client.patch(f"/api/v1/mail/{mail.id}", headers=headers, json={"read": True, "starred": True})
    assert r.status_code == 200
    body = r.json()
    assert body["read_at"] is not None and body["starred"] is True

    r = await client.get("/api/v1/mail/inbox", headers=headers, params={"starred": True})
    assert mail.id in [m["id"] for m in r.json()["items"]]
    r = await client.get("/api/v1/mail/inbox", headers=headers, params={"read": False})
    assert mail.id not in [m["id"] for m in r.json()["items"]]


@pytest.mark.asyncio
async def test_cross_tenant_visibility(client: AsyncClient, db, tenants, admin_user, fern42_user):
    """D29 (S8, deliberate INVERSION of the S7 class-4 test): all three users
    host guests through Fern42, so the mailbox is shared working ground — a
    user whose active company is Umber sees, opens and downloads Fern42 mail."""
    mail = await ingest(db, tenants, make_raw(
        subject="Guest question via Fern42", message_id="<xt-1@x.example>",
        attachments=[("info.pdf", "application/pdf", b"pdf")],
    ))
    umber_headers = auth_headers(admin_user)  # default tenant = umber

    r = await client.get("/api/v1/mail/inbox", headers=umber_headers)
    assert mail.id in [m["id"] for m in r.json()["items"]]

    assert (await client.get(f"/api/v1/mail/{mail.id}", headers=umber_headers)).status_code == 200
    assert (await client.get(
        f"/api/v1/mail/threads/{mail.thread_id}", headers=umber_headers
    )).status_code == 200

    att = (await db.exec(
        select(MailAttachment).where(MailAttachment.mail_id == mail.id)
    )).one()
    assert (await client.get(
        f"/api/v1/mail/attachments/{att.id}/download", headers=umber_headers
    )).status_code == 200

    # Shared flags: the Umber user marks it read — the Fern42 user sees that.
    r = await client.patch(f"/api/v1/mail/{mail.id}", headers=umber_headers, json={"read": True})
    assert r.status_code == 200
    farm_view = await client.get(f"/api/v1/mail/{mail.id}", headers=auth_headers(fern42_user))
    assert farm_view.json()["read_at"] is not None


@pytest.mark.asyncio
async def test_thread_endpoint_chronological(client: AsyncClient, db, tenants, fern42_user):
    a = await ingest(db, tenants, make_raw(
        subject="Chain", message_id="<chain-a@x.example>",
    ))
    b = await ingest(db, tenants, make_raw(
        subject="Re: Chain", message_id="<chain-b@x.example>", in_reply_to="<chain-a@x.example>",
    ))
    r = await client.get(f"/api/v1/mail/threads/{a.thread_id}", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    mails = r.json()
    assert [m["id"] for m in mails] == [a.id, b.id]


@pytest.mark.asyncio
async def test_manual_link_contact(client: AsyncClient, db, tenants, fern42_user):
    umber, _ = tenants
    person = Person(tenant_id=umber.id, first_name="Manu", last_name="Link")
    db.add(person)
    await db.commit()
    await db.refresh(person)

    mail = await ingest(db, tenants, make_raw(
        from_addr="unknown@nowhere.test", message_id="<man-1@x.example>",
    ))
    headers = auth_headers(fern42_user)

    r = await client.post(
        f"/api/v1/mail/{mail.id}/link-contact", headers=headers, json={"person_id": person.id},
    )
    assert r.status_code == 200
    links = r.json()["contact_links"]
    assert [(l["person_id"], l["match_type"]) for l in links] == [(person.id, "manual")]
    assert links[0]["person_name"] == "Manu Link"

    # both/none rejected
    r = await client.post(f"/api/v1/mail/{mail.id}/link-contact", headers=headers, json={})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_send_endpoint_no_account_configured(client: AsyncClient, fern42_user, monkeypatch):
    """No account configured anywhere → clean 400. Patched explicitly —
    the test must not depend on the live .env being empty (with real
    credentials configured it would otherwise attempt an ACTUAL send)."""
    patch_accounts(monkeypatch)
    r = await client.post(
        "/api/v1/mail/send", headers=auth_headers(fern42_user),
        data={"to": "x@example.com", "subject": "Hi", "body_html": "<p>Hi</p>"},
    )
    assert r.status_code == 400
    assert "No mail account configured" in r.json()["detail"]


@pytest.mark.asyncio
async def test_reply_endpoint_e2e(client: AsyncClient, db, tenants, fern42_user, smtp_capture, monkeypatch):
    patch_accounts(monkeypatch, farm_account(tenants[1].id))

    parent = await ingest(db, tenants, make_raw(
        subject="API reply test", from_addr="guest@example.com",
        message_id="<api-rep-1@x.example>",
    ))
    r = await client.post(
        f"/api/v1/mail/{parent.id}/reply", headers=auth_headers(fern42_user),
        data={"body_html": "<p>Gladly!</p>"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["imap_folder"] == "Sent"
    assert body["subject"] == "Re: API reply test"
    assert body["to_addrs"] == ["guest@example.com"]
    assert body["thread_id"] == parent.thread_id
    assert len(smtp_capture) == 1
    assert smtp_capture[0]["In-Reply-To"] == "<api-rep-1@x.example>"


# ── Reply quotes the original (bug from production, the operator 2026-12-07) ──
#
# A reply went out with the user's text alone. The composer now seeds the
# quote into the body the same way a forward does (`lib/mailQuote.ts`); these
# bodies are what the TipTap editor makes of that seed. The server's part:
# send the body as written, quote it with ">" in the plain-text part, keep
# the threading headers and the subject single-"Re:".

EDITOR_REPLY_BODY = (
    "<p>Gladly, the cottage is free.</p>"
    "<blockquote><p>From: A Guest &lt;guest@example.com&gt;<br>Sent: 30 Nov 2026, 10:15<br>"
    "To: info@fern42.example<br>Subject: Booking</p>"
    "<p>Do you have a room in March?</p>"
    "<blockquote><p>On Monday you wrote:</p><p>We open again in March.</p></blockquote>"
    "</blockquote>"
)

EDITOR_FORWARD_BODY = (
    "<p>FYI</p>"
    "<blockquote><p>---------- Forwarded message ----------<br>From: A Guest &lt;guest@example.com&gt;<br>"
    "Date: 30 Nov 2026, 10:15<br>Subject: Booking</p><p>Do you have a room in March?</p></blockquote>"
)


def test_quoted_text_prefixes_each_level():
    text = mail_smtp.html_to_quoted_text(EDITOR_REPLY_BODY)
    lines = text.split("\n")
    assert lines[0] == "Gladly, the cottage is free."
    start = lines.index("> From: A Guest <guest@example.com>")
    assert "> Subject: Booking" in lines
    assert "> Do you have a room in March?" in lines
    # The earlier chain stays, one level deeper.
    assert ">> On Monday you wrote:" in lines
    assert ">> We open again in March." in lines
    # No unquoted line inside the quote, no marker left over.
    assert all(line.startswith(">") for line in lines[start:] if line)
    assert "" not in text and "" not in text


def test_quoted_text_without_a_quote_is_unchanged():
    for html in ["<p>Hello</p><p>Two<br>lines</p>", "<div>x &amp;lt; y</div>", ""]:
        assert mail_smtp.html_to_quoted_text(html) == mail_smtp.html_to_text(html)


def test_reply_subject_gets_re_once():
    assert mail_smtp.reply_subject("Booking") == "Re: Booking"
    assert mail_smtp.reply_subject("Re: Booking") == "Re: Booking"
    assert mail_smtp.reply_subject("RE: Booking") == "RE: Booking"
    assert mail_smtp.reply_subject("re : Booking") == "re : Booking"
    assert mail_smtp.reply_subject("Fwd: Booking") == "Re: Fwd: Booking"
    assert mail_smtp.reply_subject("Recap") == "Re: Recap"
    assert mail_smtp.reply_subject(None) == "Re:"


def test_bare_blockquotes_get_a_style_a_senders_own_stays():
    html = mail_smtp.style_blockquotes(
        '<blockquote><p>a</p><blockquote style="x:y"><p>b</p></blockquote></blockquote>'
    )
    assert html.count("border-left:3px solid #ccc") == 1
    assert '<blockquote style="x:y">' in html


@pytest.mark.asyncio
async def test_reply_carries_the_quote_and_threads(
    client: AsyncClient, db, tenants, fern42_user, smtp_capture, monkeypatch,
):
    patch_accounts(monkeypatch, farm_account(tenants[1].id))
    parent = await ingest(db, tenants, make_raw(
        subject="RE: Booking", from_addr="guest@example.com",
        message_id="<quote-2@x.example>", references="<quote-0@x.example> <quote-1@x.example>",
    ))
    r = await client.post(
        f"/api/v1/mail/{parent.id}/reply", headers=auth_headers(fern42_user),
        data={"body_html": EDITOR_REPLY_BODY, "cc": "other@example.com"},
    )
    assert r.status_code == 201, r.text
    wire = smtp_capture[0]

    # Threading: Gmail and Outlook group by these two headers.
    assert wire["In-Reply-To"] == "<quote-2@x.example>"
    assert wire["References"] == "<quote-0@x.example> <quote-1@x.example> <quote-2@x.example>"
    assert wire["Subject"] == "RE: Booking"
    assert wire["Cc"] == "other@example.com"  # reply-all goes the same way

    html = wire.get_body(preferencelist=("html",)).get_content()
    text = wire.get_body(preferencelist=("plain",)).get_content()
    # The reply's text first, the quote under it, the signature last.
    assert html.index("Gladly") < html.index("<blockquote") < html.index("Do you have a room")
    assert html.count("<blockquote") == 2
    assert "border-left:3px solid #ccc" in html
    assert "> Do you have a room in March?" in text
    assert ">> We open again in March." in text
    assert text.index("Gladly") < text.index("> From:") < text.rindex("\n--\n")

    # The Sent record holds what went out, so the ERP shows what Gmail shows.
    sent = (await db.execute(select(Mail).where(Mail.id == r.json()["id"]))).scalars().one()
    assert sent.imap_folder == "Sent"
    assert "border-left:3px solid #ccc" in sent.body_html
    assert "> Do you have a room in March?" in sent.body_text


@pytest.mark.asyncio
async def test_forward_still_carries_the_original(
    client: AsyncClient, tenants, fern42_user, smtp_capture, monkeypatch,
):
    """Regression for the 2026-11-30 forward fix: the original stays in both parts."""
    patch_accounts(monkeypatch, farm_account(tenants[1].id))
    r = await client.post(
        "/api/v1/mail/send", headers=auth_headers(fern42_user),
        data={"to": "colleague@example.com", "subject": "Fwd: Booking",
              "body_html": EDITOR_FORWARD_BODY},
    )
    assert r.status_code == 201, r.text
    wire = smtp_capture[0]
    html = wire.get_body(preferencelist=("html",)).get_content()
    text = wire.get_body(preferencelist=("plain",)).get_content()
    assert "Forwarded message" in html and "Do you have a room in March?" in html
    assert "> ---------- Forwarded message ----------" in text
    assert "> Do you have a room in March?" in text
    assert wire["In-Reply-To"] is None


# ── Review-round regression tests (Session 7 hardening) ─────────


def test_normalize_message_id_multi_and_noise():
    """Headers with several ids or leading noise must yield the FIRST id,
    not a bracket-mangled hybrid."""
    assert normalize_message_id("<a@x> <b@x>") == "a@x"
    assert normalize_message_id("Your message <a@x>") == "a@x"
    assert normalize_message_id("plain@id") == "plain@id"
    assert normalize_message_id("  <c@y>  ") == "c@y"
    assert normalize_message_id(None) is None


def test_parse_future_date_clamped():
    raw = make_raw(subject="From the future", message_id="<future-1@x.example>",
                   date="Mon, 20 Jul 2043 10:00:00 +0200")
    parsed = parse_rfc822(raw)
    assert parsed.received_at <= datetime.utcnow() + timedelta(minutes=5)


def test_parse_single_part_pdf_becomes_attachment():
    """A bare application/pdf mail must not shove BYTES into body_text —
    it becomes an attachment with an empty body."""
    raw = (
        b"From: docs@example.com\r\n"
        b"To: info@fern42.example\r\n"
        b"Subject: Bare PDF\r\n"
        b"Message-ID: <bare-1@example.com>\r\n"
        b"MIME-Version: 1.0\r\n"
        b'Content-Type: application/pdf; name="doc.pdf"\r\n'
        b'Content-Disposition: attachment; filename="doc.pdf"\r\n'
        b"Content-Transfer-Encoding: base64\r\n"
        b"\r\n" + base64.b64encode(b"%PDF-1.4 x") + b"\r\n"
    )
    parsed = parse_rfc822(raw)
    assert parsed.body_text is None and parsed.body_html is None
    assert len(parsed.attachments) == 1
    att = parsed.attachments[0]
    assert att.filename == "doc.pdf"
    assert att.mime_type == "application/pdf"
    assert att.payload == b"%PDF-1.4 x"


def test_parse_inline_cid_image_captured():
    """alternative-related layout: the inline image must be captured with its
    content_id so Session 8 can resolve cid: references in the stored HTML."""
    msg = EmailMessage()
    msg["Subject"] = "Logo"
    msg["From"] = "x@example.com"
    msg["To"] = "info@fern42.example"
    msg["Message-ID"] = "<cid-1@example.com>"
    msg.set_content("plain")
    msg.add_alternative('<p>Hi <img src="cid:logo1"></p>', subtype="html")
    msg.get_payload(1).add_related(b"\x89PNG fake", maintype="image", subtype="png", cid="<logo1>")
    parsed = parse_rfc822(msg.as_bytes())
    assert parsed.body_html and "cid:logo1" in parsed.body_html
    assert any(
        a.content_id == "logo1" and a.mime_type == "image/png" and a.payload == b"\x89PNG fake"
        for a in parsed.attachments
    )


def test_parse_forwarded_rfc822_attachment():
    """message/rfc822 parts decode to None payload — the embedded mail must be
    re-serialized as .eml, not silently dropped."""
    inner = EmailMessage()
    inner["Subject"] = "Original"
    inner["From"] = "orig@example.com"
    inner["To"] = "someone@example.com"
    inner.set_content("the original body")
    outer = email.message_from_bytes(
        make_raw(subject="Fwd: Original", message_id="<fwd-1@x.example>"), policy=policy.default
    )
    outer.add_attachment(inner)
    parsed = parse_rfc822(outer.as_bytes())
    assert any(
        a.mime_type == "message/rfc822" and b"the original body" in a.payload
        and a.filename.endswith(".eml")
        for a in parsed.attachments
    )


def test_attachment_filename_collision_never_overwrites():
    """Crafted names that collide with the dedup prefix scheme must still get
    three distinct files (two DB rows must never share one path)."""
    atts = [
        ParsedAttachment("1_a.pdf", "application/pdf", None, b"one"),
        ParsedAttachment("a.pdf", "application/pdf", None, b"two"),
        ParsedAttachment("a.pdf", "application/pdf", None, b"three"),
    ]
    saved = save_attachments_to_disk(999, 2026, atts)
    paths = [p for _, p, _ in saved]
    assert len(set(paths)) == 3
    root = Path(settings.mail_attachments_dir)
    stored = sorted((root / p).read_bytes() for p in paths)
    assert stored == [b"one", b"three", b"two"]


def test_html_to_text_strips_style_and_unescapes_once():
    html_src = (
        "<html><head><title>ignore</title><style>p{color:red}</style></head>"
        "<body><p>Fish &amp; Chips &amp;lt;3</p></body></html>"
    )
    text = mail_smtp.html_to_text(html_src)
    assert text == "Fish & Chips &lt;3"  # single unescape pass, no CSS leakage


def test_signature_html_escapes_user_fields():
    from app.models.user import User as UserModel
    u = UserModel(email="x@x", name='Bob <B> & "Co"', job_title="R&D")
    html_sig, _ = mail_smtp.render_signature(u, FARM_ACCOUNT)
    assert "<B>" not in html_sig
    assert "Bob &lt;B&gt;" in html_sig
    assert "R&amp;D" in html_sig


@pytest.mark.asyncio
async def test_poll_uidvalidity_epoch_reset(db, tenants, monkeypatch):
    """Mailbox rebuild (UIDVALIDITY change) clears stored UIDs so recycled
    server UIDs can't dedup-collide with old rows and drop new mail."""
    from app.services import mail_imap
    mail = await ingest(db, tenants, make_raw(
        subject="Old epoch", message_id="<epoch-1@x.example>",
    ), uid=42)
    await mail_imap._set_state(db, "fern42", "INBOX", 1, 50)
    await db.commit()

    monkeypatch.setattr(
        mail_imap, "_fetch_new",
        lambda account, folder, state: mail_imap.FetchResult(uidvalidity=2, baseline_uid=10),
    )
    summary = await mail_imap.poll_account(farm_account(tenants[1].id), db)
    assert summary["baselined"] is True
    await db.refresh(mail)
    assert mail.uid is None
    state = await mail_imap._get_state(db, "fern42", "INBOX")
    assert state == {"uidvalidity": 2, "last_uid": 10}


@pytest.mark.asyncio
async def test_poll_survives_poison_message(db, tenants, monkeypatch):
    """One failing ingest must neither poison the session for the rest of the
    batch nor stall the high-water mark."""
    from app.services import mail_imap
    await mail_imap._set_state(db, "fern42", "INBOX", 7, 200)
    await db.commit()

    real_ingest = mail_imap.ingest_message

    async def flaky(session, account, tenant_id, folder, uid, raw):
        if uid == 202:
            raise RuntimeError("boom")
        return await real_ingest(session, account, tenant_id, folder, uid, raw)

    monkeypatch.setattr(mail_imap, "ingest_message", flaky)
    msgs = [
        (201, make_raw(subject="ok-1", message_id="<pp-1@x.example>")),
        (202, make_raw(subject="poison", message_id="<pp-2@x.example>")),
        (203, make_raw(subject="ok-2", message_id="<pp-3@x.example>")),
    ]
    monkeypatch.setattr(
        mail_imap, "_fetch_new",
        lambda account, folder, state: mail_imap.FetchResult(uidvalidity=7, messages=msgs),
    )
    summary = await mail_imap.poll_account(farm_account(tenants[1].id), db)
    assert summary["new"] == 2
    state = await mail_imap._get_state(db, "fern42", "INBOX")
    assert state["last_uid"] == 203
    for mid in ("pp-1@x.example", "pp-3@x.example"):
        assert (await db.exec(select(Mail).where(Mail.message_id == mid))).first() is not None


class FakeIMAP:
    """Minimal imaplib.IMAP4_SSL stand-in driving the REAL _fetch_new: scripted
    SELECT/SEARCH/FETCH responses, records every uid() call. Mailbox script:
    uids 101-103 exist; FETCH of 102 fails transiently (NO)."""
    last: "FakeIMAP" = None

    def __init__(self, host, port, timeout=None, ssl_context=None):
        self.calls = []
        type(self).last = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        return ("OK", [b"ok"])

    def select(self, folder, readonly=False):
        return ("OK", [b"3"])

    def response(self, key):
        return (key, {"UIDVALIDITY": [b"7"], "UIDNEXT": [b"200"]}[key])

    def uid(self, cmd, *args):
        self.calls.append((cmd, args))
        if cmd == "search":
            return ("OK", [b"101 102 103"])
        if cmd == "fetch":
            target = args[0]
            if target == "102":
                return ("NO", [b"[SERVERBUG] transient"])
            raw = make_raw(subject=f"uid-{target}", message_id=f"<hwm-{target}@x.example>")
            return ("OK", [(f"1 (UID {target} RFC822 {{{len(raw)}}}".encode(), raw), b")"])
        raise AssertionError(f"unexpected IMAP command {cmd}")


@pytest.mark.asyncio
async def test_fetch_failure_stops_batch_high_water_mark(
    db, tenants, monkeypatch, allow_mail_outbound
):
    """THE confirmed review finding, end-to-end through the real _fetch_new +
    poll_account: a transient FETCH failure (uid 102) must stop the batch so
    the high-water mark only advances over contiguous successes (101) — NOT
    to 103, which would lose uid 102 forever. Fails on the pre-fix code."""
    from app.services import mail_imap, mail_transport
    await mail_imap._set_state(db, "fern42", "INBOX", 7, 100)
    await db.commit()

    monkeypatch.setattr(mail_transport.imaplib, "IMAP4_SSL", FakeIMAP)
    summary = await mail_imap.poll_account(farm_account(tenants[1].id), db)

    assert summary == {"account": "fern42", "new": 1, "baselined": False}
    state = await mail_imap._get_state(db, "fern42", "INBOX")
    assert state["last_uid"] == 101  # 102 stays above the mark → retried next poll
    fetched = [args[0] for cmd, args in FakeIMAP.last.calls if cmd == "fetch"]
    assert fetched == ["101", "102"]  # batch stopped — 103 never fetched
    assert (await db.exec(select(Mail).where(Mail.message_id == "hwm-101@x.example"))).first() is not None
    assert (await db.exec(select(Mail).where(Mail.message_id == "hwm-103@x.example"))).first() is None


class BaselineFakeIMAP(FakeIMAP):
    def uid(self, cmd, *args):  # noqa: ARG002
        raise AssertionError("first contact must not SEARCH/FETCH — baseline only")


@pytest.mark.asyncio
async def test_first_contact_baselines_without_ingesting(
    db, tenants, monkeypatch, allow_mail_outbound
):
    """Scope-sync 'nur ab jetzt': the very first poll of a mailbox stores
    UIDNEXT-1 and ingests NOTHING — the fake raises on any SEARCH/FETCH, so
    a backfill attempt cannot hide."""
    from app.services import mail_imap, mail_transport
    fresh = farm_account(tenants[1].id, key="fern42-fresh")

    monkeypatch.setattr(mail_transport.imaplib, "IMAP4_SSL", BaselineFakeIMAP)
    summary = await mail_imap.poll_account(fresh, db)

    assert summary == {"account": "fern42-fresh", "new": 0, "baselined": True}
    state = await mail_imap._get_state(db, "fern42-fresh", "INBOX")
    assert state == {"uidvalidity": 7, "last_uid": 199}  # UIDNEXT 200 - 1
    ingested = (await db.exec(
        select(Mail).where(Mail.account_key == "fern42-fresh")
    )).all()
    assert ingested == []


@pytest.mark.asyncio
async def test_poll_endpoint(client: AsyncClient, fern42_user, monkeypatch):
    from app.api.v1 import mail as mail_api

    async def fake_poll():
        return [{"account": "fern42", "new": 2, "baselined": False}]

    monkeypatch.setattr(mail_api, "poll_all_accounts", fake_poll)
    r = await client.post("/api/v1/mail/poll", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    assert r.json()["results"][0]["new"] == 2


@pytest.mark.asyncio
async def test_poll_endpoint_unconfigured(client: AsyncClient, fern42_user, monkeypatch):
    from app.api.v1 import mail as mail_api

    async def fake_poll():
        return []

    monkeypatch.setattr(mail_api, "poll_all_accounts", fake_poll)
    r = await client.post("/api/v1/mail/poll", headers=auth_headers(fern42_user))
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_send_endpoint_happy_path(client: AsyncClient, tenants, admin_user, smtp_capture, monkeypatch):
    """D29: sending works from ANY active company — the single configured
    account is used, and the Sent row carries the MAILBOX's tenant badge."""
    patch_accounts(monkeypatch, farm_account(tenants[1].id))
    _, fern42 = tenants
    # admin_user's active company is Umber — must still send via Fern42's box.
    r = await client.post(
        "/api/v1/mail/send", headers=auth_headers(admin_user),
        data={"to": "new@example.com", "subject": "Fresh", "body_html": "<p>Howzit</p>"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["imap_folder"] == "Sent"
    assert body["to_addrs"] == ["new@example.com"]
    assert body["tenant_id"] == fern42.id      # mailbox badge, not the user's company
    wire = smtp_capture[0]
    assert wire["From"] == "Fern42 <info@fern42.example>"
    assert wire["Date"] is not None            # RFC 5322 required — set explicitly
    assert wire["Message-ID"].endswith("@fern42.example>")


# ── Generic content types over scannable documents (2026-11-11) ──────────
#
# NightsBridge, Fabrico and Example Bank label their PDFs octet-stream (Fabrico
# receipts: image/pdf). The scanner reads by file name and would have read
# them; the mail screen offers "Read as invoice" by content type, so on exactly
# these mails the button never appeared.

from app.services.attachment_mime import effective_mime  # noqa: E402


@pytest.mark.parametrize("declared,filename,expected", [
    ("application/octet-stream", "N1000001.pdf", "application/pdf"),
    ("application/octet-stream", "INV00100001.PDF", "application/pdf"),  # Fabrico, upper case
    ("image/pdf", "repAB12.pdf", "application/pdf"),                     # Fabrico receipt
    ("application/x-download", "slip.JPG", "image/jpeg"),
    ("application/octet-stream; name=x.png", "x.png", "image/png"),
    ("application/pdf", "whatever.bin", "application/pdf"),             # a real label is kept
    ("text/plain", "notes.pdf", "text/plain"),                          # a SPECIFIC wrong label is not guessed over
    ("application/octet-stream", "statement.zip", "application/octet-stream"),
    ("application/octet-stream", "page.html", "application/octet-stream"),  # never upgraded to a renderable type
    ("application/octet-stream", "attachment", "application/octet-stream"),
    (None, None, "application/octet-stream"),
])
def test_effective_mime(declared, filename, expected):
    assert effective_mime(declared, filename) == expected


def test_parse_octet_stream_pdf_is_stored_as_pdf():
    """The ingest side: a new NightsBridge statement lands as application/pdf."""
    raw = make_raw(
        subject="NightsBridge - Statement of Account", message_id="<nb-octet-1@x.example>",
        attachments=[("N1000001.pdf", "application/octet-stream", b"%PDF-1.4 nb")],
    )
    parsed = parse_rfc822(raw)
    assert [(a.filename, a.mime_type) for a in parsed.attachments] == [
        ("N1000001.pdf", "application/pdf"),
    ]


@pytest.mark.asyncio
async def test_old_octet_stream_rows_are_served_as_pdf(client: AsyncClient, db, tenants, fern42_user):
    """The read side: rows stored before the fix still say octet-stream in the
    database, and the scan buttons key on what the API serves. No migration —
    the correction runs where the value is read, so it also covers a restore of
    an older dump."""
    mail = await ingest(db, tenants, make_raw(
        subject="Old statement", message_id="<nb-octet-2@x.example>",
        attachments=[("N1000002.pdf", "application/pdf", b"%PDF-1.4 nb")],
    ))
    att = (await db.exec(select(MailAttachment).where(MailAttachment.mail_id == mail.id))).one()
    att.mime_type = "application/octet-stream"  # what a pre-fix row holds
    db.add(att)
    await db.commit()

    r = await client.get(f"/api/v1/mail/{mail.id}", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    assert [a["mime_type"] for a in r.json()["attachments"]] == ["application/pdf"]
