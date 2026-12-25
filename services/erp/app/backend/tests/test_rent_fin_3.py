"""
RENT-FIN-3 (2026-12-03): the payment reminder (prepared by the ERP, sent by a
person), the follow-up steps after it, and the automatic pre-arrival mail with
the bed question on units whose bed can be split.

Dates sit in 2036 so no other test's stays fall into a frozen "today" here,
and the follow-up tests use a company of their own. Delivery is monkeypatched
at `mail_smtp._deliver` like in the other guest-mail tests; nothing leaves the
suite (conftest `system_email_never_leaves_the_suite`).
"""

import itertools
import time
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.models.booking import Booking
from app.models.booking_payment import BookingPayLink
from app.models.guest_message import GuestMessageSend
from app.models.property import Property
from app.models.rental_followup import RentalFollowup
from app.models.rental_payment import SOURCE_EFT, RentalPayment, RentalPaymentLink
from app.models.task import Task
from app.models.tenant import Tenant
from app.services import guest_automation, rental_documents, rental_followups as rf
from app.services import rental_payments as rp
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_guest_automation import FARM_ACCOUNT, _now, seed_global_templates

_seq = itertools.count()


def _n() -> str:
    return f"{int(time.time() * 1000) % 10**6:06d}{next(_seq) % 1000:03d}"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture
def smtp_capture(monkeypatch):
    from app.services import mail_smtp

    sent: list = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: sent.append(msg))
    return sent


@pytest.fixture
def farm_account(monkeypatch):
    async def _company_account(session, tenant_id):  # noqa: ARG001
        return FARM_ACCOUNT

    monkeypatch.setattr(guest_automation, "get_company_account_for_tenant", _company_account)
    return FARM_ACCOUNT


async def _company(db, admin_user, start: str = "2036-01-01") -> Tenant:
    t = Tenant(name=f"rf3_{_n()}", display_name="RF3 Test Co", settings={
        rental_documents.OWNER_KEY: admin_user.id, rf.FROM_KEY: start,
    })
    db.add(t)
    await db.commit()
    await db.refresh(t)
    return t


async def _property(db, tenant_id: int, *, split: bool = False) -> Property:
    p = Property(tenant_id=tenant_id, name=f"RF3 Unit {_n()}", type="studio", bed_can_be_split=split)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return p


async def _booking(db, prop: Property, check_in: date, *, nights: int = 3,
                   collection: str = "we_collect", value: str = "3000.00",
                   email: str | None = None, made: datetime | None = None,
                   status: str = "confirmed", off: bool = False) -> Booking:
    b = Booking(property_id=prop.id, check_in=check_in, check_out=check_in + timedelta(days=nights),
                guest_name="Erin Example", guest_email=email, channel="direct",
                platform_ref=f"NB-{_n()}", collection=collection, status=status,
                booking_value=Decimal(value), auto_followups_off=off,
                created_at=made or datetime(2036, 1, 2, 8, 0))
    db.add(b)
    await db.commit()
    await db.refresh(b)
    return b


async def _link(db, tenant_id: int, booking: Booking, sent_at: datetime) -> None:
    db.add(RentalPaymentLink(tenant_id=tenant_id, link_code=f"lk{_n()}", booking_ref=booking.platform_ref,
                             booking_id=booking.id, amount=booking.booking_value, sent_at=sent_at))
    await db.commit()


async def _pay(db, tenant_id: int, booking: Booking, amount: str) -> None:
    pay = RentalPayment(tenant_id=tenant_id, source=SOURCE_EFT, external_id=f"rf3-{_n()}",
                        paid_on=date(2036, 3, 1), amount_gross=Decimal(amount), origin="manual")
    db.add(pay)
    await db.flush()
    await rp.allocate(db, pay, booking)
    await db.commit()


async def _sync(db, tenant: Tenant, booking: Booking, today: date) -> int:
    tenant = await db.get(Tenant, tenant.id, populate_existing=True)
    booking = await db.get(Booking, booking.id, populate_existing=True)
    made = await rf.sync_booking(db, tenant, booking, today, rf.followups_from(tenant))
    await db.commit()
    return made


async def _rows(db, booking_id: int) -> dict[str, RentalFollowup]:
    return {r.kind: r for r in (await db.exec(
        select(RentalFollowup).where(RentalFollowup.booking_id == booking_id)
        .execution_options(populate_existing=True)
    )).all()}


async def _mark_reminder_sent(db, booking: Booking, sent_at: datetime) -> None:
    db.add(GuestMessageSend(booking_id=booking.id, touchpoint="balance_reminder", status="sent",
                            due_date=sent_at.date(), sent_at=sent_at, channel="manual"))
    await db.commit()


# ── When ─────────────────────────────────────────────────────────


def test_reminder_day_is_link_plus_four_else_26_before_arrival_but_not_before_booking_plus_four():
    b = Booking(property_id=1, check_in=date(2036, 5, 1), check_out=date(2036, 5, 4),
                created_at=datetime(2036, 1, 2, 8, 0))
    assert rf.reminder_day(b, datetime(2036, 3, 1, 9, 0)) == date(2036, 3, 5)
    assert rf.reminder_day(b, None) == date(2036, 4, 5)
    b.created_at = datetime(2036, 4, 20, 8, 0)  # booked 11 days before arrival
    assert rf.reminder_day(b, None) == date(2036, 4, 24)
    assert rf.release_day(b) == date(2036, 4, 24)


def test_first_pass_sets_the_start_and_keeps_it():
    t = Tenant(name="x", settings={})
    assert rf.ensure_from(t, date(2036, 2, 3)) == date(2036, 2, 3)
    assert rf.ensure_from(t, date(2036, 9, 9)) == date(2036, 2, 3)
    assert t.settings[rf.FROM_KEY] == "2036-02-03"


# ── The steps ────────────────────────────────────────────────────


async def test_reminder_then_contact_then_release(db, admin_user):
    t = await _company(db, admin_user)
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 4, 20))
    await _link(db, t.id, b, datetime(2036, 3, 1, 9, 0))

    assert await _sync(db, t, b, date(2036, 3, 4)) == 0
    assert await _rows(db, b.id) == {}

    assert await _sync(db, t, b, date(2036, 3, 5)) == 1
    rows = await _rows(db, b.id)
    assert set(rows) == {"reminder"} and rows["reminder"].due_on == date(2036, 3, 5)
    task = await db.get(Task, rows["reminder"].task_id)
    assert task.owner_user_id == admin_user.id and task.tenant_id == t.id
    assert task.links == [f"/rentals/bookings/{b.id}"]
    assert "fresh card link" in task.title and b.platform_ref in task.description

    # Sent on the 6th: the reminder closes with its task, contact is 4 days on.
    await _mark_reminder_sent(db, b, datetime(2036, 3, 6, 8, 0))
    await _sync(db, t, b, date(2036, 3, 9))
    rows = await _rows(db, b.id)
    assert rows["reminder"].closed_at is not None and rows["reminder"].note == "Reminder sent"
    assert (await db.get(Task, rows["reminder"].task_id, populate_existing=True)).completed_at is not None
    assert "contact" not in rows

    await _sync(db, t, b, date(2036, 3, 10))
    rows = await _rows(db, b.id)
    assert rows["contact"].due_on == date(2036, 3, 10) and rows["contact"].task_made
    assert "release" not in rows

    await _sync(db, t, b, date(2036, 4, 13))
    rows = await _rows(db, b.id)
    assert rows["release"].due_on == date(2036, 4, 13) and rows["release"].closed_at is None


async def test_without_a_link_the_reminder_comes_26_days_before_arrival(db, admin_user):
    t = await _company(db, admin_user)
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 5, 1))
    await _sync(db, t, b, date(2036, 4, 4))
    assert await _rows(db, b.id) == {}
    await _sync(db, t, b, date(2036, 4, 5))
    assert (await _rows(db, b.id))["reminder"].due_on == date(2036, 4, 5)


async def test_a_deploy_invents_nothing_before_the_start(db, admin_user):
    t = await _company(db, admin_user, start="2036-03-20")
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 4, 20))
    await _link(db, t.id, b, datetime(2036, 3, 1, 9, 0))  # reminder day 5 Mar < start
    await _sync(db, t, b, date(2036, 3, 25))
    assert await _rows(db, b.id) == {}
    await _sync(db, t, b, date(2036, 4, 13))  # release day lies after the start
    assert set(await _rows(db, b.id)) == {"release"}


async def test_payment_closes_the_open_steps_and_their_tasks(db, admin_user):
    t = await _company(db, admin_user)
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 4, 20))
    await _link(db, t.id, b, datetime(2036, 3, 1, 9, 0))
    await _sync(db, t, b, date(2036, 3, 5))
    await _pay(db, t.id, b, "3000.00")
    await _sync(db, t, b, date(2036, 3, 6))
    row = (await _rows(db, b.id))["reminder"]
    assert row.closed_at is not None and row.note == "Paid"
    assert (await db.get(Task, row.task_id, populate_existing=True)).completed_at is not None


async def test_cancelled_stay_closes_its_steps(db, admin_user):
    t = await _company(db, admin_user)
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 4, 20))
    await _sync(db, t, b, date(2036, 4, 13))
    b = await db.get(Booking, b.id)
    b.status = "cancelled"
    db.add(b)
    await db.commit()
    await _sync(db, t, b, date(2036, 4, 14))
    rows = await _rows(db, b.id)
    assert all(r.closed_at is not None and r.note == "Cancelled" for r in rows.values())


async def test_a_deleted_task_is_not_made_again(db, admin_user):
    t = await _company(db, admin_user)
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 4, 20))
    await _link(db, t.id, b, datetime(2036, 3, 1, 9, 0))
    await _sync(db, t, b, date(2036, 3, 5))
    task = await db.get(Task, (await _rows(db, b.id))["reminder"].task_id)
    await db.delete(task)
    await db.commit()
    assert await _sync(db, t, b, date(2036, 3, 6)) == 0
    row = (await _rows(db, b.id))["reminder"]
    assert row.closed_at is not None and row.note == "Task deleted"
    assert await _sync(db, t, b, date(2036, 3, 7)) == 0


@pytest.mark.parametrize("kwargs", [
    {"collection": "platform_collects"},
    {"off": True},
    {"value": "0.50"},  # inside the rounding slack
])
async def test_no_steps_for_stays_we_do_not_chase(db, admin_user, kwargs):
    t = await _company(db, admin_user)
    p = await _property(db, t.id)
    b = await _booking(db, p, date(2036, 4, 20), **kwargs)
    await _link(db, t.id, b, datetime(2036, 3, 1, 9, 0))
    await _sync(db, t, b, date(2036, 4, 15))
    assert await _rows(db, b.id) == {}


async def test_reconcile_covers_only_the_named_company_and_commits(db, admin_user):
    t = await _company(db, admin_user)
    other = await _company(db, admin_user)
    b = await _booking(db, await _property(db, t.id), date(2036, 4, 20))
    o = await _booking(db, await _property(db, other.id), date(2036, 4, 20))
    report = await rf.reconcile(db, date(2036, 4, 13), only=[t.id])
    assert report["tasks"] >= 1
    assert set(await _rows(db, b.id)) == {"reminder", "release"}
    assert await _rows(db, o.id) == {}


# ── The panel, preview and send ──────────────────────────────────


@pytest.fixture
async def fern42_bank(session_factory, tenants):
    """The shared company gets an account for one test, and loses it again."""
    _, fern42 = tenants
    async with session_factory() as s:
        t = await s.get(Tenant, fern42.id)
        before = (t.bank_name, t.bank_account_number)
        t.bank_name, t.bank_account_number = "Test Bank", "123456789"
        s.add(t)
        await s.commit()
        yield t
        t = await s.get(Tenant, fern42.id, populate_existing=True)
        t.bank_name, t.bank_account_number = before
        s.add(t)
        await s.commit()


async def test_status_says_why_a_reminder_is_not_needed(client: AsyncClient, db, admin_user, tenants):
    _, fern42 = tenants
    p = await _property(db, fern42.id)
    b = await _booking(db, p, date(2036, 6, 1), collection="platform_collects")
    r = await client.get(f"/api/v1/bookings/{b.id}/balance-reminder", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["applies"] is False and body["reason"] == "Not collected by us"


async def test_send_needs_an_https_card_link(client: AsyncClient, db, admin_user, tenants, smtp_capture):
    _, fern42 = tenants
    p = await _property(db, fern42.id)
    b = await _booking(db, p, date(2036, 6, 1), email="erin@example.com")
    headers = auth_headers(admin_user)
    for link in ("", "http://pay.example.com/x", "not a link", "https://"):
        r = await client.post(f"/api/v1/bookings/{b.id}/balance-reminder/send", headers=headers,
                              json={"card_link": link})
        assert r.status_code == 422, (link, r.text)
    assert smtp_capture == []


async def test_preview_writes_nothing_and_warns(client: AsyncClient, db, admin_user, tenants):
    _, fern42 = tenants
    p = await _property(db, fern42.id)
    b = await _booking(db, p, date(2036, 6, 1), email="erin@example.com")
    r = await client.post(f"/api/v1/bookings/{b.id}/balance-reminder/preview",
                          headers=auth_headers(admin_user), json={"card_link": "", "include_bitcoin": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert any("Paste the fresh card payment link" in w for w in body["warnings"])
    assert any("No NightsBridge card link" in w for w in body["warnings"])
    assert (await db.exec(select(BookingPayLink).where(BookingPayLink.booking_id == b.id))).first() is None
    assert (await db.exec(select(GuestMessageSend).where(GuestMessageSend.booking_id == b.id))).first() is None


@pytest.fixture
def bitcoin_offered(monkeypatch):
    """Bitcoin as if it were set up: an offer in the values, and a record of
    every link made. In the suite nothing is configured, so the offer is empty
    anyway and "no Bitcoin in the mail" would hold for the wrong reason (the
    mutation probe of 2026-12-03 stayed green exactly that way)."""
    from app.services import booking_bitcoin

    made: list[int] = []

    async def values(session, booking, prop, language):  # noqa: ARG001
        return {"bitcoin_pay_url": "https://btc.example/pay", "bitcoin_amount": "0.001 BTC",
                "bitcoin_offer": '<p>Prefer Bitcoin? <a href="https://btc.example/pay">Pay</a></p>',
                "bitcoin_valid_until": "1 Jun 2036"}

    async def prepare(session, booking, tenant_id):  # noqa: ARG001
        made.append(booking.id)
        return None

    monkeypatch.setattr(booking_bitcoin, "placeholder_values", values)
    monkeypatch.setattr(booking_bitcoin, "prepare_link", prepare)
    return made


async def test_send_with_bitcoin_off_makes_no_link_and_closes_the_reminder(
    client: AsyncClient, db, admin_user, tenants, smtp_capture, farm_account, fern42_bank,
    bitcoin_offered,
):
    _, fern42 = tenants
    p = await _property(db, fern42.id)
    b = await _booking(db, p, date(2036, 6, 1), email="erin@example.com")
    await _link(db, fern42.id, b, datetime(2036, 3, 1, 9, 0))
    db.add(RentalFollowup(tenant_id=fern42.id, booking_id=b.id, kind="reminder", due_on=date(2036, 3, 5)))
    await db.commit()
    headers = auth_headers(admin_user)
    link = "https://pay.example.com/card/abc123"

    r = await client.post(f"/api/v1/bookings/{b.id}/balance-reminder/send", headers=headers,
                          json={"card_link": link, "include_bitcoin": False})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sent_at"] is not None and body["sent_channel"] == "email"
    assert len(smtp_capture) == 1
    html = smtp_capture[0].get_body(("html",)).get_content()
    assert link in html and "123456789" in html and b.platform_ref in html
    assert "Bitcoin" not in html and "btc.example" not in html
    assert bitcoin_offered == []  # no link made
    assert (await db.exec(select(BookingPayLink).where(BookingPayLink.booking_id == b.id))).first() is None
    reminder = next(f for f in body["followups"] if f["kind"] == "reminder")
    assert reminder["closed_at"] is not None and reminder["note"] == "Reminder sent"

    again = await client.post(f"/api/v1/bookings/{b.id}/balance-reminder/send", headers=headers,
                              json={"card_link": link})
    assert again.status_code == 409
    assert len(smtp_capture) == 1


async def test_send_refuses_without_a_guest_address(client: AsyncClient, db, admin_user, tenants, smtp_capture):
    _, fern42 = tenants
    b = await _booking(db, await _property(db, fern42.id), date(2036, 6, 1))
    r = await client.post(f"/api/v1/bookings/{b.id}/balance-reminder/send", headers=auth_headers(admin_user),
                          json={"card_link": "https://pay.example.com/x"})
    assert r.status_code == 422 and "no guest email" in r.json()["detail"]
    assert smtp_capture == []


async def test_reminder_endpoints_stay_inside_the_companies_a_user_holds(
    client: AsyncClient, db, admin_user, tenants, smtp_capture,
):
    umber, fern42 = tenants
    theirs = await _booking(db, await _property(db, umber.id), date(2036, 6, 1), email="erin@example.com")
    mine = await _booking(db, await _property(db, fern42.id), date(2036, 6, 1), email="erin@example.com")
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id, f"rf3.fern42.{_n()}@example.com",
        {"rentals": "manage"}, tenant_ids=[fern42.id])
    assert (await client.get(f"/api/v1/bookings/{mine.id}/balance-reminder", headers=headers)).status_code == 200
    body = {"card_link": "https://pay.example.com/x"}
    for call in (
        client.get(f"/api/v1/bookings/{theirs.id}/balance-reminder", headers=headers),
        client.post(f"/api/v1/bookings/{theirs.id}/balance-reminder/preview", headers=headers, json=body),
        client.post(f"/api/v1/bookings/{theirs.id}/balance-reminder/send", headers=headers, json=body),
    ):
        assert (await call).status_code in (403, 404)
    assert smtp_capture == []


async def test_bell_shows_the_reminder_case_only_to_its_company(
    client: AsyncClient, db, admin_user, tenants,
):
    umber, fern42 = tenants
    theirs = await _booking(db, await _property(db, umber.id), date(2036, 6, 1))
    mine = await _booking(db, await _property(db, fern42.id), date(2036, 6, 1))
    for tid, b in ((umber.id, theirs), (fern42.id, mine)):
        task = Task(tenant_id=tid, owner_user_id=admin_user.id, title="x", module="rentals")
        db.add(task)
        await db.flush()
        db.add(RentalFollowup(tenant_id=tid, booking_id=b.id, kind="reminder", due_on=date(2036, 3, 5),
                              task_id=task.id, task_made=True))
    await db.commit()
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id, f"rf3.bell.{_n()}@example.com",
        {"rentals": "manage"}, tenant_ids=[fern42.id])
    r = await client.get("/api/v1/notifications", headers=headers)
    assert r.status_code == 200, r.text
    urls = [i["url"] for s in r.json()["sources"] for i in s["items"]]
    assert f"/rentals/bookings/{mine.id}" in urls
    assert f"/rentals/bookings/{theirs.id}" not in urls


# ── The bed question ─────────────────────────────────────────────


async def _sends(db, booking_id: int) -> dict[str, GuestMessageSend]:
    return {r.touchpoint: r for r in (await db.exec(
        select(GuestMessageSend).where(GuestMessageSend.booking_id == booking_id)
        .execution_options(populate_existing=True)
    )).all()}


async def _run(session_factory, now: datetime) -> dict:
    """The runner in a session of its own, as the scheduler runs it. The test
    session still holds the bookings as `_booking` made them; the runner would
    read a series switched on over the API as still off (identity map), and
    the one-pre-arrival-mail test would pass without a series at all."""
    async with session_factory() as s:
        return await guest_automation.process_with_session(s, now)


async def test_split_unit_gets_the_bed_mail_by_itself_and_never_before_7d(
    client: AsyncClient, db, session_factory, admin_user, tenants, smtp_capture, farm_account,
):
    _, fern42 = tenants
    split = await _property(db, fern42.id, split=True)
    plain = await _property(db, fern42.id)
    beds = await _booking(db, split, date(2036, 7, 10), nights=5, email="beds@example.com")
    other = await _booking(db, plain, date(2036, 7, 10), nights=5, email="plain@example.com")
    # A series switched on as well, WITH a before_7d template to send: the
    # guest still gets ONE pre-arrival mail. (Without the template the series
    # could not send before_7d anyway, and the test would prove nothing; the
    # mutation probe of 2026-12-03 stayed green exactly that way.)
    await seed_global_templates(client, auth_headers(admin_user))
    r = await client.patch(f"/api/v1/bookings/{beds.id}/automation", headers=auth_headers(admin_user),
                           json={"mode": "full_series"})
    assert r.status_code == 200, r.text
    by_tp = {t["touchpoint"]: t for t in r.json()["touchpoints"]}
    assert "before_7d" not in by_tp and by_tp["before_7d_beds"]["automatic"] is True
    assert "balance_reminder" not in by_tp
    # Listed in the place of the mail it replaces, not after the review request.
    order = list(by_tp)
    assert order.index("before_7d_beds") < order.index("before_1d")

    await _run(session_factory, _now(date(2036, 7, 2)))
    assert await _sends(db, beds.id) == {}

    report = await _run(session_factory, _now(date(2036, 7, 3)))
    assert not [d for d in report["details"] if d["booking_id"] == beds.id and d["touchpoint"] == "before_7d"]
    sends = await _sends(db, beds.id)
    assert set(sends) == {"before_7d_beds"} and sends["before_7d_beds"].status == "sent"
    assert await _sends(db, other.id) == {}  # no series, no tick: nothing
    to = [m["To"] for m in smtp_capture]
    assert to == ["beds@example.com"]
    assert "two single beds" in smtp_capture[0].get_body(("html",)).get_content()

    await _run(session_factory, _now(date(2036, 7, 4)))
    assert len(smtp_capture) == 1


async def test_bed_mail_respects_the_off_switch_and_a_late_booking_gets_it_at_once(
    db, session_factory, admin_user, tenants, smtp_capture, farm_account,
):
    _, fern42 = tenants
    split = await _property(db, fern42.id, split=True)
    off = await _booking(db, split, date(2036, 8, 10), email="off@example.com", off=True)
    late = await _booking(db, split, date(2036, 8, 10), email="late@example.com",
                          made=datetime(2036, 8, 6, 6, 0))
    await _run(session_factory, _now(date(2036, 8, 6)))
    assert await _sends(db, off.id) == {}
    assert (await _sends(db, late.id))["before_7d_beds"].due_date == date(2036, 8, 6)
    assert [m["To"] for m in smtp_capture] == ["late@example.com"]


async def test_bed_mail_is_skipped_when_before_7d_already_went_out(
    db, session_factory, admin_user, tenants, smtp_capture, farm_account,
):
    _, fern42 = tenants
    split = await _property(db, fern42.id, split=True)
    b = await _booking(db, split, date(2036, 9, 10), email="early@example.com")
    db.add(GuestMessageSend(booking_id=b.id, touchpoint="before_7d", status="sent",
                            due_date=date(2036, 9, 3), sent_at=datetime(2036, 9, 3, 7, 0)))
    await db.commit()
    await _run(session_factory, _now(date(2036, 9, 3)))
    row = (await _sends(db, b.id))["before_7d_beds"]
    assert row.status == "skipped" and "ask about the beds personally" in row.error
    assert smtp_capture == []


# ── Bookings, units, week sheet ──────────────────────────────────


async def test_bed_setup_and_switch_on_booking_and_week_sheet(client: AsyncClient, db, admin_user, tenants):
    _, fern42 = tenants
    split = await _property(db, fern42.id, split=True)
    b = await _booking(db, split, date(2036, 10, 6))
    headers = auth_headers(admin_user)
    bad = await client.put(f"/api/v1/bookings/{b.id}", headers=headers, json={"bed_setup": "queen"})
    assert bad.status_code == 422
    nul = await client.put(f"/api/v1/bookings/{b.id}", headers=headers, json={"auto_followups_off": None})
    assert nul.status_code == 422
    r = await client.put(f"/api/v1/bookings/{b.id}", headers=headers,
                         json={"bed_setup": "two_singles", "auto_followups_off": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["bed_setup"] == "two_singles" and body["auto_followups_off"] is True
    assert body["bed_can_be_split"] is True

    week = await client.get("/api/v1/bookings/week", headers=headers, params={"start": "2036-10-06"})
    assert week.status_code == 200, week.text
    stay = next(s for s in week.json()["stays"] if s["booking_id"] == b.id)
    assert stay["bed_can_be_split"] is True and stay["bed_setup"] == "two_singles"

    cleared = await client.put(f"/api/v1/bookings/{b.id}", headers=headers, json={"bed_setup": ""})
    assert cleared.json()["bed_setup"] is None


async def test_noting_the_beds_does_not_take_an_imported_stay_over(
    client: AsyncClient, db, admin_user, tenants,
):
    """Found in the browser check: the bed answer is not a human taking the
    stay over from the feed (`user_modified`), any other edit still is."""
    _, fern42 = tenants
    b = await _booking(db, await _property(db, fern42.id, split=True), date(2036, 10, 20))
    b.source = "nightsbridge_mail"
    db.add(b)
    await db.commit()
    headers = auth_headers(admin_user)
    r = await client.put(f"/api/v1/bookings/{b.id}", headers=headers,
                         json={"bed_setup": "double", "auto_followups_off": True})
    assert r.status_code == 200 and r.json()["user_modified"] is False
    r = await client.put(f"/api/v1/bookings/{b.id}", headers=headers, json={"guest_phone": "+1 555 0100"})
    assert r.json()["user_modified"] is True


async def test_unit_tick_reads_and_writes(client: AsyncClient, db, admin_user, tenants):
    _, fern42 = tenants
    p = await _property(db, fern42.id)
    headers = auth_headers(admin_user)
    r = await client.put(f"/api/v1/properties/{p.id}", headers=headers, json={"bed_can_be_split": True})
    assert r.status_code == 200, r.text
    assert r.json()["bed_can_be_split"] is True
    r = await client.put(f"/api/v1/properties/{p.id}", headers=headers, json={"name": "Renamed"})
    assert r.json()["bed_can_be_split"] is True  # not sent = unchanged
