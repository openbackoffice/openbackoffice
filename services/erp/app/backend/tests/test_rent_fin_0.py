"""
RENT-FIN-0 (2026-12-02) — Booking.com guest mails find their CRM contact.

Measured on the box: Booking.com gives a guest two relay addresses. The one on
the reservation (`gguest.100001@guest.booking.com`) reaches the CRM through the
NightsBridge mail; every message, and every reply to it, uses
`<reservation no.>-<random>@guest.booking.com`, which matched nobody. the operator
linked those by hand. The reservation number in
front is the key: the booking carries it as `channel_ref`.

Shared test DB: every test makes its own reservation number and its own unit,
so a re-run cannot be matched by an earlier run's rows.
"""
import itertools
import time
from datetime import date, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.booking import Booking
from app.models.booking_mail import BookingMailImport
from app.models.mail import Mail
from app.models.mail_contact_link import MailContactLink
from app.models.person import Person
from app.models.property import Property
from app.services import mail_crm_link, nightsbridge_mail as nb
from tests.conftest import auth_headers
from tests.test_bookings import make_booking
from tests.test_properties import make_property

FIXTURES = Path(__file__).parent / "fixtures"
_seq = itertools.count()


def _number() -> str:
    """A ten-digit reservation number no other run has used."""
    return f"7{int(time.time() * 1000) % 10**7:07d}{next(_seq) % 100:02d}"


def _relay(number: str) -> str:
    return f"{number}-a1b2.c3d4.e5f6.g7h8@guest.booking.com"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _guest_booking(db, tenant_id: int, number: str | None) -> tuple[Booking, Person]:
    person = Person(tenant_id=tenant_id, first_name="Ian", last_name=f"Relay{number}",
                    primary_email=f"gguest.{number}@guest.booking.com")
    prop = Property(tenant_id=tenant_id, name=f"Relay Studio {number}", type="studio")
    db.add(person)
    db.add(prop)
    await db.flush()
    booking = Booking(property_id=prop.id, check_in=date(2031, 12, 19),
                      check_out=date(2031, 12, 21), guest_name="Ian Relay",
                      channel="booking_com", channel_ref=number, crm_person_id=person.id)
    db.add(booking)
    await db.commit()
    await db.refresh(booking)
    await db.refresh(person)
    return booking, person


async def _mail(db, tenant_id: int, *, from_addr: str, to: list[str], folder: str = "INBOX",
                link: bool = True) -> Mail:
    mail = Mail(
        tenant_id=tenant_id, account_key="fern42", imap_folder=folder,
        thread_id=f"rf0-{time.time()}-{next(_seq)}",
        subject="We received this message from Ian Relay",
        from_addr=from_addr, to_addrs=to, body_html="<p>Hi</p>",
        received_at=datetime.utcnow(),
    )
    db.add(mail)
    await db.flush()
    if link:
        await mail_crm_link.auto_link(db, mail)
    await db.commit()
    await db.refresh(mail)
    return mail


async def _links(db, mail_id: int) -> list[tuple]:
    rows = (await db.exec(
        select(MailContactLink).where(MailContactLink.mail_id == mail_id)
    )).all()
    # None-safe: a link to a company (person_id None) next to one to a person
    # must give a readable assertion diff, not a TypeError from sorting.
    return sorted(((l.person_id, l.company_id, l.match_type) for l in rows),
                  key=lambda t: (t[0] or 0, t[1] or 0, t[2]))


# ── The address (pure) ───────────────────────────────────────────


@pytest.mark.parametrize("addr, number", [
    ("6100000101-a1b2.c3d4.e5f6.g7h8@guest.booking.com", "6100000101"),
    ("6100000101-A1B2.C3D4.E5F6.G7H8@Guest.Booking.com", "6100000101"),
    ("  6100000202-k9m8.n7p6.q5r4.s3t2@guest.booking.com ", "6100000202"),
    # The reservation's own address carries no number: a name and a counter.
    ("gguest.100001@guest.booking.com", None),
    ("noreply@booking.com", None),
    ("6100000101-x@booking.com", None),
    ("6100000101@guest.booking.com", None),
    (None, None),
])
def test_relay_reservation_number(addr, number):
    assert mail_crm_link.relay_reservation_number(addr) == number


# ── At ingest ────────────────────────────────────────────────────


async def test_guest_message_links_to_the_booking_guest(db, tenants):
    _, fern42 = tenants
    number = _number()
    _, person = await _guest_booking(db, fern42.id, number)

    mail = await _mail(db, fern42.id, from_addr=_relay(number), to=["info@fern42.example"])
    assert await _links(db, mail.id) == [(person.id, None, "booking_relay")]


async def test_reply_to_the_relay_links_too(db, tenants):
    """the operator’s answers sit in Sent, addressed to the relay — same key.

    The sender is an address nothing in the CRM can match. It used to be the
    real mailbox address, which the suite does not know as an own account: once
    an earlier test left the company's own CRM card (D168, same e-mail), the
    mail got a second link and the full run failed here (RENT-FIN-2).
    """
    _, fern42 = tenants
    number = _number()
    _, person = await _guest_booking(db, fern42.id, number)

    mail = await _mail(db, fern42.id, from_addr=f"reply@rf0-{number}.invalid", to=[_relay(number)],
                       folder="Sent")
    assert await _links(db, mail.id) == [(person.id, None, "booking_relay")]


async def test_unknown_reservation_links_nothing(db, tenants):
    _, fern42 = tenants
    mail = await _mail(db, fern42.id, from_addr=_relay(_number()), to=["info@fern42.example"])
    assert await _links(db, mail.id) == []


async def test_booking_of_the_other_company_is_not_used(db, tenants):
    """Tenant isolation: the number is looked up in the mailbox's company."""
    umber, fern42 = tenants
    number = _number()
    await _guest_booking(db, umber.id, number)

    mail = await _mail(db, fern42.id, from_addr=_relay(number), to=["info@fern42.example"])
    assert await _links(db, mail.id) == []


# ── Later: the pass after the import, and a number typed in ──────


async def test_pass_links_mails_that_came_before_the_booking(db, tenants):
    """A guest writes before the booking mail is imported (or before RENT-FIN-0
    existed): the mail stays unlinked at ingest and the pass catches it."""
    _, fern42 = tenants
    number = _number()
    mail = await _mail(db, fern42.id, from_addr=_relay(number), to=["info@fern42.example"])
    assert await _links(db, mail.id) == []

    _, person = await _guest_booking(db, fern42.id, number)
    assert await mail_crm_link.link_relay_mails(db, [number]) == 1
    await db.commit()
    assert await _links(db, mail.id) == [(person.id, None, "booking_relay")]

    # Idempotent: a second pass adds nothing.
    assert await mail_crm_link.link_relay_mails(db, [number]) == 0


async def test_pass_keeps_a_manual_link_and_adds_no_twin(db, tenants):
    """the operator’s hand-made links on the existing mails stay as they are."""
    _, fern42 = tenants
    number = _number()
    _, person = await _guest_booking(db, fern42.id, number)
    mail = await _mail(db, fern42.id, from_addr=_relay(number), to=["info@fern42.example"],
                       link=False)
    await mail_crm_link.create_manual_link(db, mail, person_id=person.id)
    await db.commit()

    assert await mail_crm_link.link_relay_mails(db, [number]) == 0
    assert await _links(db, mail.id) == [(person.id, None, "manual")]


async def test_number_typed_on_the_booking_links_existing_mails(
    client: AsyncClient, db, admin_user,
):
    """A stay captured without the number (three such stays on the box): typing it in —
    spaces and all, as copied from the extranet — links the waiting mails."""
    headers = auth_headers(admin_user)
    number = _number()
    prop = await make_property(client, headers, name=f"Relay Form House {number}")
    booking = await make_booking(
        client, headers, prop["id"], start=date(2031, 6, 1),
        guest_name=f"Gill Typed{number}", guest_email=f"jtyped.{number}@example.com",
    )
    mail = await _mail(db, prop["tenant_id"], from_addr=_relay(number),
                       to=["info@fern42.example"])
    assert await _links(db, mail.id) == []

    spaced = f"{number[:4]} {number[4:7]} {number[7:]}"
    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"channel_ref": spaced})
    assert r.status_code == 200, r.text
    assert r.json()["channel_ref"] == number
    assert await _links(db, mail.id) == [(booking["crm_person_id"], None, "booking_relay")]

    r = await client.put(f"/api/v1/bookings/{booking['id']}", headers=headers,
                         json={"channel_ref": "  "})
    assert r.status_code == 200 and r.json()["channel_ref"] is None


# ── The NightsBridge mail carries the number ─────────────────────


def test_parser_reads_booking_com_and_airbnb_numbers():
    new = nb.parse_mail(
        "Booking for Fern42 (10001) - Booking.com, Saturday, 11 December 2027",
        (FIXTURES / "nightsbridge_booking.html").read_text(encoding="utf-8"),
    )
    assert new.ota_ref == "6800000001"
    cancel = nb.parse_mail(
        "Cancellation of Booking ID - 120000014",
        (FIXTURES / "nightsbridge_cancel.html").read_text(encoding="utf-8"),
    )
    assert cancel.ota_ref == "6400000002"
    # Measured 2026-12-02: "AirBnB ID HMEXAMPLE02" in a new booking mail; the
    # fixture carries a replaced code of the same shape.
    airbnb = nb.parse_mail(
        "Booking for Fern42 (10001) - Airbnb, Saturday, 11 December 2027",
        (FIXTURES / "nightsbridge_rent_mail_1_airbnb.html").read_text(encoding="utf-8"),
    )
    assert airbnb.ota_ref == "HMEXAMPLE01"


@pytest.mark.parametrize("text, number", [
    ("Booking.COM ID = 6100000303", "6100000303"),
    ("Booking.com ID: 6100000404", "6100000404"),
    ("AirBnB ID HMEXAMPLE02", "HMEXAMPLE02"),
    ("Airbnb ID: HMEXAMPLE03", "HMEXAMPLE03"),
    ("Source: Own web site.", None),
])
def test_channel_number_spellings(text, number):
    assert nb._channel_number(text) == number


async def test_backfill_gives_old_imports_their_number(db, tenants):
    """Rows imported before RENT-FIN-0: the Airbnb code was never read and no
    booking had `channel_ref`. The pass fills both, and leaves a typed one."""
    _, fern42 = tenants
    code = f"HMRF0{_number()[-6:]}"
    booking, _ = await _guest_booking(db, fern42.id, None)
    mail = Mail(
        tenant_id=fern42.id, account_key="fern42", imap_folder="INBOX",
        thread_id=f"rf0-bf-{code}", subject="Booking for Fern42 (10001) - Airbnb",
        from_addr="booking@nightsbridge.co.za", to_addrs=["info@fern42.example"],
        body_html=f"<p>Source: Airbnb</p><p>AirBnB ID {code}</p>", received_at=datetime.utcnow(),
    )
    db.add(mail)
    await db.flush()
    row = BookingMailImport(tenant_id=fern42.id, mail_id=mail.id, kind="new", status="created",
                            source_label="Airbnb", booking_id=booking.id)
    db.add(row)
    typed, _ = await _guest_booking(db, fern42.id, "TYPED-BY-HAND")
    db.add(BookingMailImport(tenant_id=fern42.id, kind="new", status="created",
                             source_label="Booking.com", ota_ref="5999999999",
                             booking_id=typed.id))
    await db.commit()

    await nb.backfill_channel_refs(db)
    await db.commit()
    await db.refresh(booking)
    await db.refresh(row)
    await db.refresh(typed)
    assert row.ota_ref == code
    assert booking.channel_ref == code
    assert typed.channel_ref == "TYPED-BY-HAND"
