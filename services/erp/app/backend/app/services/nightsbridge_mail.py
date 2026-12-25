"""NightsBridge booking mails → bookings (GS-1, 2026-10-08).

Same shape as services/indemnity.py: the mailbox info@tenant B is already synced
into `mails`, so reading it needs no API, no credential and no timer. A pass
runs at the start of the hourly guest-automation job and whenever the review
list is opened.

What the two mail kinds look like was MEASURED on the box (mails 286 and 270,
2026-10-06/07), not taken from documentation:

  NEW     from booking@nightsbridge.co.za
          subject "Booking for tenant B (40274) - Booking.com, Saturday, 26 December 2026"
          body: "Source: Booking.com", a table "Name: / Email: / Tel:" whose
          values follow the three labels, "Arriving: / Leaving: / Booking ID:"
          the same way ("Saturday, 26 December 2026", "NB-123113493"), then
          "Total amount: R13,750.00", "Room Type: Sea Side Studio: Self-
          catering, 2 adults @ R2,750.00" and "allocated to: Sea Side Studio".
  CANCEL  from noreply@nightsbridge.co.za
          subject "Cancellation of Booking ID - 123038622"
          body: "Booking ID: NB-123038622", "Arrival: 2026-12-19",
          "Departing: 2026-12-26", "Client: …", "<guest> in Sea Side Studio".

Rules, in order — each with the reason it is this way:

  * A booking with the same NB id exists → update it (NightsBridge resends a
    booking when it changes; the id is the only stable key).
  * The unit is found by NAME (the mail has no other key — measured again
    for RENT-MAIL-1 on mails 286, 296, 321, 328: no room id anywhere, only
    "Room Type: <type>" and "allocated to: <room>"). The room name matches a
    unit's own name OR one of its NightsBridge aliases (`PropertyRoomAlias`),
    both through `unit_key`. Unknown name → `unmatched`, retried every pass;
    choosing the unit for it remembers the name as an alias, so the next mail
    for that room settles itself (RENT-MAIL-1: "Double Storey Cottage" after
    the cottage was renamed in GS-1).
  * Same unit and the SAME two dates as an existing row without an NB id
    (an iCal block, a hand-typed stay) → that row is completed instead of a
    second one created. Same dates only: a partial overlap is a different
    stay or a double booking, and both must stay visible (D-overlap rule).
  * Otherwise a new booking, status confirmed, source `nightsbridge_mail`.
  * Fields are FILLED, never overwritten: a human may have corrected them.
  * The amount is NightsBridge's "Total amount" → `booking_value`, which
    derives the income entry in the property ledger (the operator, 2026-10-08).
  * A cancellation acts only on a booking carrying that NB id. Cancelling a
    hand-typed stay because dates and unit happen to match is a guess, and a
    wrong guess deletes a guest; such a mail goes to review instead.
"""
from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.models.booking import Booking
from app.models.booking_mail import BookingMailImport, PropertyRoomAlias
from app.models.mail import Mail
from app.models.property import Property
from app.services import booking_checklists, guest_crm, mail_crm_link, property_finance, rental_payments

logger = logging.getLogger(__name__)

SOURCE = "nightsbridge_mail"
#: Shown as the writer of the CRM booking note this import adds (GS-BTC).
NOTE_AUTHOR = "NightsBridge mail"

_NEW_SUBJECT = re.compile(r"^\s*Booking for .+\(\d+\)", re.I)
_CANCEL_SUBJECT = re.compile(r"^\s*Cancellation of Booking ID", re.I)
_NB_REF = re.compile(r"\bNB-\d+\b")
_LONG_DATE = re.compile(
    r"\b(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\b"
)
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}
_AMOUNT = re.compile(r"R\s?([\d,]+\.\d{2})")

#: NightsBridge's source label → our business channel (BOOKING_CHANNEL_SUGGESTIONS).
#: "Own web site." (with the full stop, measured) is the booking engine on the
#: website, i.e. a direct booking; until GS-BTC it landed as the raw label.
_CHANNELS = {"booking.com": "booking_com", "airbnb": "airbnb", "own web site": "direct"}

#: The channel's own booking number (→ `ota_ref`, `Booking.channel_ref`),
#: measured on the box 2026-12-02 — the two mail kinds spell it differently:
#:   new     "Booking.COM ID = 6100000303"   "AirBnB ID HMEXAMPLE02"
#:   cancel  "Booking.com ID: 6100000404"    "Airbnb ID: HMEXAMPLE03"
_BOOKING_COM_ID = re.compile(r"Booking\.com ID\s*[=:]\s*(\d+)", re.I)
_AIRBNB_ID = re.compile(r"Airbnb ID\s*:?\s*(HM[A-Z0-9]{6,})", re.I)


def _channel_number(text: str) -> Optional[str]:
    m = _BOOKING_COM_ID.search(text) or _AIRBNB_ID.search(text)
    return m.group(1) if m else None

#: GS-BTC, measured in the mails of 2026-10-08 (see booking_mail.PAYMENT_INFO).
_CARD_SUBMITTED = re.compile(r"credit card was submitted to the \w+ gateway", re.I)
_PLATFORM_PAID = re.compile(
    r"RESERVATION HAS BEEN PRE-PAID|will pay for this booking via EFT into your bank account", re.I
)


class UnreadableBookingMail(ValueError):
    pass


@dataclass
class ParsedBookingMail:
    kind: str                       # "new" | "cancel"
    nb_ref: Optional[str] = None
    source_label: Optional[str] = None
    ota_ref: Optional[str] = None
    room_name: Optional[str] = None
    rooms: int = 0
    arrival: Optional[date] = None
    departure: Optional[date] = None
    guest_name: Optional[str] = None
    guest_email: Optional[str] = None
    guest_phone: Optional[str] = None
    adults: Optional[int] = None
    total_amount: Optional[Decimal] = None
    deposit_amount: Optional[Decimal] = None
    payment_info: Optional[str] = None     # booking_mail.PAYMENT_INFO


# ── Parsing (pure) ───────────────────────────────────────────────


def mail_lines(body_html: str) -> list[str]:
    """The mail as text lines: table cells and blocks become their own lines,
    so a label column and its value column read in order."""
    x = re.sub(r"(?is)<(style|head|script)[^>]*>.*?</\1>", "", body_html or "")
    x = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|td|th|h\d|li|table)>", "\n", x)
    x = html_lib.unescape(re.sub(r"<[^>]+>", "", x))
    lines = [re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in x.splitlines()]
    return [ln for ln in lines if ln]


def _long_date(text: str) -> Optional[date]:
    m = _LONG_DATE.search(text)
    if not m:
        return None
    month = _MONTHS.get(m.group(2).lower())
    if not month:
        return None
    try:
        return date(int(m.group(3)), month, int(m.group(1)))
    except ValueError:
        return None


def _amount(text: str) -> Optional[Decimal]:
    m = _AMOUNT.search(text)
    if not m:
        return None
    try:
        return Decimal(m.group(1).replace(",", ""))
    except InvalidOperation:
        return None


def _after(lines: list[str], label: str) -> Optional[str]:
    """Value on the same line ("Label: value")."""
    for ln in lines:
        if ln.lower().startswith(label.lower()):
            rest = ln[len(label):].strip(" :")
            if rest:
                return rest
    return None


def _block(lines: list[str], start: str, end: str) -> list[str]:
    try:
        i = next(k for k, ln in enumerate(lines) if ln.lower().startswith(start.lower()))
    except StopIteration:
        return []
    out = []
    for ln in lines[i + 1:]:
        if ln.lower().startswith(end.lower()):
            break
        out.append(ln)
    return out


def parse_new(lines: list[str]) -> ParsedBookingMail:
    p = ParsedBookingMail(kind="new")
    p.source_label = _after(lines, "Source:")
    text = "\n".join(lines)
    refs = _NB_REF.findall(text)
    p.nb_ref = refs[0] if refs else None

    guest = [ln for ln in _block(lines, "Guest details", "Booking information")
             if not re.fullmatch(r"(Name|Email|Tel):?", ln, re.I)]
    for value in guest:
        if "@" in value and not p.guest_email:
            p.guest_email = value.lower()
        elif re.fullmatch(r"[+\d][\d\s()\-]{5,}", value) and not p.guest_phone:
            p.guest_phone = value
        elif not p.guest_name:
            p.guest_name = value

    info = _block(lines, "Booking information", "Room Type")
    dates = [d for d in (_long_date(ln) for ln in info) if d]
    if len(dates) >= 2:
        p.arrival, p.departure = dates[0], dates[1]
    amounts = [a for a in (_amount(ln) for ln in info) if a is not None]
    if amounts:
        p.total_amount = amounts[0]          # Total amount, then Deposit amount
    if len(amounts) >= 2:
        p.deposit_amount = amounts[1]
    p.payment_info = payment_info_of(text)

    allocated = [ln.split(":", 1)[1].strip() for ln in lines
                 if ln.lower().startswith("allocated to:")]
    p.rooms = len(allocated)
    p.room_name = allocated[0] if allocated else None
    room_type = _after(lines, "Room Type:") or next(
        (ln for ln in lines if " adult" in ln and "@" in ln), ""
    )
    m = re.search(r"(\d+)\s+adults?", room_type or "")
    p.adults = int(m.group(1)) if m else None

    p.ota_ref = _channel_number(text)
    return p


def parse_cancel(lines: list[str]) -> ParsedBookingMail:
    p = ParsedBookingMail(kind="cancel")
    text = "\n".join(lines)
    refs = _NB_REF.findall(text)
    p.nb_ref = refs[0] if refs else None
    for label, attr in (("Arrival:", "arrival"), ("Departing:", "departure")):
        raw = _after(lines, label)
        try:
            setattr(p, attr, date.fromisoformat(raw[:10]) if raw else None)
        except ValueError:
            pass
    p.guest_name = _after(lines, "Client:")
    p.guest_email = (_after(lines, "Email:") or "").lower() or None
    m = re.search(r"^(.+?) has cancelled the following booking", text, re.M)
    p.source_label = m.group(1).strip() if m else None
    p.ota_ref = _channel_number(text)
    room = _block(lines, "Room Details", "The booking has")
    if room:
        m = re.search(r"\bin (.+)$", room[0])
        p.room_name = m.group(1).strip() if m else None
    return p


def payment_info_of(text: str) -> Optional[str]:
    """What the mail says was paid already. The platform line wins: a
    Booking.com mail never carries a card line, but if one ever did, the
    platform still collects everything."""
    if _PLATFORM_PAID.search(text):
        return "platform_prepaid"
    if _CARD_SUBMITTED.search(text):
        return "card_deposit"
    return None


def prepaid_of(row: BookingMailImport) -> Optional[Decimal]:
    """Money already paid outside the ERP, per the mail: the deposit after a
    card payment, everything when the platform collects, else nothing known.

    Since RENT-FIN-1 only shown on the import row (the review list): the
    booking's paid amount comes from payment rows, and the card deposit from
    its own PayBridge mail, which also carries the Payment ID."""
    if row.payment_info == "platform_prepaid":
        return row.total_amount
    if row.payment_info == "card_deposit":
        return row.deposit_amount
    return None


def classify(subject: str) -> Optional[str]:
    if _NEW_SUBJECT.search(subject or ""):
        return "new"
    if _CANCEL_SUBJECT.search(subject or ""):
        return "cancel"
    return None


def parse_mail(subject: str, body_html: str) -> ParsedBookingMail:
    kind = classify(subject)
    if kind is None:
        raise UnreadableBookingMail("Not a booking or cancellation mail")
    lines = mail_lines(body_html)
    p = parse_new(lines) if kind == "new" else parse_cancel(lines)
    missing = [n for n, ok in (("booking id", p.nb_ref),) if not ok]
    if kind == "new":
        missing += [n for n, ok in (
            ("arrival", p.arrival), ("departure", p.departure), ("unit", p.room_name),
        ) if not ok]
        if p.rooms > 1:
            raise UnreadableBookingMail(
                "More than one unit in one booking; split it by hand"
            )
    if missing:
        raise UnreadableBookingMail("Missing in the mail: " + ", ".join(missing))
    return p


# ── Applying ─────────────────────────────────────────────────────


def channel_of(source_label: Optional[str]) -> Optional[str]:
    if not source_label:
        return None
    key = source_label.strip().rstrip(".").strip().lower()
    return _CHANNELS.get(key, key)


def unit_key(name: str) -> str:
    """Name as the comparison sees it: case, spacing, punctuation and a
    trailing bracket ignored. the operator names the cottage "Nature Retreat
    (Cottage)" in the ERP (review round, 2026-10-08); a mail saying "Nature
    Retreat" must still find it, and the reverse as well. RENT-MAIL-1 added
    punctuation: "Double-Storey Cottage." is the same room as "Double Storey
    Cottage"."""
    name = re.sub(r"\s*\([^)]*\)\s*$", "", name or "")
    name = re.sub(r"[\W_]+", " ", name.lower().replace("&", " and "))
    return re.sub(r"\s+", " ", name).strip()


async def _unit_by_name(
    session: AsyncSession, name: Optional[str], tenant_id: Optional[int] = None,
) -> Optional[Property]:
    """Exactly one active property whose name or NightsBridge alias matches.
    Two matches are no match: picking one would be a guess. Aliases count only
    within the mail's company (`tenant_id`); without one, any company's."""
    if not name:
        return None
    key = unit_key(name)
    if not key:
        return None
    active = (await session.exec(
        select(Property).where(Property.is_active == True)  # noqa: E712
    )).all()
    ids = {p.id for p in active if unit_key(p.name) == key}
    alias_q = select(PropertyRoomAlias.property_id).where(PropertyRoomAlias.name_key == key)
    if tenant_id is not None:
        alias_q = alias_q.where(PropertyRoomAlias.tenant_id == tenant_id)
    active_ids = {p.id for p in active}
    ids |= {pid for pid in (await session.exec(alias_q)).all() if pid in active_ids}
    if len(ids) != 1:
        return None
    (only,) = ids
    return next(p for p in active if p.id == only)


async def remember_alias(
    session: AsyncSession, prop: Property, name: Optional[str], *,
    origin: str, user_id: Optional[int] = None,
) -> Optional[PropertyRoomAlias]:
    """Remember `name` as the NightsBridge name of `prop`. Nothing to remember
    when it already IS the unit's name. An alias the company already has for
    another unit moves to this one: the human who chose it has just said where
    the room is, and that outranks an older choice. Caller commits."""
    key = unit_key(name or "")
    if not key or unit_key(prop.name) == key:
        return None
    row = (await session.exec(
        select(PropertyRoomAlias).where(
            PropertyRoomAlias.tenant_id == prop.tenant_id,
            PropertyRoomAlias.name_key == key,
        )
    )).first()
    if row is None:
        row = PropertyRoomAlias(
            tenant_id=prop.tenant_id, property_id=prop.id, name=(name or "").strip(),
            name_key=key, origin=origin, created_by_user_id=user_id,
        )
    elif row.property_id != prop.id:
        row.property_id, row.origin, row.created_by_user_id = prop.id, origin, user_id
    session.add(row)
    await session.flush()
    return row


async def _by_ref(session: AsyncSession, nb_ref: str) -> Optional[Booking]:
    return (await session.exec(
        select(Booking).where(Booking.platform_ref == nb_ref).order_by(Booking.id)
    )).first()


def _fill(booking: Booking, row: BookingMailImport) -> None:
    """Fill empty fields only — a human may have corrected the others."""
    for attr, value in (
        ("guest_name", row.guest_name), ("guest_email", row.guest_email),
        ("guest_phone", row.guest_phone), ("guests_count", row.adults),
        ("channel", channel_of(row.source_label)), ("platform_ref", row.nb_ref),
        ("channel_ref", row.ota_ref),
        ("booking_value", row.total_amount),
    ):
        if value is not None and getattr(booking, attr) in (None, ""):
            setattr(booking, attr, value)
    # RENT-FIN-1: who collects, from what the mail says was paid. The money
    # itself is no longer written here: the PayBridge mail is its own row
    # (rental_payment_mail), and a platform-collected stay is paid by payout.
    if booking.collection is None:
        booking.collection = rental_payments.default_collection(booking, row.payment_info)


def _note(row: BookingMailImport) -> str:
    bits = [f"Imported from the NightsBridge booking mail ({row.nb_ref})"]
    if row.source_label:
        bits.append(f"source {row.source_label}")
    if row.ota_ref:
        bits.append(f"{row.source_label or 'platform'} ID {row.ota_ref}")
    return ", ".join(bits) + "."


#: The sentence `_note` writes, and only that one. Lazy on purpose: the source
#: may hold a full stop ("Booking.com"), and a person may type on after it.
_IMPORT_NOTE = re.compile(
    r"Imported from the NightsBridge booking mail \([^)\n]*\)"
    r"(?:, source [^,\n]+?)?(?:, [^,\n]+? ID [^\s,]+?)?\.(?=\s|$)"
)


def without_import_note(notes: Optional[str]) -> Optional[str]:
    """The notes a PERSON wrote (HK-2). On most imported stays the only note is
    our own import line; on the housekeeping plan that would hide the few that
    say something, and show a platform number nobody there needs."""
    return _IMPORT_NOTE.sub("", notes or "").strip() or None


async def _apply_new(session: AsyncSession, row: BookingMailImport) -> None:
    existing = await _by_ref(session, row.nb_ref)
    if existing is not None:
        prop = await session.get(Property, existing.property_id)
        moved = (existing.check_in, existing.check_out) != (row.arrival, row.departure)
        existing.check_in, existing.check_out = row.arrival, row.departure
        _fill(existing, row)
        if existing.status == "cancelled":
            existing.status, existing.cancelled_at = "confirmed", None
        existing.updated_at = datetime.utcnow()
        session.add(existing)
        if moved:
            await booking_checklists.reanchor_open_items(session, existing)
        if prop:
            await guest_crm.ensure_guest_person(session, existing, prop, None, system_author=NOTE_AUTHOR)
            await property_finance.recalc_derived_entries(session, existing, prop)
        row.status, row.booking_id, row.property_id = "updated", existing.id, existing.property_id
        return

    prop = (await session.get(Property, row.property_id)) if row.property_id else None
    if prop is None:
        prop = await _unit_by_name(session, row.room_name, row.tenant_id)
    if prop is None:
        row.status = "unmatched"
        row.error = (
            f"No unit named '{row.room_name}'. Choose the unit here; the ERP remembers "
            "the name for the next mail."
        )
        return
    row.property_id = prop.id

    twin = (await session.exec(
        select(Booking).where(
            Booking.property_id == prop.id,
            Booking.check_in == row.arrival,
            Booking.check_out == row.departure,
            Booking.status.in_(["confirmed", "blocked"]),  # type: ignore[attr-defined]
            Booking.platform_ref == None,  # noqa: E711
        ).order_by(Booking.id)
    )).first()
    if twin is not None:
        _fill(twin, row)
        twin.status = "confirmed"
        # The human-curated flag also shields it from a feed sync, should
        # anybody switch iCal on again.
        twin.user_modified = True
        twin.updated_at = datetime.utcnow()
        session.add(twin)
        await guest_crm.ensure_guest_person(session, twin, prop, None, system_author=NOTE_AUTHOR)
        await property_finance.recalc_derived_entries(session, twin, prop)
        row.status, row.booking_id, row.error = "merged", twin.id, None
        return

    booking = Booking(
        property_id=prop.id,
        check_in=row.arrival, check_out=row.departure,
        guest_name=row.guest_name, guest_email=row.guest_email, guest_phone=row.guest_phone,
        guests_count=row.adults, source=SOURCE, status="confirmed",
        channel=channel_of(row.source_label), platform_ref=row.nb_ref,
        channel_ref=row.ota_ref,
        booking_value=row.total_amount,
        notes=_note(row), created_by_user_id=None,
    )
    booking.collection = rental_payments.default_collection(booking, row.payment_info)
    session.add(booking)
    await session.flush()
    await guest_crm.ensure_guest_person(session, booking, prop, None, system_author=NOTE_AUTHOR)
    await property_finance.recalc_derived_entries(session, booking, prop)
    row.status, row.booking_id, row.error = "created", booking.id, None


async def _apply_cancel(session: AsyncSession, row: BookingMailImport) -> None:
    booking = await _by_ref(session, row.nb_ref)
    if booking is None:
        row.status = "unmatched"
        row.error = (
            f"No booking carries {row.nb_ref}. If the stay was typed in by hand, "
            "cancel it there and dismiss this line."
        )
        return
    row.booking_id, row.property_id = booking.id, booking.property_id
    if booking.status != "cancelled":
        booking.status = "cancelled"
        booking.cancelled_at = datetime.utcnow()
        booking.updated_at = booking.cancelled_at
        booking.user_modified = True
        session.add(booking)
        await booking_checklists.remove_open_items(session, booking.id)
        await property_finance.remove_auto_entries(session, booking.id)
    row.status, row.error = "cancelled", None


async def apply(session: AsyncSession, row: BookingMailImport) -> None:
    """(Re)apply one import row. Caller commits."""
    if row.status in ("unreadable", "dismissed"):
        return
    if row.kind == "new":
        await _apply_new(session, row)
    else:
        await _apply_cancel(session, row)
    row.updated_at = datetime.utcnow()
    session.add(row)


# ── Ingest ───────────────────────────────────────────────────────

_lock = asyncio.Lock()


def _senders() -> list[str]:
    return [s.strip().lower() for s in settings.nightsbridge_senders.split(",") if s.strip()]


async def ingest_mail(session: AsyncSession, mail: Mail) -> BookingMailImport:
    kind = classify(mail.subject or "")
    row = BookingMailImport(tenant_id=mail.tenant_id, mail_id=mail.id, kind=kind or "new")
    try:
        p = parse_mail(mail.subject or "", mail.body_html or mail.body_text or "")
    except UnreadableBookingMail as exc:
        row.status, row.error = "unreadable", str(exc)
        session.add(row)
        await session.flush()
        return row
    for attr in ("nb_ref", "source_label", "ota_ref", "room_name", "arrival", "departure",
                 "guest_name", "guest_email", "guest_phone", "adults", "total_amount",
                 "deposit_amount", "payment_info"):
        setattr(row, attr, getattr(p, attr))
    session.add(row)
    await session.flush()
    await apply(session, row)
    return row


async def backfill_channel_refs(session: AsyncSession) -> int:
    """Give imported bookings the channel number their mail carries.

    Two gaps from before RENT-FIN-0, closed here rather than in the migration
    (schema only since ID-3): the Airbnb code was never read from the mail
    (`ota_ref` empty on those rows), and no booking had `channel_ref` at all.
    Fill-only like `_fill` — a number a person typed stays. Only platform
    bookings are re-read: a website booking has no channel number, and reading
    its mail again every hour would find nothing forever. Caller commits.
    Returns how many bookings got a number.
    """
    platform = or_(
        BookingMailImport.source_label.ilike("%booking.com%"),  # type: ignore[union-attr]
        BookingMailImport.source_label.ilike("%airbnb%"),  # type: ignore[union-attr]
    )
    for row, mail in (await session.exec(
        select(BookingMailImport, Mail)
        .join(Mail, Mail.id == BookingMailImport.mail_id)
        .where(BookingMailImport.ota_ref == None, platform)  # noqa: E711
    )).all():
        number = _channel_number("\n".join(mail_lines(mail.body_html or mail.body_text or "")))
        if number:
            row.ota_ref = number
            session.add(row)

    filled = 0
    for row, booking in (await session.exec(
        select(BookingMailImport, Booking)
        .join(Booking, Booking.id == BookingMailImport.booking_id)
        .where(BookingMailImport.ota_ref != None, Booking.channel_ref == None)  # noqa: E711
        .order_by(BookingMailImport.id)
    )).all():
        if booking.channel_ref is None:      # two mails of one booking: first wins
            booking.channel_ref = row.ota_ref
            session.add(booking)
            filled += 1
    if filled:
        await session.flush()
        logger.info("NightsBridge: %d booking(s) got their channel number", filled)
    return filled


async def ingest_pending(session: AsyncSession) -> dict:
    """Read new NightsBridge mails (oldest first, so a cancellation follows its
    booking) and retry the unmatched ones. Commits per mail."""
    report = {"new": 0, "retried": 0}
    senders = _senders()
    if not senders:
        return report
    async with _lock:
        seen = select(BookingMailImport.mail_id).where(BookingMailImport.mail_id != None)  # noqa: E711
        mails = (await session.exec(
            select(Mail).where(
                func.lower(Mail.from_addr).in_(senders),
                Mail.id.not_in(seen),  # type: ignore[union-attr]
            ).order_by(Mail.received_at, Mail.id)
        )).all()
        for mail in mails:
            if classify(mail.subject or "") is None:
                continue                      # statements, link requests, …
            try:
                await ingest_mail(session, mail)
                await session.commit()
                report["new"] += 1
            except IntegrityError:
                await session.rollback()
            except Exception:
                logger.exception("NightsBridge mail %s could not be imported", mail.id)
                await session.rollback()

        for row in (await session.exec(
            select(BookingMailImport).where(
                BookingMailImport.status == "unmatched",
                BookingMailImport.resolved_manually == False,  # noqa: E712
            ).order_by(BookingMailImport.id)
        )).all():
            try:
                await apply(session, row)
                await session.commit()
                if row.status != "unmatched":
                    report["retried"] += 1
            except Exception:
                logger.exception("NightsBridge import %s could not be re-applied", row.id)
                await session.rollback()

        # RENT-FIN-0: a guest may write before the booking mail arrived, and
        # the import above is what gives the booking its reservation number
        # and its CRM person — so the relay mails are linked after it.
        try:
            report["channel_refs"] = await backfill_channel_refs(session)
            report["relay_linked"] = await mail_crm_link.link_relay_mails(session)
            await session.commit()
        except Exception:
            logger.exception("Booking.com relay mails could not be linked")
            await session.rollback()

    # RENT-FIN-1: payment mails after the booking mails, so a payment finds the
    # booking its own mail announced. Outside the lock above: the reader has
    # its own. Local import: the reader uses this module's `mail_lines`.
    from app.services import rental_payment_mail
    try:
        report["payments"] = await rental_payment_mail.ingest_pending(session)
    except Exception:
        logger.exception("Payment mails could not be read")
        await session.rollback()

    # RENT-FIN-2: the documents behind that money, after the payments they
    # hang on. Commits per company and catches its own errors.
    from app.services import booking_bitcoin, rental_documents
    try:
        report["documents"] = await rental_documents.reconcile(session, booking_bitcoin.local_today())
    except Exception:
        logger.exception("Rental documents could not be planned")
        await session.rollback()

    # RENT-FIN-3: the follow-ups of an open balance, after the payments and
    # links of this pass, so a card that came in an hour ago closes its steps
    # instead of raising a reminder. Tasks only; nothing is sent from here.
    from app.services import rental_followups
    try:
        report["followups"] = await rental_followups.reconcile(session, booking_bitcoin.local_today())
    except Exception:
        logger.exception("Payment follow-ups could not be planned")
        await session.rollback()
    return report
