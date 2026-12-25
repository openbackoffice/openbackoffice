"""Cases that need a human: what is open, and one mail per case (RENT-MAIL-1).

Two NightsBridge bookings waited in the review list on 2026-10-14 and were
found by chance. A review list is a screen; nobody opens it unless something
sends them there. This module is that something.

WHAT COUNTS (scope-sync 2026-10-14, the owner's choice — not "everything with a
status"):

  booking_import  a NightsBridge mail the importer could not settle: a room
                  name no unit carries, or a cancellation of a stay that
                  carries no NightsBridge id
  guest_send      an automatic guest mail that failed through its WHOLE send
                  window; while the window is open the hourly run retries, so
                  a failure that heals itself is nobody's work
  mail_account    a mailbox the machine switched off (mail-safety A3/A4). Also
                  goes to `ops_alert_email`: when the company inbox is the one
                  switched off, nothing it receives is read any more, the
                  NightsBridge mails included
  balance_reminder  a stay we collect whose NightsBridge card link ran out
                  unpaid (RENT-FIN-3): somebody has to make a fresh link and
                  send the prepared reminder; the ERP cannot make the link
  newsletter_signup  a website sign-up mail without an address or consent
  newsletter_bounce  a bounce of our mailing, while its subscriber is still
                     active (NL-WEB-1, scope sync 2026-10-14: "nur melden")

Deliberately not: unreadable mails and indemnities without a stay (both stay on
their review lists), and anything the bell already announces by date.

STATES, NOT EVENTS. `open_cases` derives every case from its own table on each
call, so a case settled on its own screen disappears without anybody closing
it here — the rule of the bell (notifications_feed). The bell reads the same
function, so the two cannot disagree about what is open.

`attention_alerts` remembers only what a state cannot: that the mail went out.
One row per case key; reopened when a settled case comes back.

SENDING goes through `email.send_email` → `system_email.send_via`, the system
mailbox with the A1 environment gate, the instance arming (R6) and its own
auth circuit breaker. Nothing here opens a connection itself.
"""
from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from fastapi.concurrency import run_in_threadpool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.timezone import business_today
from app.models.attention import MAX_ATTEMPTS, AttentionAlert
from app.models.booking import Booking
from app.models.booking_mail import BookingMailImport
from app.models.guest_message import GuestMessageSend
from app.models.mail_account import MailAccountConfig
from app.models.property import Property
from app.services import instance_values

logger = logging.getLogger(__name__)

#: A guest mail that missed its window stays a case this long, then leaves the
#: bell. The mail about it went out on the first day; a line that can never be
#: settled (the window is gone) must not sit in the bell for good.
GUEST_SEND_DAYS: int = 14

BOOKING_MAILS_PATH = "/rentals/booking-mails"
MAILBOX_SETTINGS_PATH = "/settings/integrations"
NEWSLETTER_INTAKE_PATH = "/marketing?intake=1"

_TOUCHPOINT_NAMES = {
    "before_7d": "the pre-arrival mail",
    "before_1d": "the day-before mail",
    "during_stay": "the mid-stay mail",
    "after_3d": "the thank-you mail",
    "review_7d": "the review request",
}

_DISABLED_REASONS = {
    "auth_failed": "The mail server refused the password three times in a row. "
                   "Enter the current password and switch the mailbox on again.",
    "decryption_failed": "The stored password could not be read on this machine. "
                         "Enter it again and switch the mailbox on again.",
}


@dataclass(frozen=True)
class Case:
    key: str
    kind: str
    tenant_id: Optional[int]
    title: str
    detail: str
    #: Frontend route that settles it.
    path: str
    #: The instant this became true, naive UTC.
    since: datetime
    #: Also mailed to `ops_alert_email`.
    ops: bool = False


def _day(d: Optional[date]) -> str:
    return f"{d.day} {d.strftime('%b %Y')}" if d else "?"


async def _booking_import_cases(session: AsyncSession) -> list[Case]:
    rows = (await session.exec(
        select(BookingMailImport)
        .where(BookingMailImport.status == "unmatched")
        .order_by(BookingMailImport.id)
    )).all()
    out = []
    for r in rows:
        guest = r.guest_name or "unknown guest"
        if r.kind == "new":
            title = f"Booking mail needs a unit: {guest}, {_day(r.arrival)} to {_day(r.departure)}"
            detail = (
                f"NightsBridge calls the room '{r.room_name}', and no unit has that name. "
                "Choose the unit once; the ERP remembers the name for the next mail."
            )
        else:
            title = f"Cancellation without a booking: {guest} ({r.nb_ref})"
            detail = r.error or "No booking carries this NightsBridge ID."
        out.append(Case(
            key=f"booking_import:{r.id}", kind="booking_import", tenant_id=r.tenant_id,
            title=title, detail=detail, path=BOOKING_MAILS_PATH, since=r.created_at,
        ))
    return out


async def _guest_send_cases(session: AsyncSession, today: date) -> list[Case]:
    # Lazy: guest_automation imports half the services layer.
    from app.services.guest_automation import touchpoint_schedule

    rows = (await session.exec(
        select(GuestMessageSend, Booking, Property)
        .join(Booking, GuestMessageSend.booking_id == Booking.id)  # type: ignore[arg-type]
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(
            GuestMessageSend.status == "failed",
            Booking.status.in_(["confirmed", "completed"]),  # type: ignore[attr-defined]
        )
        .order_by(GuestMessageSend.id)
    )).all()
    out = []
    for send, booking, prop in rows:
        window = touchpoint_schedule(booking.check_in, booking.check_out).get(send.touchpoint)
        # Manual touchpoints have no window: whoever clicked saw the error.
        if window is None or today <= window.last_valid:
            continue
        if (today - window.last_valid).days > GUEST_SEND_DAYS:
            continue
        what = _TOUCHPOINT_NAMES.get(send.touchpoint, send.touchpoint)
        guest = booking.guest_name or "the guest"
        out.append(Case(
            key=f"guest_send:{send.id}", kind="guest_send", tenant_id=prop.tenant_id,
            title=f"Guest mail not sent: {what} to {guest} ({prop.name})",
            detail=(
                f"It failed on every try until its window closed on {_day(window.last_valid)}. "
                f"Last error: {send.error or 'none recorded'}"
            ),
            path=f"/rentals/bookings/{booking.id}", since=send.updated_at,
        ))
    return out


async def _balance_reminder_cases(session: AsyncSession) -> list[Case]:
    """RENT-FIN-3: a stay whose NightsBridge card link ran out unpaid. The ERP
    cannot make a fresh link, so a person has to (scope sync 2026-12-03: mail +
    task + bell). Open while the reminder step is open: it closes when the
    reminder is sent, the balance is paid, the stay is cancelled, or its task
    is completed or deleted."""
    from app.models.rental_followup import KIND_REMINDER, RentalFollowup

    rows = (await session.exec(
        select(RentalFollowup, Booking, Property)
        .join(Booking, RentalFollowup.booking_id == Booking.id)  # type: ignore[arg-type]
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(
            RentalFollowup.kind == KIND_REMINDER,
            RentalFollowup.closed_at.is_(None),  # type: ignore[union-attr]
            RentalFollowup.task_made == True,  # noqa: E712
        )
        .order_by(RentalFollowup.id)
    )).all()
    out = []
    for row, booking, prop in rows:
        guest = booking.guest_name or "the guest"
        out.append(Case(
            key=f"balance_reminder:{booking.id}", kind="balance_reminder",
            tenant_id=prop.tenant_id,
            title=f"Payment reminder: {guest}, {prop.name}, arrives {_day(booking.check_in)}",
            detail=(
                "The NightsBridge card link ran out and the balance is still open. "
                "Create a fresh card link in NightsBridge, then open the booking, paste it "
                "under Payment reminder and send the prepared mail."
            ),
            path=f"/rentals/bookings/{booking.id}", since=row.created_at,
        ))
    return out


async def _mail_account_cases(session: AsyncSession) -> list[Case]:
    rows = (await session.exec(
        select(MailAccountConfig)
        .where(MailAccountConfig.disabled_reason.is_not(None))  # type: ignore[union-attr]
        .order_by(MailAccountConfig.id)
    )).all()
    return [
        Case(
            key=f"mail_account:{a.id}", kind="mail_account", tenant_id=a.tenant_id,
            title=f"Mailbox switched off: {a.address}",
            detail=_DISABLED_REASONS.get(
                a.disabled_reason or "", f"Switched off by the system ({a.disabled_reason}).",
            ) + " Until then the ERP reads nothing that arrives there.",
            path=MAILBOX_SETTINGS_PATH, since=a.last_error_at or a.updated_at, ops=True,
        )
        for a in rows
    ]


async def _newsletter_cases(session: AsyncSession) -> list[Case]:
    """NL-WEB-1: a website sign-up that could not be read, and a bounce of one
    of our mailings (scope sync 2026-10-14: report bounces, a human sets the
    subscriber to 'bounced'). A bounce settles itself once its subscriber is no
    longer active; both settle on Dismiss."""
    from app.services import newsletter_intake

    out: list[Case] = []
    for row in await newsletter_intake.open_unreadable(session):
        out.append(Case(
            key=f"newsletter_signup:{row.id}", kind="newsletter_signup", tenant_id=row.tenant_id,
            title=f"Newsletter sign-up could not be read: {row.email or 'no address'}",
            detail=(
                f"{row.error or 'The mail did not parse.'} Open the mail, add the subscriber "
                "by hand if it is a real sign-up, then dismiss it."
            ),
            path=NEWSLETTER_INTAKE_PATH, since=row.created_at,
        ))
    for row, sub in await newsletter_intake.open_bounces(session):
        if sub is not None:
            detail = (
                f"A newsletter to {sub.email} came back undelivered. If the address is gone "
                "for good, set the subscriber to 'Bounced'; that settles this. Otherwise dismiss it."
            )
        else:
            detail = (
                "A delivery failure report arrived in the newsletter mailbox and names no "
                "subscriber we know. Open the mail and decide."
            )
        out.append(Case(
            key=f"newsletter_bounce:{row.id}", kind="newsletter_bounce", tenant_id=row.tenant_id,
            title=f"Newsletter bounce: {row.email or 'unknown address'}",
            detail=detail, path=NEWSLETTER_INTAKE_PATH, since=row.created_at,
        ))
    return out


async def open_cases(
    session: AsyncSession,
    *,
    kinds: Optional[Iterable[str]] = None,
    today: Optional[date] = None,
) -> list[Case]:
    """Every open case, read-only. `kinds` narrows it (the bell asks per
    source: the rentals ones, and the newsletter ones)."""
    wanted = set(kinds) if kinds is not None else None
    today = today or business_today()
    cases: list[Case] = []
    if wanted is None or "booking_import" in wanted:
        cases += await _booking_import_cases(session)
    if wanted is None or "guest_send" in wanted:
        cases += await _guest_send_cases(session, today)
    if wanted is None or "balance_reminder" in wanted:
        cases += await _balance_reminder_cases(session)
    if wanted is None or "mail_account" in wanted:
        cases += await _mail_account_cases(session)
    if wanted is None or wanted & {"newsletter_signup", "newsletter_bounce"}:
        cases += [
            c for c in await _newsletter_cases(session)
            if wanted is None or c.kind in wanted
        ]
    return cases


# ── Mailing ──────────────────────────────────────────────────────


def _addresses(raw: str) -> list[str]:
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def _bodies(case: Case) -> tuple[str, str]:
    link = f"{settings.frontend_base_url.rstrip('/')}{case.path}"
    text = (
        f"{case.title}\n\n{case.detail}\n\nOpen it in the ERP:\n{link}\n\n"
        "You get one mail per case. When it is settled, nothing more is sent.\n"
    )
    page = (
        "<div style=\"font-family:Arial,sans-serif;font-size:14px;line-height:1.5;color:#1f2937\">"
        f"<p style=\"font-size:16px;font-weight:bold;margin:0 0 12px\">{html.escape(case.title)}</p>"
        f"<p style=\"margin:0 0 16px\">{html.escape(case.detail)}</p>"
        f"<p style=\"margin:0 0 24px\"><a href=\"{html.escape(link)}\">Open it in the ERP</a></p>"
        "<p style=\"font-size:12px;color:#6b7280;margin:0\">You get one mail per case. "
        "When it is settled, nothing more is sent.</p></div>"
    )
    return page, text


async def sync_alerts(session: AsyncSession, cases: list[Case], now: datetime) -> list[AttentionAlert]:
    """Bring `attention_alerts` in line with the open cases; return the rows
    still owed a mail. Commits."""
    by_key = {c.key: c for c in cases}
    rows = (await session.exec(
        select(AttentionAlert).where(
            AttentionAlert.resolved_at.is_(None)  # type: ignore[union-attr]
            | AttentionAlert.case_key.in_(list(by_key) or [""])  # type: ignore[attr-defined]
        )
    )).all()
    known = {r.case_key: r for r in rows}
    for key, case in by_key.items():
        row = known.get(key)
        if row is None:
            session.add(AttentionAlert(
                case_key=key, kind=case.kind, tenant_id=case.tenant_id,
                title=case.title, opened_at=now,
            ))
        elif row.resolved_at is not None:
            # The same case is back (a mailbox switched off a second time):
            # that is news again.
            row.resolved_at, row.mailed_at, row.attempts, row.last_error = None, None, 0, None
            row.opened_at, row.title = now, case.title
            session.add(row)
    for key, row in known.items():
        if key not in by_key and row.resolved_at is None:
            row.resolved_at = now
            session.add(row)
    await session.commit()
    return list((await session.exec(
        select(AttentionAlert).where(
            AttentionAlert.resolved_at.is_(None),  # type: ignore[union-attr]
            AttentionAlert.mailed_at.is_(None),  # type: ignore[union-attr]
            AttentionAlert.attempts < MAX_ATTEMPTS,
        ).order_by(AttentionAlert.id)
    )).all())


_lock = asyncio.Lock()


async def notify_pending(session: AsyncSession, *, now: Optional[datetime] = None) -> dict:
    """One pass: sync the alert rows, then mail every case not mailed yet.
    Called by `run_needs_you_tick` right after the NightsBridge ingest, so a
    booking mail that could not be settled is mailed in the pass that read it."""
    from app.services import system_email
    from app.services.email import send_email
    from app.services.mail_transport import announce_blocked, mail_outbound_allowed

    report = {"open": 0, "mailed": 0, "failed": 0}
    async with _lock:
        now = now or datetime.utcnow()
        cases = await open_cases(session)
        report["open"] = len(cases)
        owed = await sync_alerts(session, cases, now)
        if not owed:
            return report
        if not mail_outbound_allowed():
            announce_blocked("the needs-you alert mails were not sent")
            return report
        primary = _addresses(await instance_values.get(session, instance_values.ATTENTION_EMAIL))
        ops = _addresses(await instance_values.get(session, instance_values.OPS_ALERT_EMAIL))
        config = await system_email.resolve(session)
        if not config.configured:
            logger.warning("Needs-you alerts not sent: %s", system_email.describe_unconfigured(config))
            return report
        by_key = {c.key: c for c in cases}
        for row in owed:
            case = by_key.get(row.case_key)
            if case is None:  # pragma: no cover - sync_alerts resolved it
                continue
            recipients = primary + ([a for a in ops if a not in primary] if case.ops else [])
            if not recipients:
                continue
            page, text = _bodies(case)
            sent, errors = 0, []
            for to in recipients:
                try:
                    await run_in_threadpool(
                        send_email, to, f"[ERP] Needs you: {case.title}", page, text, config,
                    )
                    sent += 1
                except Exception as exc:  # one address must not stop the others
                    logger.warning("Needs-you alert %s to %s failed: %s", row.case_key, to, exc)
                    errors.append(f"{to}: {exc}")
            if sent:
                row.mailed_at = datetime.utcnow()
                report["mailed"] += 1
            else:
                row.attempts += 1
                report["failed"] += 1
            row.last_error = "; ".join(errors) or None
            session.add(row)
            await session.commit()
    return report


async def run_needs_you_tick() -> dict:
    """Scheduler entry (RENT-MAIL-1b, every `needs_you_interval_minutes`).

    Reads new NightsBridge mails first — they arrive with the five-minute mail
    poll, and waiting for the hourly guest run is what made the first version
    up to an hour late — then mails what is open. The ingest only reads
    `mails`, so it runs with outbound off too; `notify_pending` checks the gate
    itself. The ingest is skipped while Rentals is switched off: bookings of a
    module that is off are not this job's to create. The job itself belongs to
    no module (JOB_MODULES), because a switched-off mailbox is news whichever
    modules are on."""
    from app.core.database import AsyncSessionLocal
    from app.core.instance import module_enabled
    from app.services import nightsbridge_mail

    from app.services import newsletter_intake

    report: dict = {}
    if module_enabled("rentals"):
        try:
            async with AsyncSessionLocal() as session:
                report["ingest"] = await nightsbridge_mail.ingest_pending(session)
        except Exception:
            logger.exception("NightsBridge ingest failed; needs-you alerts continue")
    # NL-WEB-1: website sign-ups and bounces from the newsletter mailbox, in the
    # same tick for the same reason — an unreadable one is mailed in the pass
    # that read it. Skipped while Marketing is off, like Rentals above.
    if module_enabled("marketing"):
        try:
            async with AsyncSessionLocal() as session:
                report["newsletter"] = await newsletter_intake.ingest_pending(session)
        except Exception:
            logger.exception("Newsletter intake failed; needs-you alerts continue")
    try:
        async with AsyncSessionLocal() as session:
            report["alerts"] = await notify_pending(session)
    except Exception:
        logger.exception("Needs-you alerts failed")
    return report
