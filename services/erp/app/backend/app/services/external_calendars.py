"""Subscribed calendars: who sees which, and the fetch behind them.

The server fetches the feed (the address never reaches a browser) and parses it
with `icalendar` + `recurring_ical_events`; v1's hand-written parser did not
expand recurrences, so a weekly meeting showed once.

Two rules everything here follows:

- `visible()` is the ONE statement of who sees a calendar. Every surface (the
  dashboard, the weekly digest, the assistant through the calendar route) asks
  it, so a personal calendar cannot be private in one place and not in another.
- One calendar's failure is that calendar's. Nothing here raises to a caller
  that is drawing several; the failure travels as `CalendarFeed.error`.

The address is a credential: it appears in no log line and no error text. The
messages in `CalendarFetchError` are the only words that leave this module.
"""
import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional

import httpx
import icalendar
import recurring_ical_events
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, or_
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.permissions import Permissions, tenant_scope_or_global
from app.core.secrets import SecretDecryptionError, decrypt_calendar_url
from app.core.timezone import business_tz
from app.models.external_calendar import ExternalCalendar
from app.models.user import User
from app.services import instance_arming, outbound_http, public_host

logger = logging.getLogger(__name__)

ARMING_CHANNEL = "feeds"

CACHE_SECONDS = 300
#: The whole fetch, name lookup and redirects included. The dashboard waits for
#: the slowest calendar, so this is also the longest one broken calendar can
#: hold it up, once per CACHE_SECONDS.
FETCH_SECONDS = 10
MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 3
#: How long the last good copy stands in for a calendar that stopped answering.
STALE_SECONDS = 24 * 3600


class CalendarAddressError(ValueError):
    """An address this server will not fetch. Refused when it is typed in."""


class CalendarFetchError(Exception):
    """The calendar could not be read. `str()` is safe to show and to log."""


@dataclass
class CalendarEvent:
    uid: str
    title: str
    start: datetime | date
    end: Optional[datetime | date]
    all_day: bool
    location: Optional[str]
    url: Optional[str]


@dataclass
class CalendarFeed:
    calendar: ExternalCalendar
    events: list[CalendarEvent] = field(default_factory=list)
    error: Optional[str] = None


# ── Who sees what ────────────────────────────────────────────────────────────

def visible(user: User, perms: Permissions):
    """My own, plus the shared ones of my companies and those for everybody."""
    return or_(
        ExternalCalendar.owner_user_id == user.id,
        and_(
            ExternalCalendar.owner_user_id.is_(None),  # type: ignore[union-attr]
            tenant_scope_or_global(ExternalCalendar, perms),
        ),
    )


async def visible_calendars(
    session: AsyncSession, user: User, perms: Permissions
) -> list[ExternalCalendar]:
    """The switched-on calendars this user sees, shared ones first."""
    return list((await session.exec(
        select(ExternalCalendar)
        .where(visible(user, perms), ExternalCalendar.active == True)  # noqa: E712
        .order_by(
            ExternalCalendar.owner_user_id.is_not(None),  # type: ignore[union-attr]
            ExternalCalendar.name, ExternalCalendar.id,
        )
    )).all())


# ── The address ──────────────────────────────────────────────────────────────

def clean_url(raw: str) -> str:
    """The address to store, or CalendarAddressError.

    Apple and Outlook hand out `webcal://`, which is https under another name.
    """
    value = raw.strip()
    if value.lower().startswith("webcal://"):
        value = "https://" + value[len("webcal://"):]
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, UnicodeError):
        raise CalendarAddressError("That is not a web address.") from None
    if url.scheme != "https" or not url.host:
        raise CalendarAddressError("The calendar address must start with https://.")
    if url.userinfo:
        raise CalendarAddressError("An address with a user name and password in it is not supported.")
    return value


async def check_address(raw: str) -> str:
    """`clean_url`, plus the refusal of an address in the local network.

    The fetch refuses it as well, every time: a name may point elsewhere
    tomorrow. This is the early answer for the person typing.
    """
    value = clean_url(raw)
    url = httpx.URL(value)
    if instance_arming.allow(ARMING_CHANNEL, "a calendar subscription"):
        try:
            await public_host.public_address(url.host, url.port or 443)
        except public_host.HostNotPublic:
            raise CalendarAddressError(
                "This address points into the local network. Only calendars on the internet can be added."
            ) from None
        except public_host.HostNotFound:
            pass  # saved, and the calendar says so itself
    return value


# ── The fetch ────────────────────────────────────────────────────────────────

@dataclass
class _Cached:
    url: str
    checked_at: float
    calendar: Optional[icalendar.Calendar] = None
    read_at: float = 0.0
    error: Optional[str] = None


#: By calendar id. The entry remembers its address, so a replaced address is a
#: miss and never serves the old calendar's events.
_cache: dict[int, _Cached] = {}


def clear_cache(calendar_id: Optional[int] = None) -> None:
    if calendar_id is None:
        _cache.clear()
    else:
        _cache.pop(calendar_id, None)


async def _get(url: httpx.URL) -> bytes:
    for _ in range(MAX_REDIRECTS + 1):
        try:
            clean_url(str(url))
            ip = await public_host.public_address(url.host, url.port or 443)
        except CalendarAddressError:
            raise CalendarFetchError("The calendar's server redirects to an address that is not https.") from None
        except public_host.HostNotFound:
            raise CalendarFetchError("The calendar's server could not be found. Check the address.") from None
        except public_host.HostNotPublic:
            raise CalendarFetchError(
                "This address points into the local network. Only calendars on the internet can be added."
            ) from None
        async with outbound_http.client(
            ARMING_CHANNEL, context="a calendar subscription", timeout=FETCH_SECONDS,
            follow_redirects=False,
            headers={
                "User-Agent": "erp/2.0 (ICS fetcher)",
                "Host": url.netloc.decode("ascii"),
            },
        ) as client:
            # Connects to the address just proven public; the real name goes to
            # TLS, so the certificate is still checked against it.
            async with client.stream(
                "GET", url.copy_with(host=ip), extensions={"sni_hostname": url.host}
            ) as response:
                if response.has_redirect_location:
                    url = url.join(response.headers["location"])
                    continue
                if response.status_code in (401, 403, 404, 410):
                    raise CalendarFetchError(
                        "The calendar's server no longer accepts this address "
                        f"({response.status_code}). Copy it again from the calendar's settings."
                    )
                if response.status_code != 200:
                    raise CalendarFetchError(
                        f"The calendar's server answered with an error ({response.status_code})."
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise CalendarFetchError("This calendar is too large to be read.")
                return bytes(body)
    raise CalendarFetchError("The calendar's server redirects too often.")


def _parse(body: bytes) -> icalendar.Calendar:
    try:
        calendar = icalendar.Calendar.from_ical(body)
    except Exception:
        # Most often the web page of the calendar instead of its iCal address.
        raise CalendarFetchError(
            "There is no calendar at this address. Use the address in iCal format."
        ) from None
    for event in calendar.walk("VEVENT"):
        rules = event.get("RRULE") or []
        for rule in rules if isinstance(rules, list) else [rules]:
            # Expanding "every second" over a year is tens of millions of
            # events, and anybody with an account may add a calendar.
            if {str(f).upper() for f in rule.get("FREQ", [])} & {"SECONDLY", "MINUTELY"}:
                raise CalendarFetchError("This calendar has an event that repeats every minute or second.")
    return calendar


async def fetch(raw_url: str) -> icalendar.Calendar:
    """Read one calendar, uncached. Raises CalendarFetchError, and
    InstanceNotArmed before anything is looked up."""
    instance_arming.require(ARMING_CHANNEL, "a calendar subscription")
    try:
        async with asyncio.timeout(FETCH_SECONDS):
            body = await _get(httpx.URL(raw_url))
    except (TimeoutError, httpx.TimeoutException):
        raise CalendarFetchError("The calendar's server did not answer in time.") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise CalendarFetchError("The calendar's server could not be reached.") from None
    return await run_in_threadpool(_parse, body)


async def _load(calendar_id: int, url_enc: str) -> _Cached:
    """The calendar from the cache or the network. Never raises."""
    try:
        url = decrypt_calendar_url(url_enc)
    except SecretDecryptionError as exc:
        return _Cached(url="", checked_at=0, error=str(exc))
    if not url:
        return _Cached(url="", checked_at=0, error="No address is stored. Enter it again.")

    now = time.time()
    known = _cache.get(calendar_id)
    if known and known.url != url:
        known = None
    if known and now - known.checked_at < CACHE_SECONDS:
        return known

    entry = _Cached(url=url, checked_at=now)
    try:
        entry.calendar = await fetch(url)
        entry.read_at = now
    except instance_arming.InstanceNotArmed:
        # Not cached: arming the channel should show at once.
        return _Cached(url=url, checked_at=0, error="Calendar feeds are not armed on this installation.")
    except CalendarFetchError as exc:
        entry.error = str(exc)
    except Exception as exc:
        # The type only: the text of an unknown error may carry the address.
        logger.error("Calendar %s: unexpected %s", calendar_id, type(exc).__name__)
        entry.error = "The calendar could not be read."
    if entry.error:
        logger.warning("Calendar %s not read: %s", calendar_id, entry.error)
        if known and known.calendar and now - known.read_at < STALE_SECONDS:
            entry.calendar, entry.read_at = known.calendar, known.read_at
    _cache[calendar_id] = entry
    return entry


# ── Events ───────────────────────────────────────────────────────────────────

def _local(value: datetime | date) -> datetime | date:
    """Google writes events in the calendar's own zone, Outlook and others in
    UTC. The screen shows this installation's time. A time without a zone
    ("floating") means the clock on the wall and stays."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        return value.astimezone(business_tz())
    return value


def _day(value: datetime | date) -> date:
    return value.date() if isinstance(value, datetime) else value


def last_day(start: datetime | date, end: Optional[datetime | date]) -> date:
    """The last calendar day an event touches.

    iCal's DTEND is EXCLUSIVE: an all-day event on the 14th ends on the 15th,
    and a timed one ending at midnight does not touch the next day. Until
    CAL-BARS-1 the end was ignored altogether, so a three-day trip appeared on
    its first day only.
    """
    first = _day(start)
    if end is None:
        return first
    if isinstance(end, datetime):
        last = end.date()
        if end.time() == datetime.min.time() and isinstance(start, datetime) and end > start:
            last -= timedelta(days=1)
    else:
        last = end - timedelta(days=1)
    return max(first, last)


def _expand(calendar: icalendar.Calendar, start: date, end: date) -> list[CalendarEvent]:
    # A day wider on both sides, cut again after the conversion: near midnight
    # the day in the event's zone and the day here are not the same.
    found = recurring_ical_events.of(calendar).between(
        start - timedelta(days=1), end + timedelta(days=2)
    )
    events = []
    for e in found:
        begins = _local(e.get("DTSTART").dt)
        ends = _local(e.get("DTEND").dt) if e.get("DTEND") else None
        if _day(begins) > end or last_day(begins, ends) < start:
            continue
        title = str(e.get("SUMMARY", "(untitled)"))
        link = str(e.get("URL") or "")
        events.append(CalendarEvent(
            uid=str(e.get("UID") or f"{begins.isoformat()}-{title}"),
            title=title,
            start=begins,
            end=ends,
            all_day=not isinstance(begins, datetime),
            location=str(e.get("LOCATION")) if e.get("LOCATION") else None,
            url=link if link.lower().startswith(("https://", "http://")) else None,
        ))
    return events


async def _feed(calendar: ExternalCalendar, start: date, end: date) -> CalendarFeed:
    loaded = await _load(calendar.id, calendar.url_enc)  # type: ignore[arg-type]
    feed = CalendarFeed(calendar, error=loaded.error)
    if loaded.calendar is not None:
        try:
            feed.events = await run_in_threadpool(_expand, loaded.calendar, start, end)
        except Exception as exc:
            logger.warning("Calendar %s not expanded: %s", calendar.id, type(exc).__name__)
            feed.error = "Some of this calendar's events could not be read."
    return feed


async def read(calendars: list[ExternalCalendar], start: date, end: date) -> list[CalendarFeed]:
    """The events of [start, end] per calendar, side by side. Never raises."""
    return list(await asyncio.gather(*(_feed(c, start, end) for c in calendars)))


async def check(calendar: ExternalCalendar) -> Optional[str]:
    """Why this calendar cannot be read right now, or None."""
    return (await _load(calendar.id, calendar.url_enc)).error  # type: ignore[arg-type]
