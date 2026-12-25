"""
iCal feed import for Airbnb/Booking.com listings (scope-sync 2026-07-20:
the operator wants the import built now, not just modeled).

What a feed can and cannot do (researched 2026-07-19, session-5 prompt):
neither platform exposes a real API to individual hosts — the per-listing iCal
export is the only machine channel. It carries date blocks WITHOUT guest
details, and it mixes true reservations ("Reserved") with owner blocks
("Not available" / "CLOSED"), which is why blocked exists as a booking status.
Guest details are typed in later; the CRM person appears then (guest_crm).

Sync is a manual endpoint (POST /properties/{id}/sync-ical) — no scheduler,
consistent with the rest of the project (generate-on-event, lazy policies).

Upsert semantics per (property, source):
- new UID            → new booking (confirmed, or blocked per summary)
- known UID          → dates/summary/status updated; open checklist items
                       re-anchored when dates moved; a cancelled booking the
                       feed lists again is reactivated
- UID gone from feed → cancelled, but only FUTURE stays (check_out >= today):
                       platforms routinely drop past events from the feed, and
                       that must not cancel history
- duplicate capture (manual booking + the same stay arriving via feed) is NOT
  merged — the overlap warning makes it visible, the humans decide.

NEVER point this importer at NightsBridge's iCal export (measured 2026-12-10,
Channel Management → Booking Engine → iCal, one URL per room type). It breaks
the one assumption the upsert rests on: the feed emits ONE VEVENT PER NIGHT
with a FRESH RANDOM UID ON EVERY REQUEST — two pulls two minutes apart shared
not a single UID out of 50. Wired in, each sync would create 50 bookings and
cancel the 50 of the run before, forever. The payload is availability only
(SUMMARY "Booked", DESCRIPTION "No Availability", no guest, no booking number),
and NightsBridge documents it as an outbound one-way channel. Bookings come
from the NightsBridge MAILS instead (services/nightsbridge_mail.py, GS-1), and
a stay somebody types into NightsBridge by hand sends no mail, so it reaches
the ERP only by hand too — accepted as an edge case (the operator, 2026-12-10).
"""
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

import httpx
import icalendar
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.booking import SOURCE_TO_CHANNEL, Booking
from app.models.property import Property
from app.services import booking_checklists, outbound_http, property_finance
from app.utils.workdays import sast_today

logger = logging.getLogger(__name__)

# Case-insensitive markers that make an event an owner/platform block rather
# than a guest reservation (Airbnb: "Airbnb (Not available)", Booking.com:
# "CLOSED - Not available").
BLOCK_MARKERS = ("not available", "closed", "blocked", "unavailable")

FETCH_TIMEOUT_SECONDS = 20.0
#: A booking feed for a few listings is kilobytes; the cap only stops a feed
#: URL pointed somewhere it should not be from streaming without end (F2).
FEED_MAX_BYTES = 10 * 1024 * 1024


@dataclass
class FeedEvent:
    uid: str
    check_in: date
    check_out: date          # exclusive, straight from DTEND
    summary: str


@dataclass
class SyncResult:
    source: str
    created: int = 0
    updated: int = 0
    cancelled: int = 0
    skipped: int = 0         # events without UID or with a broken date range
    errors: list[str] = field(default_factory=list)


def _event_status(summary: str) -> str:
    lowered = summary.lower()
    return "blocked" if any(m in lowered for m in BLOCK_MARKERS) else "confirmed"


def _as_date(value) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def parse_feed(text: str) -> tuple[list[FeedEvent], int]:
    """Parse an iCal feed into flat events. Booking feeds carry no RRULEs, so
    no expansion. Returns (events, skipped_count)."""
    cal = icalendar.Calendar.from_ical(text)
    events: list[FeedEvent] = []
    skipped = 0
    for component in cal.walk("VEVENT"):
        uid = str(component.get("UID") or "").strip()
        start = _as_date(component.decoded("DTSTART", None))
        end = _as_date(component.decoded("DTEND", None))
        if end is None and start is not None:
            end = start + timedelta(days=1)   # DTEND is optional; minimum one night
        if not uid or start is None or end is None or end <= start:
            skipped += 1
            continue
        events.append(FeedEvent(
            uid=uid, check_in=start, check_out=end,
            summary=str(component.get("SUMMARY") or ""),
        ))
    return events, skipped


async def fetch_feed(url: str) -> str:
    """Module-level so tests can monkeypatch the network away.

    The address is a rentals user's to set, so it goes through the SSRF guard
    (F2): public https only, the local network refused, each redirect
    re-checked. A refused or unreachable URL raises `httpx.HTTPError`
    (`outbound_http.UnsafeUrl` is one), which `sync_property` already turns
    into a per-feed error row rather than letting it block the other feed.
    """
    response = await outbound_http.get_public(
        "feeds", url, context="iCal feed",
        timeout=FETCH_TIMEOUT_SECONDS, max_bytes=FEED_MAX_BYTES,
    )
    response.raise_for_status()
    return response.text


async def upsert_feed_events(
    session: AsyncSession, prop: Property, source: str, events: list[FeedEvent],
) -> SyncResult:
    """Reconcile one feed's events with the bookings of (property, source).
    Adds to the session; the caller commits."""
    result = SyncResult(source=source)
    existing = {
        b.ical_uid: b
        for b in (await session.exec(
            select(Booking).where(
                Booking.property_id == prop.id,
                Booking.source == source,
                Booking.ical_uid != None,  # noqa: E711
            )
        )).all()
    }

    seen: set[str] = set()
    for event in events:
        seen.add(event.uid)
        status = _event_status(event.summary)

        booking = existing.get(event.uid)
        if booking is None:
            booking = Booking(
                property_id=prop.id,
                check_in=event.check_in,
                check_out=event.check_out,
                source=source,
                status=status,
                # Business channel is known by construction on import CREATE;
                # feed updates never touch it (the user may refine it by hand).
                channel=SOURCE_TO_CHANNEL.get(source),
                ical_uid=event.uid,
                ical_summary=event.summary,
                created_by_user_id=None,
            )
            session.add(booking)
            await session.flush()
            # GS-1: no checklist is attached automatically any more (the operator’s
            # review round, 2026-10-08); lists are attached by hand.
            result.created += 1
            continue

        dates_moved = (
            booking.check_in != event.check_in or booking.check_out != event.check_out
        )

        if booking.user_modified:
            # The human curated this stay (guest data, real status, channel) —
            # the feed no longer owns its shape. Only date moves still flow
            # through (a platform-side rebooking must stay visible);
            # status/summary are locked to whatever the user set.
            if dates_moved:
                booking.check_in = event.check_in
                booking.check_out = event.check_out
                booking.updated_at = datetime.utcnow()
                session.add(booking)
                await booking_checklists.reanchor_open_items(session, booking)
                result.updated += 1
            continue

        was_status = booking.status
        changed = dates_moved or booking.ical_summary != event.summary or was_status != status

        if not changed:
            continue

        booking.check_in = event.check_in
        booking.check_out = event.check_out
        booking.ical_summary = event.summary
        booking.updated_at = datetime.utcnow()

        if was_status == "cancelled":
            # The feed lists it again — reactivated under its current shape.
            booking.status = status
            booking.cancelled_at = None
            session.add(booking)
        elif was_status != status and status == "blocked":
            booking.status = "blocked"
            session.add(booking)
            await booking_checklists.remove_open_items(session, booking.id)
        elif was_status != status and status == "confirmed":
            booking.status = "confirmed"
            session.add(booking)
        else:
            session.add(booking)
            if dates_moved:
                await booking_checklists.reanchor_open_items(session, booking)
        result.updated += 1

    # Disappeared from the feed → cancelled, future stays only (see docstring).
    # Curated bookings are exempt: platforms rotate UIDs routinely (seen live
    # on Booking.com), and a false auto-cancel of a human-maintained stay is
    # worse than having to cancel a real platform cancellation by hand.
    today = sast_today()
    for uid, booking in existing.items():
        if (uid in seen or booking.status == "cancelled"
                or booking.check_out < today or booking.user_modified):
            continue
        booking.status = "cancelled"
        booking.cancelled_at = datetime.utcnow()
        booking.updated_at = booking.cancelled_at
        session.add(booking)
        await booking_checklists.remove_open_items(session, booking.id)
        await property_finance.remove_auto_entries(session, booking.id)
        result.cancelled += 1

    return result


async def sync_property(session: AsyncSession, prop: Property) -> list[SyncResult]:
    """Fetch + reconcile every configured feed of the property. A failing feed
    is reported in its result, not raised — one broken URL must not block the
    other platform's sync. Adds to the session; the caller commits."""
    results: list[SyncResult] = []
    for source, url in (
        ("ical_airbnb", prop.ical_url_airbnb),
        ("ical_booking", prop.ical_url_booking),
    ):
        if not url:
            continue
        try:
            text = await fetch_feed(url)
            events, skipped = parse_feed(text)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("iCal sync %s property %s failed: %s", source, prop.id, exc)
            results.append(SyncResult(source=source, errors=[str(exc)]))
            continue
        result = await upsert_feed_events(session, prop, source, events)
        result.skipped = skipped
        results.append(result)
    return results
