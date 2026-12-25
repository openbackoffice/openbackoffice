"""
RENT-FIN-1 (2026-12-02) — payments for stays as rows, status in words, the
payment mails, the one-off sheet reconciliation.

The fixtures keep the markup of mails measured on the box (PayBridge card
payment, card payment link, reversal) and in the owner's Gmail (Airbnb payout,
German); every value in them is invented.

Shared test DB: every test makes its own booking numbers and payment ids, so
an earlier test's rows cannot answer for this one.
"""

import itertools
import time

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path


import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.booking import Booking
from app.models.invoice import Invoice
from app.models.mail import Mail
from app.models.property import Property
from app.models.rental_payment import (
    RentalMailRead,
    RentalPayment,
    RentalPaymentAllocation,
    RentalPaymentLink,
    RentalPaymentReview,
)
from app.services import rental_payment_mail as rpm
from app.services import rental_payments as rp
from tests.conftest import auth_headers, create_user_with_modules

FIXTURES = Path(__file__).parent / "fixtures"
CARD_HTML = (FIXTURES / "paybridge_card_payment.html").read_text(encoding="utf-8")
LINK_HTML = (FIXTURES / "paybridge_payment_link.html").read_text(encoding="utf-8")
REVERSAL_HTML = (FIXTURES / "paybridge_reversal.html").read_text(encoding="utf-8")
AIRBNB_HTML = (FIXTURES / "airbnb_payout_de.html").read_text(encoding="utf-8")
AIRBNB_SUBJECT = "Wir haben eine Auszahlung in Höhe von R6’120.40 ZAR gesendet"
_seq = itertools.count()


def _n(width: int = 9) -> str:
    """A number no other test (or run) has used."""
    return f"{int(time.time() * 1000) % 10**6:06d}{next(_seq) % 1000:03d}"[-width:].rjust(width, "8")


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


async def _booking(db, tenant_id: int, *, nb: str | None = None, value: str = "9600.00",
                   channel: str = "direct", channel_ref: str | None = None,
                   check_in: date = date(2031, 12, 18), nights: int = 4,
                   collection: str | None = None, status: str = "confirmed") -> Booking:
    prop = Property(tenant_id=tenant_id, name=f"RF1 Unit {_n()}", type="studio")
    db.add(prop)
    await db.flush()
    b = Booking(property_id=prop.id, check_in=check_in, check_out=check_in + timedelta(days=nights),
                guest_name="Erin Example", channel=channel, platform_ref=f"NB-{nb}" if nb else None,
                channel_ref=channel_ref, booking_value=Decimal(value) if value else None,
                collection=collection, status=status)
    db.add(b)
    await db.commit()
    await db.refresh(b)
    return b


async def _mail(db, tenant_id: int, *, sender: str, subject: str, html: str,
                account: str = "fern42", received: datetime | None = None) -> Mail:
    m = Mail(tenant_id=tenant_id, account_key=account, imap_folder="INBOX",
             thread_id=f"rf1-{time.time()}-{next(_seq)}", subject=subject, from_addr=sender,
             to_addrs=["info@example.org"], body_html=html,
             received_at=received or datetime.utcnow())
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


def _card(nb: str, payment_id: str, amount: str = "4800.00") -> tuple[str, str]:
    html = (CARD_HTML.replace("120000101", nb).replace("9900101", payment_id)
            .replace("R4800.00", f"R{amount}"))
    return f"Credit card payment - Booking No.:{nb}  [3D Secure]", html


def _link(nb: str, code: str) -> tuple[str, str]:
    return (f"Credit card payment link - Booking No.: {nb}",
            LINK_HTML.replace("120000101", nb).replace("abc123xyz", code))


def _reversal(nb: str, payment_id: str, reversal_id: str, amount: str) -> tuple[str, str]:
    html = (REVERSAL_HTML.replace("120000101", nb).replace("9900101", payment_id)
            .replace("9900102", reversal_id).replace("R4620.00", f"R{amount}"))
    return f"Credit Card reversal on booking ID {nb}", html


async def _allocations(db, booking_id: int) -> list[tuple[RentalPaymentAllocation, RentalPayment]]:
    return list((await db.exec(
        select(RentalPaymentAllocation, RentalPayment)
        .join(RentalPayment, RentalPayment.id == RentalPaymentAllocation.payment_id)
        .where(RentalPaymentAllocation.booking_id == booking_id)
        .order_by(RentalPayment.id)
    )).all())


# ── Parsing (pure) ───────────────────────────────────────────────


def test_parse_card_payment():
    p = rpm.parse_card(*_card("120000101", "9900101"))
    assert (p.payment_id, p.booking_id, p.amount) == ("9900101", "120000101", Decimal("4800.00"))
    assert p.paid_on == date(2026, 12, 2)


def test_parse_link_reversal_and_payout():
    link = rpm.parse_link(*_link("120000101", "abc123xyz"))
    assert (link.link_code, link.booking_id, link.amount) == ("abc123xyz", "120000101", Decimal("4800.00"))
    rev = rpm.parse_refund(*_reversal("120000101", "9900101", "9900102", "4620.00"))
    assert (rev.reversal_id, rev.payment_id, rev.amount, rev.paid_on) == (
        "9900102", "9900101", Decimal("4620.00"), date(2026, 11, 2))
    payout = rpm.parse_airbnb_payout(AIRBNB_SUBJECT, AIRBNB_HTML)
    assert payout.total == Decimal("6120.40")
    assert payout.payout_id == "PAYOUTEXAMPLE0001"
    assert payout.stays == [("HMEXAMPLE11", Decimal("4112.40")), ("HMEXAMPLE22", Decimal("2008.00"))]


def test_card_without_success_line_is_unreadable():
    subject, html = _card("120000101", "9900101")
    with pytest.raises(rpm.UnreadablePaymentMail):
        rpm.parse_card(subject, html.replace("successfully debited", "declined"))


@pytest.mark.parametrize("sender, subject, kind", [
    ("paybridge@nightsbridge.co.za", "Credit card payment - Booking No.:1  [3D Secure]", "card"),
    ("paybridge@nightsbridge.co.za", "Credit card payment - Booking No.:1", "card"),
    # Measured from both domains; the link subject starts like the card subject.
    ("noreply@nightsbridge.com", "Credit card payment link - Booking No.: 1", "link"),
    ("noreply@nightsbridge.co.za", "Credit card payment link - Booking No.: 1", "link"),
    ("paybridge@nightsbridge.co.za", "Credit Card reversal on booking ID 1", "refund"),
    ("automated@airbnb.com", AIRBNB_SUBJECT, "airbnb_payout"),
    ("automated@airbnb.com", "We sent a payout of R1.00 ZAR", "airbnb_payout"),
    # Not ours to read: booking mails, statements, look-alikes from elsewhere.
    ("booking@nightsbridge.co.za", "Booking for Example (1) - Booking.com, Monday", None),
    ("accounts@nightsbridge.co.za", "NightsBridge - Statement of Account", None),
    ("someone@example.org", "Credit card payment - Booking No.:1", None),
    ("automated@airbnb.com", "Reservation confirmed - arrives Dec 26", None),
])
def test_classify(sender, subject, kind):
    assert rpm.classify(sender, subject) == kind


def _english(code: str = "HMEXAMPLE33", payout: str = "0EXAMPLE1payout2ID3") -> str:
    """The English wording, measured 2026-12-19, every value invented."""
    lines = ["R5,100.50 ZAR was sent today",
             "Your money was sent on December 14 and should arrive by December 21, 2031.",
             "View earnings", "Bank account", "Example Host Ltd, Checking 0000 (ZAR)",
             "Airbnb account ID", "10000001", "Payout ID", payout, "Details",
             "Erin Example", "R5,100.50 ZAR", "Home • 12/13/2031 - 12/16/2031",
             "Example Listing (1000000000000000001)", code, "Total paid:", "R5,100.50 ZAR"]
    return ('<div><a href="https://www.airbnb.com/x?payoutTransaction=ANOTHERNUMBER01&amp;c=1">x</a>'
            + "".join(f"<p>{ln}</p>" for ln in lines) + "</div>")


ENGLISH_SUBJECT = "We sent a payout of R5,100.50 ZAR"


def test_english_payout():
    payout = rpm.parse_airbnb_payout(ENGLISH_SUBJECT, _english())
    assert payout.total == Decimal("5100.50")
    assert payout.stays == [("HMEXAMPLE33", Decimal("5100.50"))]
    # The id on Airbnb's own statement, not the one in the button's link.
    assert payout.payout_id == "0EXAMPLE1payout2ID3"


def test_a_payout_in_a_new_wording_is_not_guessed():
    with pytest.raises(rpm.UnreadablePaymentMail):
        rpm.parse_airbnb_payout("Votre payout de R6,120.40 ZAR", _english())
    with pytest.raises(rpm.UnreadablePaymentMail):
        rpm.parse_airbnb_payout(ENGLISH_SUBJECT, _english().replace("HMEXAMPLE33", ""))


@pytest.mark.parametrize("text, amount", [
    ("R11092.50", "11092.50"), ("R1,913.00", "1913.00"), ("R4’412.12 ZAR", "4412.12"),
    ("R 12 465.99", "12465.99"), ("no amount", None),
])
def test_parse_amount(text, amount):
    assert rpm.parse_amount(text) == (Decimal(amount) if amount else None)


def test_expected_payout_and_due_day():
    b = Booking(property_id=1, check_in=date(2031, 12, 15), check_out=date(2031, 12, 18),
                channel="booking_com", created_at=datetime(2031, 1, 1))
    # 18.12.2031 is a Thursday: the payout is the NEXT Thursday.
    assert b.check_out.weekday() == 3
    assert rp.expected_payout(b, date(2031, 12, 1)) == date(2031, 12, 25)
    b.channel = "airbnb"
    assert rp.expected_payout(b, date(2031, 12, 1)) == date(2031, 12, 16)
    # Due: link + 3 days; without a link 30 days before arrival …
    assert rp.due_date(b, datetime(2031, 11, 15, 2, 59)) == date(2031, 11, 18)
    assert rp.due_date(b, None) == date(2031, 11, 15)
    # … but not before 3 days after the booking was made, and never after arrival.
    b.created_at = datetime(2031, 12, 1)
    assert rp.due_date(b, None) == date(2031, 12, 4)
    b.created_at = datetime(2031, 12, 14)
    assert rp.due_date(b, None) == date(2031, 12, 15)


# ── Mails → rows ─────────────────────────────────────────────────


async def test_card_mail_in_two_mailboxes_is_one_payment(db, tenants):
    _, fern42 = tenants
    nb, pid = _n(), _n(8)
    booking = await _booking(db, fern42.id, nb=nb, value="9600.00")
    subject, html = _card(nb, pid)
    first = await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    second = await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject,
                         html=html, account="u36-fern42")
    await rpm.ingest_pending(db)

    rows = await _allocations(db, booking.id)
    assert len(rows) == 1
    alloc, payment = rows[0]
    assert (payment.source, payment.external_id, payment.amount_gross) == (
        "paybridge_card", pid, Decimal("4800.00"))
    assert payment.mail_id == first.id and payment.fee is None
    reads = {r.mail_id: r.outcome for r in (await db.exec(
        select(RentalMailRead).where(RentalMailRead.mail_id.in_([first.id, second.id])))).all()}
    assert reads == {first.id: "payment", second.id: "duplicate"}

    await db.refresh(booking)
    assert booking.collection == "we_collect"            # direct booking
    money = await rp.money_for(db, booking, date(2031, 10, 1))
    assert (money.paid, money.open) == (Decimal("4800.00"), Decimal("4800.00"))
    assert money.status_text == "Deposit paid, balance due 18.11"

    # A second pass reads nothing again.
    report = await rpm.ingest_pending(db)
    assert len(await _allocations(db, booking.id)) == 1
    assert report["read"] == 0


async def test_payment_before_its_booking_is_attached_later(db, tenants):
    _, fern42 = tenants
    nb, pid = _n(), _n(8)
    subject, html = _card(nb, pid, "1500.00")
    await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    await rpm.ingest_pending(db)
    payment = (await db.exec(select(RentalPayment).where(RentalPayment.external_id == pid))).one()
    assert payment.booking_ref == f"NB-{nb}"
    assert payment in await rp.unallocated(db, [fern42.id])

    booking = await _booking(db, fern42.id, nb=nb)
    await rpm.ingest_pending(db)
    [(alloc, _)] = await _allocations(db, booking.id)
    assert alloc.amount == Decimal("1500.00")


async def test_payment_mail_never_crosses_the_company(db, tenants):
    """The payment's company is the mailbox's. A booking with the same number
    in the OTHER company is not attached (CLAUDE.md §4)."""
    umber, fern42 = tenants
    nb, pid = _n(), _n(8)
    other = await _booking(db, fern42.id, nb=nb)
    subject, html = _card(nb, pid)
    await _mail(db, umber.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html,
                account="umber")
    await rpm.ingest_pending(db)
    payment = (await db.exec(select(RentalPayment).where(RentalPayment.external_id == pid))).one()
    assert payment.tenant_id == umber.id
    assert await _allocations(db, other.id) == []
    # Two locks, each tested on its own: the lookup stays in the company …
    assert await rp.booking_by_ref(db, umber.id, nb) is None
    assert (await rp.booking_by_ref(db, fern42.id, nb)).id == other.id
    # … and attaching refuses a booking of another company even when handed one.
    assert await rp.allocate(db, payment, other) is None
    assert await _allocations(db, other.id) == []


async def test_link_mail_sets_the_due_day(db, tenants):
    _, fern42 = tenants
    nb, code = _n(), f"lk{_n()}"
    booking = await _booking(db, fern42.id, nb=nb, check_in=date(2031, 12, 18))
    subject, html = _link(nb, code)
    sent = datetime(2031, 11, 18, 2, 59)
    await _mail(db, fern42.id, sender="noreply@nightsbridge.co.za", subject=subject, html=html,
                received=sent)
    await _mail(db, fern42.id, sender="noreply@nightsbridge.co.za", subject=subject, html=html,
                account="u36-fern42", received=sent)
    await rpm.ingest_pending(db)

    links = (await db.exec(select(RentalPaymentLink).where(RentalPaymentLink.link_code == code))).all()
    assert len(links) == 1 and links[0].booking_id == booking.id and links[0].sent_at == sent
    money = await rp.money_for(db, booking, date(2031, 11, 20))
    assert money.status_text == "Payment due 21.11"
    money = await rp.money_for(db, booking, date(2031, 11, 22))
    assert (money.status, money.status_text) == ("overdue", "Overdue")


async def test_reversal_takes_the_money_back(db, tenants):
    _, fern42 = tenants
    nb, pid, rid = _n(), _n(8), _n(8)
    booking = await _booking(db, fern42.id, nb=nb, value="9600.00")
    for subject, html in (_card(nb, pid, "4800.00"), _reversal(nb, pid, rid, "4620.00")):
        await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    await rpm.ingest_pending(db)
    rows = await _allocations(db, booking.id)
    assert [p.source for _, p in rows] == ["paybridge_card", "refund"]
    card, refund = rows[0][1], rows[1][1]
    assert refund.amount_gross == Decimal("-4620.00") and refund.reverses_payment_id == card.id
    money = await rp.money_for(db, booking, date(2031, 10, 1))
    assert money.paid == Decimal("180.00")


async def test_airbnb_payout_pays_two_stays(db, tenants):
    _, fern42 = tenants
    code_a, code_b = f"HMRF1A{_n(6)}", f"HMRF1B{_n(6)}"
    a = await _booking(db, fern42.id, channel="airbnb", channel_ref=code_a, value="5000.00",
                       check_in=date(2031, 12, 1), nights=3)
    b = await _booking(db, fern42.id, channel="airbnb", channel_ref=code_b, value="2443.00",
                       check_in=date(2031, 12, 2), nights=1)
    html = (AIRBNB_HTML.replace("HMEXAMPLE11", code_a).replace("HMEXAMPLE22", code_b)
            .replace("PAYOUTEXAMPLE0001", f"PAYOUTRF1{_n()}"))
    money = await rp.money_for(db, a, date(2031, 12, 1))
    assert (money.collection, money.status_text) == ("platform_collects", "Payout expected 02.12")

    await _mail(db, fern42.id, sender="automated@airbnb.com", subject=AIRBNB_SUBJECT, html=html)
    await rpm.ingest_pending(db)
    [(alloc_a, payout)] = await _allocations(db, a.id)
    [(alloc_b, _)] = await _allocations(db, b.id)
    assert payout.source == "airbnb_payout" and payout.amount_net == Decimal("6120.40")
    # Booked at the stay's value; Airbnb's cut is the fee.
    assert (alloc_a.amount, alloc_a.fee) == (Decimal("5000.00"), Decimal("887.60"))
    assert (alloc_b.amount, alloc_b.fee) == (Decimal("2443.00"), Decimal("435.00"))
    money = await rp.money_for(db, a, date(2031, 12, 5))
    assert (money.status_text, money.fees, money.net_received) == (
        "Paid", Decimal("887.60"), Decimal("4112.40"))


async def test_a_rebooked_stay_beats_its_cancelled_version(db, tenants):
    """The guest changed the dates: both bookings carry the same Airbnb code."""
    _, fern42 = tenants
    code = f"HMRF1R{_n(6)}"
    old = await _booking(db, fern42.id, channel="airbnb", channel_ref=code, status="cancelled")
    # Alone, a cancelled booking still takes its money: there can be a payout.
    assert (await rp.booking_by_ref(db, fern42.id, code)).id == old.id
    live = await _booking(db, fern42.id, channel="airbnb", channel_ref=code)
    assert (await rp.booking_by_ref(db, fern42.id, code)).id == live.id
    # Two live ones stay a question for a person.
    await _booking(db, fern42.id, channel="airbnb", channel_ref=code)
    assert await rp.booking_by_ref(db, fern42.id, code) is None


async def test_a_mail_nobody_could_read_is_read_once_the_wording_is_known(db, tenants):
    """Two copies sat on the list as unreadable when English was learned."""
    _, fern42 = tenants
    code, ref = f"HMRF1C{_n(6)}", f"0PAYOUTRF1{_n()}"
    stay = await _booking(db, fern42.id, channel="airbnb", channel_ref=code, value="6000.00",
                          check_in=date(2031, 12, 13), nights=3)
    mails = [await _mail(db, fern42.id, sender="automated@airbnb.com", subject=ENGLISH_SUBJECT,
                         html=html, account=box)
             for html, box in ((_english(code, ref), "fern42"), (_english(code, ref), "u36-fern42"),
                               (_english(code, ref), "third"), ("<p>nothing in it</p>", "fourth"))]
    reads = [RentalMailRead(tenant_id=fern42.id, mail_id=m.id, kind="airbnb_payout",
                            outcome="unreadable", error="not measured yet") for m in mails]
    reads[2].dismissed_at = datetime.utcnow()   # somebody dealt with this one
    for r in reads:
        db.add(r)
    await db.commit()
    ids, stay_id = [m.id for m in mails], stay.id

    await rpm.ingest_pending(db)
    await rpm.ingest_pending(db)
    # The one that stays unreadable is tried on every pass. That must not expire
    # what the caller has loaded: the next attribute would be a MissingGreenlet.
    assert [m.id for m in mails] == ids
    [(alloc, payout)] = await _allocations(db, stay_id)
    assert (payout.external_id, alloc.amount, alloc.fee) == (ref, Decimal("6000.00"), Decimal("899.50"))
    outcomes = {r.mail_id: r.outcome for r in (await db.exec(
        select(RentalMailRead).where(RentalMailRead.mail_id.in_(ids))
        .execution_options(populate_existing=True))).all()}
    assert [outcomes[i] for i in ids] == ["payout", "duplicate", "unreadable", "unreadable"]


# ── A payment nobody could match ─────────────────────────────────


async def _loose(db, tenant_id: int, **kw) -> RentalPayment:
    fields = {"source": "paybridge_card", "external_id": f"L{_n()}", "paid_on": date(2031, 12, 17),
              "amount_gross": Decimal("1800.00"), "currency": "XXX", "origin": "mail",
              "booking_ref": f"NB-{_n()}", **kw}
    p = RentalPayment(tenant_id=tenant_id, **fields)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


async def test_a_loose_payment_goes_to_the_stay_a_person_picks(client: AsyncClient, admin_user, tenants, db):
    """the operator, 2026-12-19: he knew whose money it was and had nowhere to say so."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    mail = await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject="x",
                       html="<p>Card holder: Robin  Samplename</p>")
    guest = await _booking(db, fern42.id, channel="airbnb", check_in=date(2031, 12, 1), nights=2)
    guest.guest_name = "Robin Samplename"
    db.add(guest)
    near = await _booking(db, fern42.id, check_in=date(2031, 12, 16), nights=4)
    far = await _booking(db, fern42.id, check_in=date(2033, 12, 16))
    foreign = await _booking(db, umber.id, check_in=date(2031, 12, 16))
    p = await _loose(db, fern42.id, mail_id=mail.id)
    url = f"/api/v1/rental-payments/{p.id}"

    todo = (await client.get("/api/v1/rental-payments/todo", headers=headers)).json()
    [item] = [i for i in todo if i.get("payment_id") == p.id]
    assert item["kind"] == "unattached_payment" and item["label"].startswith("Card payment")

    stays = (await client.get(f"{url}/stays", headers=headers)).json()
    ids = [s["booking_id"] for s in stays]
    assert ids[0] == guest.id and stays[0]["suggested"]
    assert near.id in ids and not any(s["suggested"] for s in stays[1:])
    assert far.id not in ids and foreign.id not in ids

    # Another company's stay is refused even when asked for by its number.
    r = await client.post(f"{url}/attach", headers=headers, json={"booking_id": foreign.id})
    assert r.status_code == 422
    assert await _allocations(db, foreign.id) == []

    r = await client.post(f"{url}/attach", headers=headers, json={"booking_id": guest.id})
    assert r.status_code == 200, r.text
    assert [x["amount"] for x in r.json()["payments"]] == ["1800.00"]
    todo = (await client.get("/api/v1/rental-payments/todo", headers=headers)).json()
    assert not [i for i in todo if i.get("payment_id") == p.id]
    # Once, and for good: not a second time by hand, and not when a booking
    # with the mail's own number turns up later.
    assert (await client.post(f"{url}/attach", headers=headers, json={"booking_id": near.id})).status_code == 409
    late = await _booking(db, fern42.id, nb=p.booking_ref.removeprefix("NB-"))
    await rpm.ingest_pending(db)
    assert await _allocations(db, late.id) == []


async def test_a_loose_payout_books_the_platforms_cut(client: AsyncClient, admin_user, tenants, db):
    _, fern42 = tenants
    stay = await _booking(db, fern42.id, channel="airbnb", value="2000.00", check_in=date(2031, 12, 16))
    p = await _loose(db, fern42.id, source="airbnb_payout", amount_gross=Decimal("1700.00"))
    r = await client.post(f"/api/v1/rental-payments/{p.id}/attach", headers=auth_headers(admin_user),
                          json={"booking_id": stay.id})
    assert r.status_code == 200, r.text
    [(alloc, _)] = await _allocations(db, stay.id)
    assert (alloc.amount, alloc.fee) == (Decimal("2000.00"), Decimal("300.00"))


async def test_attaching_needs_the_company_and_the_right(client: AsyncClient, admin_user, tenants, db):
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    stay = await _booking(db, fern42.id)
    p = await _loose(db, fern42.id)
    url = f"/api/v1/rental-payments/{p.id}"
    stranger = await create_user_with_modules(
        client, admin, umber.id, f"rf1.attach.{_n()}@example.com", {"rentals": "manage"}, tenant_ids=[umber.id])
    assert (await client.get(f"{url}/stays", headers=stranger)).status_code == 404
    assert (await client.post(f"{url}/attach", headers=stranger, json={"booking_id": stay.id})).status_code == 404
    reader = await create_user_with_modules(
        client, admin, fern42.id, f"rf1.read.{_n()}@example.com", {"rentals": "view"}, tenant_ids=[fern42.id])
    assert (await client.post(f"{url}/attach", headers=reader, json={"booking_id": stay.id})).status_code == 403
    assert await _allocations(db, stay.id) == []


# ── The old field ────────────────────────────────────────────────


async def test_old_field_becomes_rows_or_a_check_list_item(db, tenants):
    _, fern42 = tenants
    # 1. A card deposit whose PayBridge mail is there: the mail's row, nothing else.
    nb, pid = _n(), _n(8)
    explained = await _booking(db, fern42.id, nb=nb)
    explained.amount_prepaid = Decimal("4800.00")
    # 2. The platform collects: the old value meant "the platform has it".
    platform = await _booking(db, fern42.id, channel="airbnb", value="3000.00")
    platform.amount_prepaid = Decimal("3000.00")
    # 3. Typed by hand, nothing explains it.
    typed = await _booking(db, fern42.id, channel="direct", value="5000.00")
    typed.amount_prepaid = Decimal("2000.00")
    for b in (explained, platform, typed):
        db.add(b)
    await db.commit()
    subject, html = _card(nb, pid)
    await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    await rpm.ingest_pending(db)

    for b in (explained, platform, typed):
        await db.refresh(b)
        assert b.amount_prepaid is None
    assert [p.source for _, p in await _allocations(db, explained.id)] == ["paybridge_card"]
    assert await _allocations(db, platform.id) == []
    [(alloc, legacy)] = await _allocations(db, typed.id)
    assert (legacy.source, legacy.origin, alloc.amount) == ("legacy", "conversion", Decimal("2000.00"))
    review = (await db.exec(select(RentalPaymentReview).where(
        RentalPaymentReview.booking_id == typed.id))).one()
    assert review.kind == "legacy_amount" and review.status == "open"
    assert (await rp.money_for(db, typed, date(2031, 10, 1))).status_text == "To clarify"
    # The Bitcoin page keeps asking for exactly the rest.
    from app.services import booking_bitcoin
    assert await booking_bitcoin.open_amount(db, typed) == Decimal("3000.00")
    assert await booking_bitcoin.open_amount(db, platform) == Decimal("0.00")


# ── API ──────────────────────────────────────────────────────────


async def _api_booking(client, headers, tenant_id: int, value: str = "4000.00", **extra) -> dict:
    r = await client.post("/api/v1/properties", headers=headers, json={
        "name": f"RF1 API Unit {_n()}", "type": "studio", "tenant_id": tenant_id})
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": r.json()["id"], "check_in": "2031-11-10", "check_out": "2031-11-12",
        "booking_value": value, "channel": "direct", **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def test_manual_payment_lifecycle(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _api_booking(client, headers, fern42.id, collection="we_collect")
    url = f"/api/v1/bookings/{b['id']}/payments"
    ref = f"EFT{_n()}"
    r = await client.post(url, headers=headers, json={
        "source": "eft", "paid_on": "2031-10-01", "amount": "1000.00", "external_id": ref})
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["paid"], out["open"], out["status"]) == ("1000.00", "3000.00", "deposit_paid")
    [line] = out["payments"]
    assert line["editable"] and line["state"] == "announced"

    # Same reference twice is refused; nonsense is refused.
    assert (await client.post(url, headers=headers, json={
        "source": "eft", "paid_on": "2031-10-01", "amount": "5", "external_id": ref})).status_code == 409
    assert (await client.post(url, headers=headers, json={
        "source": "refund", "paid_on": "2031-10-01", "amount": "5"})).status_code == 422
    assert (await client.post(url, headers=headers, json={
        "source": "legacy", "paid_on": "2031-10-01", "amount": "5"})).status_code == 422

    # The monthly bank tick.
    r = await client.patch(f"/api/v1/rental-payments/{line['id']}", headers=headers,
                           json={"state": "bank_confirmed"})
    assert r.status_code == 200, r.text
    out = (await client.get(url, headers=headers)).json()
    assert out["payments"][0]["state"] == "bank_confirmed"
    assert out["payments"][0]["bank_confirmed_at"]

    # Booking read: paid is derived, the old field cannot be written.
    got = (await client.get(f"/api/v1/bookings/{b['id']}", headers=headers)).json()
    assert got["amount_prepaid"] == "1000.00"
    r = await client.put(f"/api/v1/bookings/{b['id']}", headers=headers, json={"amount_prepaid": "5"})
    assert r.status_code == 422

    # Money on it: the booking is not deleted, the hand-made row is.
    assert (await client.delete(f"/api/v1/bookings/{b['id']}", headers=headers)).status_code == 409
    assert (await client.delete(f"/api/v1/rental-payments/{line['id']}", headers=headers)).status_code == 204
    assert (await client.get(url, headers=headers)).json()["payments"] == []


async def test_mail_payment_cannot_be_deleted_or_rewritten(client: AsyncClient, admin_user, tenants, db):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    nb, pid = _n(), _n(8)
    booking = await _booking(db, fern42.id, nb=nb)
    subject, html = _card(nb, pid)
    await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    r = await client.post("/api/v1/rental-payments/scan", headers=headers)
    assert r.status_code == 200, r.text
    [line] = (await client.get(f"/api/v1/bookings/{booking.id}/payments", headers=headers)).json()["payments"]
    assert not line["editable"]
    assert (await client.delete(f"/api/v1/rental-payments/{line['id']}", headers=headers)).status_code == 409
    r = await client.patch(f"/api/v1/rental-payments/{line['id']}", headers=headers, json={"amount": "1"})
    assert r.status_code == 409
    # A note and the fee are fine.
    r = await client.patch(f"/api/v1/rental-payments/{line['id']}", headers=headers,
                           json={"note": "Checked with the guest", "fee": "180.00"})
    assert r.status_code == 200, r.text


async def test_collection_and_invoice_are_validated(client: AsyncClient, admin_user, tenants, db):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _api_booking(client, headers, fern42.id)
    r = await client.put(f"/api/v1/bookings/{b['id']}", headers=headers, json={"collection": "cash"})
    assert r.status_code == 422
    foreign = Invoice(tenant_id=umber.id, invoice_number=f"INV_RF1_{_n()}", issue_date=date(2031, 1, 1),
                      due_date=date(2031, 1, 31), subtotal_amount=Decimal("1"), total_amount=Decimal("1"))
    db.add(foreign)
    await db.commit()
    r = await client.put(f"/api/v1/bookings/{b['id']}", headers=headers,
                         json={"collection": "own_invoice", "invoice_id": foreign.id})
    assert r.status_code == 422, "an invoice of the other company must not count for this stay"

    own = Invoice(tenant_id=fern42.id, invoice_number=f"INV_RF1_{_n()}", issue_date=date(2031, 1, 1),
                  due_date=date(2031, 1, 31), subtotal_amount=Decimal("4000"), total_amount=Decimal("4000"))
    db.add(own)
    await db.commit()
    r = await client.put(f"/api/v1/bookings/{b['id']}", headers=headers,
                         json={"collection": "own_invoice", "invoice_id": own.id})
    assert r.status_code == 200, r.text
    from app.models.payment import Payment
    db.add(Payment(tenant_id=fern42.id, invoice_id=own.id, amount=Decimal("4000"), paid_on=date(2031, 1, 5)))
    await db.commit()
    out = (await client.get(f"/api/v1/bookings/{b['id']}/payments", headers=headers)).json()
    assert (out["collection"], out["paid"], out["status_text"], out["invoice_number"]) == (
        "own_invoice", "4000.00", "Paid", own.invoice_number)


async def test_company_axis_on_every_route(client: AsyncClient, admin_user, tenants, db):
    """A Rentals user holding only Umber sees nothing of Fern42's money."""
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    umber_only = await create_user_with_modules(
        client, admin, umber.id, f"rf1.umber.{_n()}@example.com", {"rentals": "manage"},
        tenant_ids=[umber.id])
    nb = _n()
    booking = await _booking(db, fern42.id, nb=nb)
    r = await client.post(f"/api/v1/bookings/{booking.id}/payments", headers=admin, json={
        "source": "eft", "paid_on": "2031-10-01", "amount": "100.00"})
    pay_id = r.json()["payments"][0]["id"]
    review = await rp.add_review(db, tenant_id=fern42.id, dedupe_key=f"rf1-axis-{nb}", origin="sheet",
                                 kind="to_clarify", booking_id=booking.id, message="probe")
    await db.commit()

    assert (await client.get(f"/api/v1/bookings/{booking.id}/payments", headers=umber_only)).status_code == 404
    assert (await client.post(f"/api/v1/bookings/{booking.id}/payments", headers=umber_only, json={
        "source": "eft", "paid_on": "2031-10-01", "amount": "1"})).status_code == 404
    assert (await client.patch(f"/api/v1/rental-payments/{pay_id}", headers=umber_only,
                               json={"state": "bank_confirmed"})).status_code == 404
    assert (await client.delete(f"/api/v1/rental-payments/{pay_id}", headers=umber_only)).status_code == 404
    assert (await client.patch(f"/api/v1/rental-payments/review/{review.id}", headers=umber_only,
                               json={"action": "dismiss"})).status_code == 404
    listing = (await client.get("/api/v1/rental-payments/review", headers=umber_only)).json()
    assert review.id not in [i["id"] for i in listing["items"]]
    assert all(i["tenant_id"] == umber.id for i in listing["items"] + listing["unattached"] + listing["unreadable"])
    # And the admin still sees it.
    listing = (await client.get("/api/v1/rental-payments/review", headers=admin)).json()
    assert review.id in [i["id"] for i in listing["items"]]


async def test_viewer_cannot_write(client: AsyncClient, admin_user, tenants, db):
    _, fern42 = tenants
    admin = auth_headers(admin_user)
    viewer = await create_user_with_modules(
        client, admin, fern42.id, f"rf1.view.{_n()}@example.com", {"rentals": "view"})
    booking = await _booking(db, fern42.id, nb=_n())
    assert (await client.get(f"/api/v1/bookings/{booking.id}/payments", headers=viewer)).status_code == 200
    assert (await client.post(f"/api/v1/bookings/{booking.id}/payments", headers=viewer, json={
        "source": "eft", "paid_on": "2031-10-01", "amount": "1"})).status_code == 403


async def test_one_invoice_for_two_stays_is_shared(client: AsyncClient, admin_user, tenants, db):
    """One group in two units, one invoice: each stay takes its share of the
    invoice's payments, so neither reads as paid twice (or 'To clarify')."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    invoice = Invoice(tenant_id=fern42.id, invoice_number=f"INV_RF1_{_n()}", issue_date=date(2031, 1, 1),
                      due_date=date(2031, 1, 31), subtotal_amount=Decimal("4000"), total_amount=Decimal("4000"))
    db.add(invoice)
    await db.commit()
    a = await _api_booking(client, headers, fern42.id, value="2000.00")
    b = await _api_booking(client, headers, fern42.id, value="2000.00")
    for x in (a, b):
        r = await client.put(f"/api/v1/bookings/{x['id']}", headers=headers,
                             json={"collection": "own_invoice", "invoice_id": invoice.id})
        assert r.status_code == 200, r.text
    from app.models.payment import Payment
    db.add(Payment(tenant_id=fern42.id, invoice_id=invoice.id, amount=Decimal("3000"), paid_on=date(2031, 1, 5)))
    await db.commit()
    out = (await client.get(f"/api/v1/bookings/{a['id']}/payments", headers=headers)).json()
    assert (out["paid"], out["open"]) == ("1500.00", "500.00")
    db.add(Payment(tenant_id=fern42.id, invoice_id=invoice.id, amount=Decimal("1000"), paid_on=date(2031, 1, 6)))
    await db.commit()
    for x in (a, b):
        out = (await client.get(f"/api/v1/bookings/{x['id']}/payments", headers=headers)).json()
        assert (out["paid"], out["status_text"]) == ("2000.00", "Paid")


async def test_refunded_deposit_is_not_a_legacy_payment(db, tenants):
    """Found on the first production pass: a cancelled stay whose card deposit
    was reversed got the refund back as a 'legacy' row, because the
    conversion subtracted the reversal from the old value."""
    _, fern42 = tenants
    nb, pid, rid = _n(), _n(8), _n(8)
    booking = await _booking(db, fern42.id, nb=nb, value="9600.00", status="cancelled")
    booking.amount_prepaid = Decimal("4800.00")
    db.add(booking)
    await db.commit()
    for subject, html in (_card(nb, pid, "4800.00"), _reversal(nb, pid, rid, "4620.00")):
        await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    # The conversion alone, without the repair step that runs after it in a
    # pass (otherwise the repair would hide a conversion bug).
    for subject, html in (_card(nb, pid, "4800.00"), _reversal(nb, pid, rid, "4620.00")):
        mail = (await db.exec(select(Mail).where(Mail.subject == subject))).first()
        await rpm.read_mail(db, mail)
    await rp.convert_prepaid(db)
    await db.commit()
    assert [p.source for _, p in await _allocations(db, booking.id)] == ["paybridge_card", "refund"]


async def test_repair_removes_the_refund_counted_twice(db, tenants):
    """The rows the first version wrote on production go on the next pass;
    a legacy row that is not a refund stays."""
    _, fern42 = tenants
    nb, pid, rid = _n(), _n(8), _n(8)
    booking = await _booking(db, fern42.id, nb=nb, value="9600.00", status="cancelled")
    for subject, html in (_card(nb, pid, "4800.00"), _reversal(nb, pid, rid, "4620.00")):
        await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    await rpm.ingest_pending(db)
    # What the first version wrote:
    wrong = RentalPayment(tenant_id=fern42.id, source="legacy", external_id=f"legacy-booking-{booking.id}",
                          paid_on=date(2031, 1, 1), amount_gross=Decimal("4620.00"), origin="conversion")
    db.add(wrong)
    await db.flush()
    await rp.allocate(db, wrong, booking)
    await rp.add_review(db, tenant_id=fern42.id, dedupe_key=f"legacy-booking-{booking.id}", origin="conversion",
                        kind="legacy_amount", booking_id=booking.id, payment_id=wrong.id, message="probe")
    typed = await _booking(db, fern42.id, value="5000.00")
    keep = RentalPayment(tenant_id=fern42.id, source="legacy", external_id=f"legacy-booking-{typed.id}",
                         paid_on=date(2031, 1, 1), amount_gross=Decimal("2000.00"), origin="conversion")
    db.add(keep)
    await db.flush()
    await rp.allocate(db, keep, typed)
    await db.commit()

    report = await rpm.ingest_pending(db)
    assert report["repaired"] >= 1
    assert [p.source for _, p in await _allocations(db, booking.id)] == ["paybridge_card", "refund"]
    assert (await db.exec(select(RentalPaymentReview).where(
        RentalPaymentReview.booking_id == booking.id))).all() == []
    assert [p.source for _, p in await _allocations(db, typed.id)] == ["legacy"]
    # Twice is once.
    assert (await rpm.ingest_pending(db))["repaired"] == 0


# ── Walk-through 2026-12-02 ──────────────────────────────────────


async def test_cancelled_and_refunded_owes_nothing(db, tenants):
    """the operator: 'Open R 24'000.00' on a cancelled, refunded stay made no sense."""
    _, fern42 = tenants
    nb, pid, rid = _n(), _n(8), _n(8)
    booking = await _booking(db, fern42.id, nb=nb, value="9600.00", status="cancelled")
    for subject, html in (_card(nb, pid, "4800.00"), _reversal(nb, pid, rid, "4620.00")):
        await _mail(db, fern42.id, sender="paybridge@nightsbridge.co.za", subject=subject, html=html)
    await rpm.ingest_pending(db)
    money = await rp.money_for(db, booking, date(2031, 10, 1))
    assert (money.open, money.paid, money.status_text) == (
        Decimal("0.00"), Decimal("180.00"), "Cancelled, refunded")


async def test_a_transfer_settles_and_does_not_count(client: AsyncClient, admin_user, tenants):
    """The scope-sync rule: the card counts, the NightsBridge transfer only
    settles it (fee + net) and must not make the stay paid twice."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _api_booking(client, headers, fern42.id, value="4000.00", collection="we_collect")
    url = f"/api/v1/bookings/{b['id']}/payments"
    await client.post(url, headers=headers, json={"source": "paybridge_card", "paid_on": "2031-10-01",
                                                  "amount": "2000.00", "external_id": f"C{_n()}"})
    r = await client.post(url, headers=headers, json={"source": "nb_transfer", "paid_on": "2031-10-04",
                                                      "amount": "2000.00", "fee": "74.00",
                                                      "external_id": f"T{_n()}"})
    out = r.json()
    assert (out["paid"], out["open"], out["fees"]) == ("2000.00", "2000.00", "74.00")
    assert out["net_received"] == "1926.00"


async def test_todo_lists_what_to_chase_within_the_company(client: AsyncClient, admin_user, tenants, db):
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    today = date.today()
    late = await _booking(db, fern42.id, nb=_n(), value="6000.00", check_in=today + timedelta(days=20))
    soon = await _booking(db, fern42.id, nb=_n(), value="6000.00", check_in=today + timedelta(days=10))
    paid = await _booking(db, fern42.id, nb=_n(), value="6000.00", check_in=today + timedelta(days=12))
    db.add(RentalPaymentLink(tenant_id=fern42.id, link_code=f"lk{_n()}", booking_ref=late.platform_ref,
                             booking_id=late.id, amount=Decimal("6000.00"),
                             sent_at=datetime.utcnow() - timedelta(days=10)))
    await db.commit()
    r = await client.post(f"/api/v1/bookings/{paid.id}/payments", headers=admin, json={
        "source": "eft", "paid_on": today.isoformat(), "amount": "6000.00"})
    assert r.status_code == 201, r.text

    r = await client.get("/api/v1/rental-payments/todo", headers=admin)
    assert r.status_code == 200, r.text
    kinds = {i["booking_id"]: i["kind"] for i in r.json() if i["booking_id"]}
    assert kinds.get(late.id) == "overdue"
    assert kinds.get(soon.id) == "due_soon"
    assert paid.id not in kinds
    # Most urgent first.
    order = [i["kind"] for i in r.json()]
    assert order.index("overdue") < order.index("due_soon")

    umber_only = await create_user_with_modules(
        client, admin, umber.id, f"rf1.todo.{_n()}@example.com", {"rentals": "view"}, tenant_ids=[umber.id])
    theirs = (await client.get("/api/v1/rental-payments/todo", headers=umber_only)).json()
    assert all(i["tenant_id"] == umber.id for i in theirs)
    assert late.id not in {i["booking_id"] for i in theirs}


async def test_booking_list_carries_the_payment_status(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    b = await _api_booking(client, headers, fern42.id, value="4000.00", collection="we_collect")
    await client.post(f"/api/v1/bookings/{b['id']}/payments", headers=headers, json={
        "source": "eft", "paid_on": "2031-10-01", "amount": "4000.00"})
    rows = (await client.get(f"/api/v1/bookings?property_id={b['property_id']}", headers=headers)).json()
    assert [(r["payment_status"], r["payment_status_text"]) for r in rows] == [("paid", "Paid")]
