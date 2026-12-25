"""The one timezone this business runs on.

the operator’s extra round (2026-07-29): "zeitstempel auf den receipts: es sind zwei
stunden zurück (utc?)". It was, and not only on receipts — the cause sits under
every timestamp in the app:

  - the database stores naive UTC (`datetime.utcnow()`, ~140 call sites),
  - FastAPI serialises a naive datetime WITHOUT a zone suffix, and
  - `new Date("2026-07-29T12:00:00")` in a browser reads that as LOCAL time.

So a receipt printed at 14:05 in the town was stored as 12:05 UTC and shown
back as "12:05". The server-rendered PDF had its own version of the same bug:
`strftime` on the naive value printed UTC, and `datetime.now()` printed the
container clock, which is UTC too.

The decision (scope-sync, 2026-07-29) is a FIXED business timezone rather than
the viewer's: a till receipt says when it was printed at the till. Read from
Switzerland it must still say 14:05, because that is what the guest is holding.

Storage does not change. UTC in the database is correct and stays; this module
is about the boundary where a stored instant becomes something a person reads.

Since NI-2 b2 (2026-09-26) WHICH zone is the installation's choice, not the
code's: `core/regional.py` holds it (the bot: Africa/Johannesburg, written by
migration). `business_tz()` is therefore a function, read on every call — a
module constant would freeze whatever zone was current at import time.
"""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.core import regional


def business_tz() -> ZoneInfo:
    """The installation's time zone, as of now."""
    return regional.current().tz


def to_business(value: datetime) -> datetime:
    """A stored instant as it should be read on screen or on paper.

    A naive value is assumed to be UTC, because that is what every writer in
    this codebase produces. An aware value is converted honestly.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(business_tz())


def business_now() -> datetime:
    """Now, in business time — for "generated at" stamps on documents."""
    return datetime.now(business_tz())


def business_today() -> date:
    """Today at the till, not today in the container.

    `date.today()` inside these containers is the UTC date, so between midnight
    and 02:00 in the town it is still yesterday. That is two hours a night in
    which a day-end would open the wrong day and a receipt number would continue
    yesterday's series.
    """
    return business_now().date()


def business_date(value: datetime) -> date:
    """Which business day a stored instant belongs to."""
    return to_business(value).date()


def business_day_bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """Half-open [start, end) in NAIVE UTC for a range of business days.

    The Sale.sold_at column is naive UTC, so a query for "28 July" has to ask
    for 22:00 on the 27th up to 22:00 on the 28th. Comparing against local
    midnight instead — which is what this code did until 2026-07-29 — files the
    first two hours of every business day under the day before.
    """
    start = datetime.combine(first, time.min, tzinfo=business_tz())
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=business_tz())
    return (
        start.astimezone(timezone.utc).replace(tzinfo=None),
        end.astimezone(timezone.utc).replace(tzinfo=None),
    )
