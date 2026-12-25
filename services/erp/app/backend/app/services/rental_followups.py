"""Chasing an open balance: one reminder from us, then personal (RENT-FIN-3).

The steps and why are in models/rental_followup.py. Here is when each one is
due, the tasks that carry them, and the reminder mail itself.

WHEN (scope sync 2026-12-02 E1/E2/E4, revised 2026-12-03)

    reminder  the newest NightsBridge card link + 4 days (it lives 3);
              without a link 26 days before arrival, but never sooner than
              4 days after the booking was made (NightsBridge sends its link
              with the booking when the stay is that close)
    contact   our reminder + 4 days (the operator: "am dritten Tag ist der Link noch
              aktiv")
    release   7 days before arrival

Only for stays WE collect (`we_collect`), confirmed, not yet arrived, with more
open than the rounding slack, and not switched off on the booking
(`auto_followups_off`). A stay that gets paid or cancelled closes its open
steps and their tasks by itself.

NOTHING IS SENT FROM HERE. The ERP cannot make a NightsBridge card link, so
the reminder is a task (and a needs-you mail, `attention`), and the person
sends the prepared mail from the booking with the link pasted in. That send
goes through `guest_automation._send_touchpoint` → `send_mail`, the one send
path with the central guard (mail-safety A1/R6).

THE PAST IS NOT INVENTED. On its first pass per company the date is stored
(`tenants.settings["rental_followups_from"]`); a step whose day lies before it
is not made, so a deploy does not raise a task for every stay that was already
overdue. Those are on "What to chase" (Rentals → Payments) as before.
"""
from __future__ import annotations

import html as html_lib
import logging
from datetime import date, datetime, time, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.booking import Booking
from app.models.guest_message import GuestMessageSend
from app.models.property import Property
from app.models.rental_document import OWNER_DEFAULT
from app.models.rental_followup import (
    KIND_CONTACT,
    KIND_RELEASE,
    KIND_REMINDER,
    KINDS,
    RentalFollowup,
)
from app.models.rental_payment import COLLECTION_WE
from app.models.task import Task
from app.models.tenant import Tenant
from app.core import regional
from app.services import rental_payments

logger = logging.getLogger(__name__)

REMINDER_TOUCHPOINT = "balance_reminder"
REMINDER_AFTER_LINK_DAYS = 4
REMINDER_DAYS_BEFORE_ARRIVAL = 26
CONTACT_AFTER_REMINDER_DAYS = 4
RELEASE_DAYS_BEFORE_ARRIVAL = 7
FROM_KEY = "rental_followups_from"


def booking_path(booking_id: int) -> str:
    return f"/rentals/bookings/{booking_id}"


# ── When ──────────────────────────────────────────────────────────────────

def reminder_day(booking: Booking, link_sent_at: Optional[datetime]) -> date:
    if link_sent_at is not None:
        return link_sent_at.date() + timedelta(days=REMINDER_AFTER_LINK_DAYS)
    made = (booking.created_at or datetime.utcnow()).date()
    return max(
        booking.check_in - timedelta(days=REMINDER_DAYS_BEFORE_ARRIVAL),
        made + timedelta(days=REMINDER_AFTER_LINK_DAYS),
    )


def release_day(booking: Booking) -> date:
    return booking.check_in - timedelta(days=RELEASE_DAYS_BEFORE_ARRIVAL)


def _local_day(moment: datetime) -> date:
    """A stored naive-UTC timestamp as the installation's calendar day."""
    return moment.replace(tzinfo=ZoneInfo("UTC")).astimezone(regional.current().tz).date()


async def reminder_sent_on(session: AsyncSession, booking_id: int) -> Optional[date]:
    row = (await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking_id,
            GuestMessageSend.touchpoint == REMINDER_TOUCHPOINT,
            GuestMessageSend.status == "sent",
        )
    )).first()
    if row is None:
        return None
    return _local_day(row.sent_at) if row.sent_at else row.due_date


def followups_from(tenant: Tenant) -> Optional[date]:
    raw = (tenant.settings or {}).get(FROM_KEY)
    try:
        return date.fromisoformat(raw) if raw else None
    except (TypeError, ValueError):
        return None


def ensure_from(tenant: Tenant, today: date) -> date:
    """Today on the first pass; kept from then on. Does not commit."""
    current = followups_from(tenant)
    if current is not None:
        return current
    tenant.settings = {**(tenant.settings or {}), FROM_KEY: today.isoformat()}
    return today


# ── What is due for one stay ──────────────────────────────────────────────

async def due_steps(
    session: AsyncSession, booking: Booking, today: date, start: date,
) -> tuple[dict[str, date], str, Optional[rental_payments.BookingMoney]]:
    """({kind: due day} wanted now, why the rest are not, the money)."""
    if booking.status != "confirmed":
        return {}, "Cancelled" if booking.status == "cancelled" else "Not a confirmed stay", None
    if booking.auto_followups_off:
        return {}, "Follow-ups switched off on the booking", None
    if booking.check_in <= today:
        return {}, "Arrived", None
    money = await rental_payments.money_for(session, booking, today)
    if money.collection != COLLECTION_WE:
        return {}, "Not collected by us", money
    if money.open is None or money.open <= rental_payments.TOLERANCE:
        return {}, "Paid", money

    wanted: dict[str, date] = {}
    sent = await reminder_sent_on(session, booking.id)
    if sent is None:
        day = reminder_day(booking, money.link_sent_at)
        if day <= today and day >= start:
            wanted[KIND_REMINDER] = day
    else:
        day = sent + timedelta(days=CONTACT_AFTER_REMINDER_DAYS)
        if day <= today:
            wanted[KIND_CONTACT] = day
    day = release_day(booking)
    if day <= today and day >= start:
        wanted[KIND_RELEASE] = day
    return wanted, "Reminder sent" if sent else "", money


# ── Tasks ─────────────────────────────────────────────────────────────────

def _ddmm(day: date) -> str:
    return f"{day.day} {day.strftime('%b %Y')}"


async def _amount(session: AsyncSession, booking: Booking, money) -> str:
    from app.services import booking_bitcoin

    currency, _t, _p = await booking_bitcoin.currency_of(session, booking)
    return booking_bitcoin.format_money(currency, money.open) if money and money.open is not None else "?"


async def task_texts(
    session: AsyncSession, booking: Booking, prop: Property, kind: str, money,
) -> tuple[str, str]:
    guest = (booking.guest_name or "").strip() or "the guest"
    amount = await _amount(session, booking, money)
    ref = booking.platform_ref or f"booking #{booking.id}"
    stay = f"{prop.name}, arrives {_ddmm(booking.check_in)}"
    if kind == KIND_REMINDER:
        link = (
            f"The NightsBridge card link from {_ddmm(_local_day(money.link_sent_at))} ran out"
            if money and money.link_sent_at else "No NightsBridge card link has come in"
        )
        return (
            f"Payment reminder: fresh card link for {guest}",
            f"{link} and {amount} is still open ({stay}).\n\n"
            f"1. Create a fresh card payment link for {ref} in NightsBridge.\n"
            "2. Open the booking, paste the link under Payment reminder and send the "
            "prepared mail.\n\n"
            "This task closes itself when the reminder is sent or the balance is paid.",
        )
    if kind == KIND_CONTACT:
        return (
            f"Contact {guest} personally: balance still open",
            f"Our reminder went out and {amount} is still open ({stay}). Call or "
            "WhatsApp the guest. This task closes itself when the balance is paid.",
        )
    return (
        f"Release the unit? {guest} has not paid",
        f"{amount} is still open ({stay}). Decide whether to cancel the booking and "
        "release the unit (100 % cancellation fee from 30 days before arrival). "
        "This task closes itself when the balance is paid or the booking is cancelled.",
    )


async def _close(session: AsyncSession, row: RentalFollowup, note: str, now: datetime) -> None:
    row.closed_at, row.note, row.updated_at = now, note or "Settled", now
    session.add(row)
    if row.task_id:
        task = await session.get(Task, row.task_id)
        if task is not None and task.completed_at is None:
            task.completed_at = now
            session.add(task)


async def _sync_open_row(
    session: AsyncSession, tenant: Tenant, booking: Booking, prop: Property,
    row: RentalFollowup, money, now: datetime,
) -> None:
    from app.services import rental_documents

    task = await session.get(Task, row.task_id) if row.task_id else None
    if task is not None and task.completed_at is not None:
        row.closed_at, row.note = now, "Task completed"
    elif task is None and row.task_made:
        # Deleted by a person: that is a decision, not a gap to refill.
        row.closed_at, row.note = now, "Task deleted"
    elif task is None:
        owner = await rental_documents.owner_for(session, tenant, OWNER_DEFAULT)
        if owner is None:
            return
        title, text = await task_texts(session, booking, prop, row.kind, money)
        task = Task(
            tenant_id=tenant.id, owner_user_id=owner, title=title, description=text,
            due_date=datetime.combine(row.due_on, time(9, 0)),
            module="rentals", links=[booking_path(booking.id)], visibility="company",
            contact_id=booking.crm_person_id,
            contact_type="person" if booking.crm_person_id else None,
        )
        session.add(task)
        await session.flush()
        row.task_id, row.task_made = task.id, True
    row.updated_at = now
    session.add(row)


async def sync_booking(
    session: AsyncSession, tenant: Tenant, booking: Booking, today: date, start: date,
) -> int:
    """Make, keep and close the steps of one stay. Returns the tasks made.
    Does not commit."""
    now = datetime.utcnow()
    prop = await session.get(Property, booking.property_id)
    if prop is None or prop.tenant_id != tenant.id:
        return 0
    wanted, reason, money = await due_steps(session, booking, today, start)
    rows = {
        r.kind: r for r in (await session.exec(
            select(RentalFollowup).where(RentalFollowup.booking_id == booking.id)
        )).all()
    }
    made = 0
    for kind in KINDS:
        row = rows.get(kind)
        if kind in wanted:
            if row is None:
                row = RentalFollowup(
                    tenant_id=tenant.id, booking_id=booking.id, kind=kind, due_on=wanted[kind],
                )
                session.add(row)
                await session.flush()
            if row.closed_at is None:
                before = row.task_made
                await _sync_open_row(session, tenant, booking, prop, row, money, now)
                made += int(row.task_made and not before)
        elif row is not None and row.closed_at is None:
            await _close(session, row, reason, now)
    return made


async def sync_one(session: AsyncSession, booking: Booking, today: Optional[date] = None) -> int:
    """Bring ONE stay's steps in line right away: after the reminder went out
    or was marked as sent, after the off switch or the status changed. The
    10-minute pass would get there too; the person who clicked should not
    wait for it. Does not commit."""
    from app.services import booking_bitcoin

    today = today or booking_bitcoin.local_today()
    prop = await session.get(Property, booking.property_id)
    tenant = await session.get(Tenant, prop.tenant_id) if prop else None
    if tenant is None:
        return 0
    start = ensure_from(tenant, today)
    session.add(tenant)
    return await sync_booking(session, tenant, booking, today, start)


async def reminder_status(session: AsyncSession, booking: Booking, today: date) -> dict:
    """What the Payment reminder panel on the booking shows: whether a
    reminder makes sense now, why not, the amount, the NightsBridge link, the
    day the ERP asks for it, whether it went out, and the follow-up steps."""
    from app.services import booking_bitcoin

    reason = ""
    money = None
    if booking.status != "confirmed":
        reason = "Cancelled" if booking.status == "cancelled" else "Not a confirmed stay"
    elif booking.check_in <= today:
        reason = "The guest has arrived"
    else:
        money = await rental_payments.money_for(session, booking, today)
        if money.collection is None:
            reason = "Who collects is not set yet (Payments: To clarify)"
        elif money.collection != COLLECTION_WE:
            reason = "Not collected by us"
        elif money.open is None:
            reason = "No booking value captured"
        elif money.open <= rental_payments.TOLERANCE:
            reason = "Paid"
    open_text = None
    if money is not None and money.open is not None and money.open > rental_payments.TOLERANCE:
        currency, _t, _p = await booking_bitcoin.currency_of(session, booking)
        open_text = booking_bitcoin.format_money(currency, money.open)
    sent = (await session.exec(
        select(GuestMessageSend).where(
            GuestMessageSend.booking_id == booking.id,
            GuestMessageSend.touchpoint == REMINDER_TOUCHPOINT,
        )
    )).first()
    rows = (await session.exec(
        select(RentalFollowup).where(RentalFollowup.booking_id == booking.id)
    )).all()
    order = {k: i for i, k in enumerate(KINDS)}
    link_sent_at = money.link_sent_at if money is not None else None
    return {
        "applies": not reason,
        "reason": reason or None,
        "open_amount": open_text,
        "link_sent_on": _local_day(link_sent_at) if link_sent_at else None,
        "reminder_day": reminder_day(booking, link_sent_at) if not reason else None,
        "sent_at": sent.sent_at if sent is not None and sent.status == "sent" else None,
        "sent_channel": sent.channel if sent is not None and sent.status == "sent" else None,
        "last_error": sent.error if sent is not None and sent.status == "failed" else None,
        "followups": [
            {
                "kind": r.kind, "due_on": r.due_on, "task_id": r.task_id,
                "closed_at": r.closed_at, "note": r.note,
            }
            for r in sorted(rows, key=lambda r: order.get(r.kind, 99))
        ],
    }


async def reconcile(session: AsyncSession, today: date, only: Optional[list[int]] = None) -> dict:
    """One pass over every company with units. Commits per company and
    catches its own errors (the RENT-FIN-2 shape). `only` limits the companies
    (tests). Runs after every NightsBridge mail pass (`nightsbridge_mail`)."""
    report = {"bookings": 0, "tasks": 0}
    tenant_ids = sorted((await session.exec(select(Property.tenant_id).distinct())).all())
    for tid in tenant_ids:
        if only is not None and tid not in only:
            continue
        try:
            tenant = await session.get(Tenant, tid)
            if tenant is None:
                continue
            start = ensure_from(tenant, today)
            session.add(tenant)
            live = (await session.exec(
                select(Booking.id)
                .join(Property, Property.id == Booking.property_id)  # type: ignore[arg-type]
                .where(
                    Property.tenant_id == tid,
                    Booking.status == "confirmed",
                    Booking.check_in > today,
                )
            )).all()
            # Rows still open on stays that left the live set (cancelled,
            # arrived) must be closed too.
            open_rows = (await session.exec(
                select(RentalFollowup.booking_id).where(
                    RentalFollowup.tenant_id == tid,
                    RentalFollowup.closed_at == None,  # noqa: E711
                )
            )).all()
            for booking_id in sorted(set(live) | set(open_rows)):
                booking = await session.get(Booking, booking_id)
                if booking is None:
                    continue
                report["tasks"] += await sync_booking(session, tenant, booking, today, start)
                report["bookings"] += 1
            await session.commit()
        except Exception:
            logger.exception("Payment follow-ups for company %s failed", tid)
            await session.rollback()
    return report


# ── The reminder mail ─────────────────────────────────────────────────────

_BANK_LABELS = {
    "en": ("Bank", "Account holder", "Account number", "Branch code", "SWIFT/BIC"),
    "de": ("Bank", "Kontoinhaber", "Kontonummer", "Branch Code", "SWIFT/BIC"),
}


def bank_details_html(tenant: Optional[Tenant], language: str) -> str:
    """The company's own account from Settings → Company, one line each, as the
    invoices print it. Empty without an account number: then the preview warns
    about the gap instead of sending half a bank line."""
    if tenant is None or not (tenant.bank_account_number or "").strip():
        return ""
    labels = _BANK_LABELS.get(language, _BANK_LABELS["en"])
    values = (
        tenant.bank_name, tenant.bank_account_holder, tenant.bank_account_number,
        tenant.bank_branch_code, tenant.bank_swift_bic,
    )
    return "<br>".join(
        f"{label}: {html_lib.escape(value.strip())}"
        for label, value in zip(labels, values) if value and value.strip()
    )


async def reminder_values(
    session: AsyncSession, booking: Booking, language: str, card_link: str,
) -> dict[str, str]:
    from app.services import booking_bitcoin
    from app.services.guest_automation import format_guest_date

    today = booking_bitcoin.local_today()
    money = await rental_payments.money_for(session, booking, today)
    currency, tenant, _prop = await booking_bitcoin.currency_of(session, booking)
    return {
        "balance_due": booking_bitcoin.format_money(currency, money.open)
        if money.open is not None else "",
        "payment_reference": booking.platform_ref or booking.channel_ref or f"#{booking.id}",
        "bank_details": bank_details_html(tenant, language),
        "link_sent_on": format_guest_date(_local_day(money.link_sent_at), language)
        if money.link_sent_at else "",
        "card_link": card_link,
    }


NO_BITCOIN = {"bitcoin_pay_url": "", "bitcoin_amount": "", "bitcoin_offer": "", "bitcoin_valid_until": ""}


async def reminder_context(
    session: AsyncSession, booking: Booking, card_link: str, include_bitcoin: bool,
) -> tuple[dict[str, str], str]:
    """(values, language) for the reminder: the usual guest values, the
    reminder's own, and the Bitcoin ones only when the person ticked them
    (the operator: off by default)."""
    from app.models.person import Person
    from app.services import guest_automation

    prop = await session.get(Property, booking.property_id)
    person = await session.get(Person, booking.crm_person_id) if booking.crm_person_id else None
    values, language = await guest_automation.render_context(session, booking, prop, person)
    values.update(await reminder_values(session, booking, language, card_link))
    if not include_bitcoin:
        values.update(NO_BITCOIN)
    return values, language


async def send_reminder(
    session: AsyncSession, booking: Booking, card_link: str, include_bitcoin: bool,
) -> dict:
    """Send the prepared reminder now, on a person's say-so. The send log row is
    (booking, `balance_reminder`) like every guest mail; the follow-ups are
    brought in line right after, so the reminder task closes at once."""
    from app.services import guest_automation
    from app.services.guest_automation import TouchpointWindow

    prop = await session.get(Property, booking.property_id)
    # Plain values first: a failed send rolls back and expires the ORM rows.
    booking_id, property_id, tenant_id = booking.id, booking.property_id, prop.tenant_id
    guest_email, person_id = booking.guest_email, booking.crm_person_id
    values, language = await reminder_context(session, booking, card_link, include_bitcoin)
    today = guest_automation.local_now().date()
    report = {"sent": 0, "failed": 0, "skipped": 0, "details": []}
    async with guest_automation._automation_lock:
        await guest_automation._send_touchpoint(
            session, booking_id, property_id, tenant_id, guest_email,
            values, REMINDER_TOUCHPOINT, TouchpointWindow(REMINDER_TOUCHPOINT, today, today),
            report, language=language, person_id=person_id,
            make_pay_link=include_bitcoin,
        )
    if report["sent"]:
        try:
            booking = await session.get(Booking, booking_id)
            await sync_one(session, booking, today)
            await session.commit()
        except Exception:
            logger.exception("Follow-ups after the reminder of booking %s", booking_id)
            await session.rollback()
    return report
