"""Online indemnity: read the website's submission mails, match them (GS-1).

The pipeline (no timer of its own, so no new host mechanism to keep alive):

    mails from indemnity_sender (instance value)  ──parse──▶  IndemnitySubmission
        └─ person: CRM match by email, phone, name (the guest_crm rule) or create
        └─ booking: unit slug + arrival ±1 day → matched / ambiguous / unmatched

`ingest_pending` runs at the start of the hourly guest-automation pass (an
in-process job that already exists, also where sending is switched off) and
lazily in the two routes that SHOW indemnity state: the review list and the
booking's guest-site card. NOT in the bell — the feed reads and never writes —
which is why the bell may lag a fresh form by up to an hour. The query for
"anything new?" is one indexed select, so calling it on read costs nothing when
there is nothing to do. Unmatched and ambiguous rows are re-matched on every
pass, because the usual order of events is: the guest fills the form from the
confirmation mail, and the stay is typed into the ERP later — or the other way
round for an iCal booking whose guest is unknown until the form arrives.

What the mail looks like was MEASURED on the three test submissions of
2026-10-07 (mails 279/281/282 on the box), not assumed:

  * subject  "[Ecoresort the town] Indemnity – <name> – <slug> from <date>"
             — the only place the SLUG appears; the body names the unit by its
             display name ("Mountain Side Studio"),
  * body     "<p><strong>Online indemnity confirmed</strong> · text version
             2026-10-07 (DE, English text prevails)</p>" and then one
             "<div><strong>Label</strong>: value</div>" per field,
  * the yes/no fields are TRANSLATED ("Ja" on the German form), so "accepted"
             is read from a list of affirmatives, not from "1".
"""
from __future__ import annotations

import asyncio
import html as html_lib
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.timezone import business_today, business_tz
from app.models.booking import Booking
from app.models.checklist import ChecklistItem
from app.models.indemnity import IndemnitySubmission
from app.models.mail import Mail
from app.models.person import Person
from app.models.property import Property
from app.services import guest_crm, instance_values

logger = logging.getLogger(__name__)

#: The website states its timestamps with their zone ("… 12:35:41 SAST"). That
#: is the SITE's zone, not necessarily the installation's, so it is read from
#: the stamp itself. GS-1 wrote the bot's zone here as a constant (NI-1 breach);
#: these are abbreviations that name ONE fixed offset wherever they are used —
#: a fact about time zones, like the freemail list is about the internet.
#: An ambiguous one (IST, CST) is deliberately absent: a stamp without a
#: readable zone falls back to the installation's (`business_tz`).
_FIXED_ZONES: dict[str, timedelta] = {
    "UTC": timedelta(0), "GMT": timedelta(0), "Z": timedelta(0),
    "WET": timedelta(0), "WEST": timedelta(hours=1), "BST": timedelta(hours=1),
    "CET": timedelta(hours=1), "CEST": timedelta(hours=2), "WAT": timedelta(hours=1),
    "EET": timedelta(hours=2), "EEST": timedelta(hours=3),
    "CAT": timedelta(hours=2), "SAST": timedelta(hours=2), "EAT": timedelta(hours=3),
}
_OFFSET = re.compile(r"^([+-])(\d{2}):?(\d{2})$")

#: "±1 day" — the operator’s rule for matching the arrival date.
ARRIVAL_TOLERANCE_DAYS = 1

#: The team gets the reminder when the stay is this close and nothing is on
#: file (the operator: "Erinnerung, wenn 3 Tage vor Anreise noch nichts vorliegt").
REMINDER_DAYS_BEFORE = 3

_AFFIRMATIVE = {"1", "yes", "ja", "true", "y", "on", "accepted", "x", "✓"}

#: A submission the website team made to test the form. Measured on the three
#: of 2026-10-07: "the operator (TEST)", "the operator (TEST 2 DE)". Upper case
#: and in brackets, so a guest named "Testa" or "test" in free text is safe.
_TEST_MARKER = re.compile(r"\(TEST\b")

_SUBJECT_SLUG = re.compile(
    r"[–-]\s*([a-z0-9]+(?:-[a-z0-9]+)*)\s+from\s+\d{4}-\d{2}-\d{2}\s*$"
)
_VERSION = re.compile(
    r"text version\s+(\d{4}-\d{2}-\d{2})\s*(?:\(([A-Za-z]{2})\b[^)]*\))?", re.I
)
_FIELD = re.compile(r"<strong>\s*([^<]+?)\s*</strong>\s*:\s*(.*?)\s*</div>", re.S | re.I)

#: The website's labels → our field names. The file format on the web host
#: uses the same labels, so a later file reader can feed `build_fields` too.
_LABELS = {
    "indemnity version": "version_line",
    "place": "place",
    "arrival": "arrival",
    "departure": "departure",
    "name": "name",
    "email": "email",
    "phone": "phone",
    "adults": "adults",
    "children": "children",
    "other adults": "other_adults",
    "indemnity accepted": "indemnity_accepted",
    "privacy accepted": "privacy_accepted",
    "signature (typed name)": "signature",
    "submitted": "submitted",
    "ip address": "ip_address",
}


class UnreadableSubmission(ValueError):
    """The mail is from the website but does not carry what a submission needs."""


@dataclass
class ParsedSubmission:
    text_version: Optional[str] = None
    text_language: Optional[str] = None
    unit_slug: Optional[str] = None
    place: Optional[str] = None
    arrival: Optional[date] = None
    departure: Optional[date] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    adults: Optional[int] = None
    children: Optional[int] = None
    other_adults: Optional[str] = None
    indemnity_accepted: bool = False
    privacy_accepted: bool = False
    signature: Optional[str] = None
    submitted_at: Optional[datetime] = None
    ip_address: Optional[str] = None
    is_test: bool = False
    raw: dict[str, str] = field(default_factory=dict)


# ── Parsing (pure) ───────────────────────────────────────────────


def _clean(value: str) -> str:
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    value = re.sub(r"<[^>]+>", "", value)
    value = html_lib.unescape(value)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in value.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _parse_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _parse_int(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    m = re.search(r"\d+", value)
    return int(m.group()) if m else None


def _parse_submitted(value: Optional[str]) -> Optional[datetime]:
    """"2026-10-07 12:35:41 SAST" → naive UTC (the schema's convention)."""
    if not value:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)\s*(\S*)", value.strip())
    if not m:
        return None
    try:
        local = datetime.fromisoformat(f"{m.group(1)} {m.group(2)}")
    except ValueError:
        return None
    return local.replace(tzinfo=_stamp_zone(m.group(3))).astimezone(timezone.utc).replace(tzinfo=None)


def _stamp_zone(suffix: str):
    """The zone a timestamp names after its time, else the installation's."""
    suffix = suffix.strip().upper()
    if suffix in _FIXED_ZONES:
        return timezone(_FIXED_ZONES[suffix])
    off = _OFFSET.match(suffix)
    if off:
        delta = timedelta(hours=int(off.group(2)), minutes=int(off.group(3)))
        return timezone(-delta if off.group(1) == "-" else delta)
    return business_tz()


def _yes(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in _AFFIRMATIVE


def label_fields(body_html: str, labels: dict[str, str]) -> dict[str, str]:
    """Label → cleaned value, from the "<strong>Label</strong>: value" blocks,
    for any website form that follows this shape. `labels` maps the lower-cased
    label to a field name; the newsletter sign-up (NL-WEB-1) reads its own."""
    fields: dict[str, str] = {}
    for label, value in _FIELD.findall(body_html or ""):
        key = labels.get(_clean(label).lower())
        if key:
            fields[key] = _clean(value)
    return fields


def mail_fields(body_html: str) -> dict[str, str]:
    """Label → cleaned value for the indemnity form."""
    return label_fields(body_html, _LABELS)


def parse_submitted(value: Optional[str]) -> Optional[datetime]:
    """The website's "Submitted" stamp → naive UTC; shared with NL-WEB-1."""
    return _parse_submitted(value)


def is_test_name(name: Optional[str]) -> bool:
    """The website team's test marker, shared with NL-WEB-1."""
    return bool(name and _TEST_MARKER.search(name))


def build_fields(
    fields: dict[str, str], *, subject: str = "", version_text: str = ""
) -> ParsedSubmission:
    """Source-agnostic: the mail parser and a future file reader both end here."""
    p = ParsedSubmission(raw=dict(fields))
    vm = _VERSION.search(version_text or fields.get("version_line", ""))
    if vm:
        p.text_version = vm.group(1)
        lang = (vm.group(2) or "").lower()
        p.text_language = lang if lang in ("en", "de") else None
    sm = _SUBJECT_SLUG.search(subject or "")
    place = fields.get("place") or None
    p.place = place
    if sm:
        p.unit_slug = sm.group(1)
    elif place and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", place):
        p.unit_slug = place  # the file format writes the slug itself
    p.arrival = _parse_date(fields.get("arrival"))
    p.departure = _parse_date(fields.get("departure"))
    p.name = fields.get("name") or None
    email = (fields.get("email") or "").strip().lower()
    p.email = email or None
    p.phone = fields.get("phone") or None
    p.adults = _parse_int(fields.get("adults"))
    p.children = _parse_int(fields.get("children"))
    p.other_adults = fields.get("other_adults") or None
    p.indemnity_accepted = _yes(fields.get("indemnity_accepted"))
    p.privacy_accepted = _yes(fields.get("privacy_accepted"))
    p.signature = fields.get("signature") or None
    p.submitted_at = _parse_submitted(fields.get("submitted"))
    p.ip_address = fields.get("ip_address") or None
    p.is_test = bool(p.name and _TEST_MARKER.search(p.name))
    return p


def parse_mail(subject: str, body_html: str) -> ParsedSubmission:
    """Raises UnreadableSubmission when the essentials are missing."""
    fields = mail_fields(body_html)
    parsed = build_fields(fields, subject=subject or "", version_text=_clean(body_html or ""))
    missing = [
        label for label, ok in (
            ("name", parsed.name),
            ("arrival", parsed.arrival),
            ("unit", parsed.unit_slug or parsed.place),
        ) if not ok
    ]
    if missing:
        raise UnreadableSubmission("Missing in the mail: " + ", ".join(missing))
    return parsed


# ── Matching ─────────────────────────────────────────────────────


async def _resolve_property(
    session: AsyncSession, slug: Optional[str], place: Optional[str]
) -> Optional[Property]:
    """By guest slug first; by display name as a fallback, which is what keeps
    a unit findable while its slug has not been entered yet."""
    if slug:
        prop = (await session.exec(
            select(Property).where(Property.guest_slug == slug)
        )).first()
        if prop:
            return prop
    if place:
        rows = (await session.exec(
            select(Property).where(func.lower(Property.name) == place.strip().lower())
        )).all()
        if len(rows) == 1:
            return rows[0]
    return None


async def candidate_bookings(
    session: AsyncSession, property_id: int, arrival: date
) -> list[Booking]:
    lo = arrival - timedelta(days=ARRIVAL_TOLERANCE_DAYS)
    hi = arrival + timedelta(days=ARRIVAL_TOLERANCE_DAYS)
    return list((await session.exec(
        select(Booking).where(
            Booking.property_id == property_id,
            Booking.status.in_(["confirmed", "completed"]),  # type: ignore[attr-defined]
            Booking.check_in >= lo,
            Booking.check_in <= hi,
        ).order_by(Booking.check_in, Booking.id)
    )).all())


async def _link_person(
    session: AsyncSession, sub: IndemnitySubmission
) -> Optional[Person]:
    """The guest_crm rule (email, phone, name; two different addresses veto a
    weaker hit), applied to the submission's own details. Creates the person
    when nothing matches, with the Guest tag like every other guest."""
    if not sub.guest_name:
        return None
    probe = SimpleNamespace(
        guest_email=sub.guest_email, guest_phone=sub.guest_phone, guest_name=sub.guest_name,
    )
    person, _basis = await guest_crm._find_matching_person(session, probe)  # type: ignore[arg-type]
    if person is None:
        first, last = guest_crm._split_guest_name(sub.guest_name)
        person = Person(
            tenant_id=sub.tenant_id, first_name=first, last_name=last,
            primary_email=sub.guest_email, phone=sub.guest_phone,
        )
        session.add(person)
        await session.flush()
        logger.info("Indemnity: created CRM person %s from submission %s", person.id, sub.id)
    else:
        # Fill gaps only — the CRM card may have been curated by hand.
        if not person.primary_email and sub.guest_email:
            person.primary_email = sub.guest_email
        if not person.phone and sub.guest_phone:
            person.phone = sub.guest_phone
        session.add(person)
    await guest_crm._ensure_guest_tag(session, person.id)
    return person


async def _apply_to_booking(
    session: AsyncSession, sub: IndemnitySubmission, booking: Booking
) -> None:
    """Link the stay: fill EMPTY guest fields (an iCal stay knows nobody until
    the form arrives), link the CRM person, tick the indemnity checklist item."""
    sub.booking_id = booking.id
    sub.status = "matched"
    sub.candidate_booking_ids = []
    if not booking.guest_name and sub.guest_name:
        booking.guest_name = sub.guest_name
    if not booking.guest_email and sub.guest_email:
        booking.guest_email = sub.guest_email
    if not booking.guest_phone and sub.guest_phone:
        booking.guest_phone = sub.guest_phone
    if booking.crm_person_id is None and sub.person_id is not None:
        booking.crm_person_id = sub.person_id
    booking.updated_at = datetime.utcnow()
    session.add(booking)
    for item in (await session.exec(
        select(ChecklistItem).where(
            ChecklistItem.booking_id == booking.id,
            ChecklistItem.kind == "indemnity",
            ChecklistItem.completed_at == None,  # noqa: E711
        )
    )).all():
        # completed_by NULL = the system ticked it, same as auto-instantiation
        # leaves created_by NULL.
        item.completed_at = datetime.utcnow()
        session.add(item)


async def match_booking(session: AsyncSession, sub: IndemnitySubmission) -> None:
    """(Re)decide the booking of one submission. Manual decisions and test or
    unreadable rows are never touched."""
    if sub.matched_manually or sub.status in ("test", "unreadable"):
        return
    if sub.property_id is None or sub.arrival is None:
        sub.status, sub.booking_id, sub.candidate_booking_ids = "unmatched", None, []
        return
    candidates = await candidate_bookings(session, sub.property_id, sub.arrival)
    if len(candidates) == 1:
        await _apply_to_booking(session, sub, candidates[0])
    elif len(candidates) > 1:
        sub.status, sub.booking_id = "ambiguous", None
        sub.candidate_booking_ids = [b.id for b in candidates]
    else:
        sub.status, sub.booking_id, sub.candidate_booking_ids = "unmatched", None, []
    sub.updated_at = datetime.utcnow()
    session.add(sub)


async def assign_booking(
    session: AsyncSession, sub: IndemnitySubmission, booking: Optional[Booking]
) -> None:
    """A human's decision from the review list; None sends it back to the
    automatic matcher. Caller commits."""
    if booking is None:
        sub.matched_manually = False
        sub.booking_id = None
        sub.status = "unmatched"
        await match_booking(session, sub)
        return
    sub.matched_manually = True
    await _apply_to_booking(session, sub, booking)
    sub.updated_at = datetime.utcnow()
    session.add(sub)


# ── Ingest ───────────────────────────────────────────────────────

_ingest_lock = asyncio.Lock()


#: The website's indemnity subject: "[Ecoresort the town] Indemnity – <name> – …".
#: Found on the box at the first deploy (2026-10-08): the same sender also
#: mails the booking-request form ("[Ecoresort the town] Booking request – …")
#: and other forms ("… Ubuntu – …"). Sender alone made those three "unreadable"
#: submissions in the review list; sender AND subject is what identifies one.
_INDEMNITY_SUBJECT = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?Indemnity\b", re.I)


def is_indemnity_subject(subject: Optional[str]) -> bool:
    return bool(_INDEMNITY_SUBJECT.search(subject or ""))


async def _new_mails(session: AsyncSession) -> list[Mail]:
    sender = (await instance_values.get(session, instance_values.INDEMNITY_SENDER)).lower()
    if not sender:
        return []
    seen = select(IndemnitySubmission.mail_id).where(
        IndemnitySubmission.mail_id != None  # noqa: E711
    )
    rows = (await session.exec(
        select(Mail).where(
            func.lower(Mail.from_addr) == sender,
            Mail.id.not_in(seen),  # type: ignore[union-attr]
        ).order_by(Mail.received_at, Mail.id)
    )).all()
    return [m for m in rows if is_indemnity_subject(m.subject)]


async def _drop_non_indemnity_rows(session: AsyncSession) -> int:
    """Self-heal for the rows the first deploy made from other website forms:
    an `unreadable` row whose mail is not an indemnity mail was never a
    submission. Only `unreadable` ones — nothing else can stem from that bug.
    Caller commits."""
    rows = (await session.exec(
        select(IndemnitySubmission, Mail)
        .join(Mail, Mail.id == IndemnitySubmission.mail_id)  # type: ignore[arg-type]
        .where(IndemnitySubmission.status == "unreadable")
    )).all()
    dropped = 0
    for sub, mail in rows:
        if not is_indemnity_subject(mail.subject):
            await session.delete(sub)
            dropped += 1
    return dropped


async def ingest_mail(session: AsyncSession, mail: Mail) -> IndemnitySubmission:
    """One mail → one row (unreadable ones too, so the review list shows them
    and the mail is not re-read forever). Adds to the session; caller commits."""
    sub = IndemnitySubmission(tenant_id=mail.tenant_id, mail_id=mail.id)
    try:
        p = parse_mail(mail.subject or "", mail.body_html or mail.body_text or "")
    except UnreadableSubmission as exc:
        sub.status, sub.error = "unreadable", str(exc)
        session.add(sub)
        await session.flush()
        return sub

    sub.text_version, sub.text_language = p.text_version, p.text_language
    sub.unit_slug, sub.arrival, sub.departure = p.unit_slug, p.arrival, p.departure
    sub.guest_name, sub.guest_email, sub.guest_phone = p.name, p.email, p.phone
    sub.adults, sub.children, sub.other_adults = p.adults, p.children, p.other_adults
    sub.indemnity_accepted, sub.privacy_accepted = p.indemnity_accepted, p.privacy_accepted
    sub.signature, sub.ip_address = p.signature, p.ip_address
    sub.submitted_at = p.submitted_at or mail.received_at
    prop = await _resolve_property(session, p.unit_slug, p.place)
    sub.property_id = prop.id if prop else None
    session.add(sub)
    await session.flush()

    if p.is_test:
        sub.status = "test"
        return sub
    if not (p.indemnity_accepted and p.privacy_accepted):
        # The form cannot be sent without both boxes; a mail that says
        # otherwise is not a confirmation, whatever else it carries.
        sub.status, sub.error = "unreadable", "Indemnity or privacy not accepted in the mail"
        return sub

    person = await _link_person(session, sub)
    sub.person_id = person.id if person else None
    await match_booking(session, sub)
    return sub


#: Privacy notice: three years. Calendar years from the submission, not
#: 3 × 365 days, so the cut-off is the date a human would compute.
RETENTION_YEARS = 3

_PERSONAL_FIELDS = (
    "guest_name", "guest_email", "guest_phone", "other_adults", "signature",
    "ip_address", "person_id",
)


def retention_cutoff(now: datetime) -> datetime:
    try:
        return now.replace(year=now.year - RETENTION_YEARS)
    except ValueError:                   # 29 February
        return now.replace(year=now.year - RETENTION_YEARS, day=28)


async def anonymize_expired(session: AsyncSession, now: Optional[datetime] = None) -> int:
    """Blank the personal fields of submissions older than the retention
    period (the operator, 2026-10-08: "nach drei Jahren anonymisieren"). What stays:
    unit, dates, text version, the booking link and the fact that a
    confirmation existed. `person_id` goes too — the link alone names the
    person. Caller commits."""
    cutoff = retention_cutoff(now or datetime.utcnow())
    rows = (await session.exec(
        select(IndemnitySubmission).where(
            IndemnitySubmission.anonymized_at == None,  # noqa: E711
            IndemnitySubmission.submitted_at != None,  # noqa: E711
            IndemnitySubmission.submitted_at < cutoff,
        )
    )).all()
    stamp = datetime.utcnow()
    for sub in rows:
        for name in _PERSONAL_FIELDS:
            setattr(sub, name, None)
        sub.anonymized_at = stamp
        sub.updated_at = stamp
        session.add(sub)
    return len(rows)


async def ingest_pending(session: AsyncSession) -> dict:
    """Read new submission mails, retry open matches and anonymise what has
    passed the retention period. Idempotent and cheap when there is nothing to
    do; commits."""
    report = {"new": 0, "rematched": 0, "anonymized": 0, "dropped": 0}
    async with _ingest_lock:
        report["anonymized"] = await anonymize_expired(session)
        report["dropped"] = await _drop_non_indemnity_rows(session)
        if report["anonymized"] or report["dropped"]:
            await session.commit()
        for mail in await _new_mails(session):
            try:
                await ingest_mail(session, mail)
                await session.commit()
                report["new"] += 1
            except IntegrityError:
                # A concurrent pass read the same mail first (unique mail_id).
                await session.rollback()
            except Exception:
                logger.exception("Indemnity: could not ingest mail %s", mail.id)
                await session.rollback()

        horizon = business_today() - timedelta(days=30)
        open_rows = (await session.exec(
            select(IndemnitySubmission).where(
                IndemnitySubmission.status.in_(["unmatched", "ambiguous"]),  # type: ignore[attr-defined]
                IndemnitySubmission.matched_manually == False,  # noqa: E712
                IndemnitySubmission.arrival >= horizon,
            )
        )).all()
        for sub in open_rows:
            before = (sub.status, sub.booking_id)
            if sub.property_id is None:
                prop = await _resolve_property(session, sub.unit_slug, None)
                sub.property_id = prop.id if prop else None
            await match_booking(session, sub)
            if (sub.status, sub.booking_id) != before:
                report["rematched"] += 1
        await session.commit()
    return report


async def confirmed_for_bookings(
    session: AsyncSession, booking_ids: list[int]
) -> dict[int, IndemnitySubmission]:
    """booking id → its newest matched submission."""
    if not booking_ids:
        return {}
    rows = (await session.exec(
        select(IndemnitySubmission).where(
            IndemnitySubmission.booking_id.in_(booking_ids),  # type: ignore[union-attr]
            IndemnitySubmission.status == "matched",
        ).order_by(IndemnitySubmission.submitted_at)
    )).all()
    return {row.booking_id: row for row in rows}  # later rows win


async def online(session: AsyncSession) -> bool:
    """Do guests confirm the indemnity ONLINE before arrival?

    Off since GS-IND-OFF (the operator, 2026-10-10): the indemnity is signed on paper
    at check-in. Off takes away everything that ASKS the guest or the team for
    the online form — the reminder mail, the bell, the copyable link and the
    "no indemnity yet" badge. It takes away nothing that READS: a guest who
    still fills the form (old mails, QR cards on site) is ingested, matched and
    shown as confirmed, and the 3-year retention runs on, because a signed
    indemnity on file is a fact about the stay whatever the switch says.

    The one value every gate asks, so the gates cannot disagree."""
    from app.services import instance_values

    return await instance_values.get_flag(session, instance_values.INDEMNITY_ONLINE)
