"""Aggregates birthdays, tasks, staff absences, bookings, public holidays,
and subscribed calendars into a single sorted list for the Dashboard
calendar widget. (CRM follow-ups stopped being a source in Session 10 — they
are real tasks now and arrive through the task layer.)
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

import holidays as holidays_lib
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core import regional
from app.core.permissions import Permissions, tenant_scope, tenant_scope_or_global
from app.models.person import Person
from app.models.company import Company
from app.models.booking import Booking
from app.models.checklist import ChecklistItem
from app.models.employee import Employee
from app.models.leave_request import LeaveRequest
from app.models.property import Property
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User
from app.services import external_calendars, property_tree
from app.services.task_links import internal_link
from app.services.task_scheduling import effective_due_date


@dataclass
class CalendarEntry:
    id: str
    type: str  # 'birthday' | 'task' | 'absence' | 'booking' | 'checklist' | 'holiday' | 'external'
    entry_date: date
    time: Optional[str]  # "HH:MM" for timed entries, None for all-day
    title: str
    subtitle: Optional[str] = None
    link: Optional[str] = None
    done: bool = False
    #: A colour token (`property_tree.CALENDAR_COLORS`). Bookings (GS-2) carry
    #: their unit's, so a stay reads like the key the guest holds; external
    #: entries carry their calendar's.
    color: Optional[str] = None
    #: CAL-BARS-1: a multi-day entry is ONE entry with the last day it covers
    #: (inclusive), not one entry per day. The widget draws it as a bar from
    #: `entry_date` to `end_date`. None = a single-day chip. `entry_date` may
    #: lie before the requested window when the span began earlier; the widget
    #: clips it, so "continues from last week" stays visible.
    end_date: Optional[date] = None
    #: The bar starts/ends at mid-day (NightsBridge): a stay begins on the
    #: afternoon of arrival and ends on the morning of departure, so two stays
    #: with a same-day turnover touch instead of overlapping.
    start_half: bool = False
    end_half: bool = False
    #: What a bar belongs to (a unit, an employee), so the widget can keep
    #: consecutive stays of one unit on one line.
    group_key: Optional[str] = None
    #: External entries only: the name of the calendar they come from.
    calendar_name: Optional[str] = None


def _next_birthday_occurrence(birthday: date, window_start: date, window_end: date) -> Optional[date]:
    """Birthdays recur yearly — check both the start- and end-year candidate
    so a window spanning a year boundary (e.g. 20 Dec - 20 Jan) still matches."""
    for year in {window_start.year, window_end.year}:
        try:
            occurrence = birthday.replace(year=year)
        except ValueError:
            occurrence = birthday.replace(year=year, day=28)  # 29 Feb in a non-leap year
        if window_start <= occurrence <= window_end:
            return occurrence
    return None


async def _get_birthdays(session: AsyncSession, perms: Permissions, start: date, end: date) -> list[CalendarEntry]:
    # No ACTIVE-tenant filter: CRM contacts are cross-tenant (decision
    # 2026-07-10, Optimierungsrunde CRM) — birthdays follow the opt-in flag, not
    # the tenant. The companies the caller holds still apply (Session 12).
    result = await session.exec(
        select(Person).where(
            Person.show_birthday_in_calendar == True,  # noqa: E712
            Person.birthday != None,  # noqa: E711
            tenant_scope(Person, perms),
        )
    )
    entries = []
    for p in result.all():
        occurrence = _next_birthday_occurrence(p.birthday, start, end)
        if occurrence:
            entries.append(CalendarEntry(
                id=f"birthday-{p.id}",
                type="birthday",
                entry_date=occurrence,
                time=None,
                title=f"{p.first_name} {p.last_name}'s birthday",
                link=f"/contacts/persons/{p.id}",
            ))
    return entries


async def _get_tasks(session: AsyncSession, user: User, perms: Permissions, start: datetime, end: datetime) -> list[CalendarEntry]:
    # No ACTIVE-tenant filter: tasks are cross-tenant (decision 2026-07-14) —
    # same as birthdays above. Visibility and, since Session 12, the caller's
    # companies still apply.
    # Widened by two days on each side, then narrowed again in Python below: a
    # weekend-shifted task (payroll due Sat the 24th, shown Fri the 23rd) has an
    # effective date the SQL window would otherwise miss at the boundary.
    result = await session.exec(
        select(Task).where(
            Task.completed_at == None,  # noqa: E711
            Task.due_date != None,  # noqa: E711
            Task.due_date >= start - timedelta(days=2),
            Task.due_date <= end + timedelta(days=2),
            (Task.visibility == "company") | (Task.owner_user_id == user.id),
            tenant_scope_or_global(Task, perms),
        )
    )
    entries = []
    for t in result.all():
        due = effective_due_date(t.due_date, t.shift_weekend_to_friday)
        if due < start or due > end:
            continue
        # Surface what the task refers to (the operator’s test-protocol Zeile 1): the
        # linked contact becomes the subtitle, and clicking jumps to it.
        subtitle_parts: list[str] = []
        # SNAG-1 (2026-08-27): this was `"/"` — the dashboard. That default is
        # older than the board having a URL for a single task, so every task in
        # the calendar offered a "View →" that landed on the front page and left
        # the person to find the card again by hand.
        #
        # It is the same class of bug as the invoice-reminder one described just
        # below, which FB3 fixed for its one special case while the GENERAL case
        # kept pointing at the least useful destination in the app.
        link = f"/board?task={t.id}"
        # An in-app link on the task wins over everything below (FB3). FB1's
        # "Send invoice X" reminders carry `/finance/invoices/{id}` here, and
        # this branch did not exist — so the one task whose whole purpose is
        # "open this document and send it" landed on the dashboard instead, the
        # single least useful destination. the operator found it on the first Thursday
        # it fired.
        #
        # First internal link only, and `startswith("/")` is the test: `links`
        # also holds OneDrive URLs, which belong in a new tab and must not be
        # handed to the router as a route.
        #
        # FB8: the test itself moved to `services/task_links` and is shared with
        # the bell and the board. It used to live here alone, which is why the
        # bell went on pointing every task at the dashboard for another week.
        internal = internal_link(t.links)
        if internal:
            link = internal
        if t.contact_id and t.contact_type == "person":
            p = await session.get(Person, t.contact_id)
            if p:
                subtitle_parts.append(f"{p.first_name} {p.last_name}")
                # The contact still becomes the subtitle either way — that is
                # useful context. It only takes the LINK when the task did not
                # name a document of its own.
                if not internal:
                    link = f"/contacts/persons/{p.id}"
        elif t.contact_id and t.contact_type == "company":
            c = await session.get(Company, t.contact_id)
            if c:
                subtitle_parts.append(c.name)
                if not internal:
                    link = f"/contacts/companies/{c.id}"
        if t.visibility == "private":
            subtitle_parts.append("Private")
        if due != t.due_date:
            # Say so, or a payroll reminder appearing on the 23rd looks like a
            # data error to whoever reads the calendar.
            subtitle_parts.append(f"Due {t.due_date.strftime('%a %d %b')}, moved off the weekend")
        entries.append(CalendarEntry(
            id=f"task-{t.id}",
            type="task",
            entry_date=due.date(),
            time=due.strftime("%H:%M") if due.time() else None,
            title=t.title,
            subtitle=" · ".join(subtitle_parts) or None,
            link=link,
        ))
    return entries


# _get_follow_ups was removed in Session 10: follow-ups are real tasks now
# (crm_notes.follow_up_date was migrated into the tasks table), so _get_tasks
# picks them up — with the same contact subtitle + link resolution.


async def _get_absences(session: AsyncSession, perms: Permissions, start: date, end: date) -> list[CalendarEntry]:
    """Who is away, across BOTH companies.

    ⚠ This is a deliberate, NARROW exception to the staff module's strict tenant
    binding (class 4, decision 4a). the operator 2026-07-16: "cross-tenant logik — ist
    wichtig für alle user wenn bei einer firma, egal welcher, mitarbeiter fehlen,
    da wir auch cross-company ressourcen teilen. jeder springt dort ein, wo es
    hilfe braucht." An absence at tenant A is a planning fact for tenant B, so it
    crosses the line — like tasks and the calendar already do.

    The exception ends here. Employee records, banking, documents and contracts
    stay tenant-bound; do not read this as "staff is cross-tenant now".

    The LEAVE TYPE is deliberately omitted: "Sick leave" is health information
    and this widget sits on the home page all day. The planning fact (who is
    away) crosses the company line; the medical one does not. The type is one
    click away in the staff module, where the context is right.
    """
    rows = (await session.exec(
        select(LeaveRequest, Employee)
        .join(Employee, LeaveRequest.employee_id == Employee.id)  # type: ignore[arg-type]
        .where(
            LeaveRequest.status.in_(["approved", "submitted"]),  # type: ignore[attr-defined]
            LeaveRequest.start_date <= end,
            LeaveRequest.end_date >= start,
            tenant_scope(Employee, perms),
        )
    )).all()

    tenant_names: dict[int, str] = {
        t.id: t.display_name for t in (await session.exec(select(Tenant))).all()
    }

    entries: list[CalendarEntry] = []
    for req, emp in rows:
        subtitle_parts = [tenant_names.get(emp.tenant_id, "")]
        if req.status == "submitted":
            subtitle_parts.append("Pending approval")
        subtitle = " · ".join(p for p in subtitle_parts if p)
        # The question this answers is "who is here today", so it has to be
        # visible on every day of the leave. Until CAL-BARS-1 that meant one
        # entry per day; now it is one entry with an end date, drawn as a bar
        # across those days. A one-day leave stays a chip (end_date None).
        entries.append(CalendarEntry(
            id=f"absence-{req.id}",
            type="absence",
            entry_date=req.start_date,
            time=None,
            title=f"{emp.first_name} {emp.last_name}, absent",
            subtitle=subtitle or None,
            link="/staff/absences",
            end_date=req.end_date if req.end_date > req.start_date else None,
            group_key=f"employee-{emp.id}",
        ))
    return entries


async def _get_work_anniversaries(
    session: AsyncSession, perms: Permissions, start: date, end: date
) -> list[CalendarEntry]:
    """"Sindi Mahlangu — 3 years" on the hire-date anniversary (FB4).

    Sits next to the birthday layer and is the same kind of fact: a date worth
    knowing about a colleague before you walk past them. the operator asked for both
    in the same breath.

    Tenant handling follows `_get_absences`, not `_get_birthdays`: the employee
    record is the source, so `tenant_scope(Employee, perms)` applies and the
    company appears in the subtitle. That makes this the fourth documented
    cross-company reading of staff data — and, like the absence layer, it
    carries only the fact that both companies genuinely share (who is here, how
    long they have been), never anything from the file itself.

    The ZEROTH anniversary is excluded by construction: `years >= 1`, because
    "0 years" on someone's start date is not an anniversary, it is their first
    day — and that already has its own onboarding tasks.

    Inactive employees drop out. A leaver's hire date is history, and the
    calendar is a planning surface: nobody needs to be reminded of the third
    anniversary of someone who left in March.
    """
    employees = (await session.exec(
        select(Employee).where(
            Employee.hire_date != None,  # noqa: E711
            Employee.is_active == True,  # noqa: E712
            tenant_scope(Employee, perms),
        )
    )).all()

    tenant_names: dict[int, str] = {
        t.id: t.display_name for t in (await session.exec(select(Tenant))).all()
    }

    entries: list[CalendarEntry] = []
    for emp in employees:
        # Reuses the birthday recurrence helper, including its 29-February rule:
        # someone hired on a leap day gets their anniversary on the 28th in
        # ordinary years, which is the same answer the birthday layer gives.
        occurrence = _next_birthday_occurrence(emp.hire_date, start, end)
        if occurrence is None:
            continue
        years = occurrence.year - emp.hire_date.year
        if years < 1:
            continue
        subtitle = tenant_names.get(emp.tenant_id)
        entries.append(CalendarEntry(
            id=f"work-anniversary-{emp.id}-{occurrence.isoformat()}",
            type="work_anniversary",
            entry_date=occurrence,
            time=None,
            title=f"{emp.first_name} {emp.last_name} — {years} year{'' if years == 1 else 's'}",
            subtitle=subtitle,
            # Straight into the file: the anniversary is also when the leave
            # cycle turns over, so the balance is what you want next.
            link=f"/staff/{emp.id}",
        ))
    return entries


async def _get_bookings(session: AsyncSession, perms: Permissions, start: date, end: date) -> list[CalendarEntry]:
    """Which unit is occupied, across BOTH companies.

    Cross-tenant by design, not by exception: the rentals module follows the
    CRM pattern (scope-sync 2026-07-20 — rentals operate under tenant B while
    costs ran through tenant A, the team maintains them together), so its
    calendar layer inherits that. Entry shows property + guest + company;
    prices, contact details and the ledger stay in the module.

    One entry per STAY (CAL-BARS-1; until then one per night), drawn as a bar
    from mid-day of arrival to mid-day of departure, the way NightsBridge does
    it. check_out stays exclusive for occupancy, so a same-day turnover is two
    half bars meeting on the departure day, never an overlap. That half day is
    also why a stay whose departure falls on the window's first day is still
    returned: its morning is on screen.
    """
    rows = (await session.exec(
        select(Booking, Property)
        .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
        .where(
            Booking.status.in_(["confirmed", "blocked"]),  # type: ignore[attr-defined]
            Booking.check_in <= end,
            Booking.check_out >= start,     # the departure morning is drawn
            tenant_scope(Property, perms),
        )
    )).all()

    tenant_names: dict[int, str] = {
        t.id: t.display_name for t in (await session.exec(select(Tenant))).all()
    }
    source_labels = {"ical_airbnb": "Airbnb", "ical_booking": "Booking.com"}
    # A unit without its own colour takes its building's (GS-2); the buildings
    # are read once here rather than per row.
    parent_ids = {prop.parent_id for _b, prop in rows if prop.parent_id is not None}
    roots: dict[int, Property] = {
        p.id: p for p in (
            await session.exec(select(Property).where(Property.id.in_(parent_ids)))  # type: ignore[union-attr]
        ).all()
    } if parent_ids else {}

    entries: list[CalendarEntry] = []
    for booking, prop in rows:
        # An owner block is not a stay and wears no unit colour: it falls back
        # to the neutral booking style, as on the rentals occupancy calendar.
        color = (
            None if booking.status == "blocked"
            else property_tree.calendar_color(prop, roots.get(prop.parent_id) if prop.parent_id else None)
        )
        if booking.status == "blocked":
            title = f"{prop.name}, blocked"
        else:
            title = f"{prop.name}, {booking.guest_name or 'booked'}"
        # Straight to the stay's own checklist (the operator 2026-07-25): the bare
        # /rentals landing cost three more clicks to reach the thing the entry
        # is actually about. The booking page renders its checklist inline, so
        # an anchor is enough — no new route. Owner blocks have no checklist
        # section at all, so they get the plain booking link.
        booking_link = f"/rentals/bookings/{booking.id}"
        if booking.status != "blocked":
            booking_link += "#checklist"
        subtitle_parts = [
            tenant_names.get(prop.tenant_id, ""),
            source_labels.get(booking.source, ""),
        ]
        entries.append(CalendarEntry(
            id=f"booking-{booking.id}",
            type="booking",
            entry_date=booking.check_in,
            time=None,
            title=title,
            subtitle=" · ".join(p for p in subtitle_parts if p) or None,
            link=booking_link,
            color=color,
            end_date=booking.check_out,
            start_half=True,
            end_half=True,
            group_key=f"property-{prop.id}",
        ))
    return entries


async def _get_checklist_rounds(
    session: AsyncSession, perms: Permissions, start: date, end: date
) -> list[CalendarEntry]:
    """Open STANDALONE checklist items with a due date (maintenance rounds,
    amenities checks) — one entry per (property, list, day), linking straight
    into the property's checklist tab (the operator’s test round #26). Booking-bound
    items stay out: their booking already renders as its own layer.
    Cross-tenant like the whole rentals module."""
    rows = (await session.exec(
        select(ChecklistItem, Property)
        .join(Property, ChecklistItem.property_id == Property.id)  # type: ignore[arg-type]
        .where(
            ChecklistItem.booking_id == None,  # noqa: E711
            ChecklistItem.completed_at == None,  # noqa: E711
            ChecklistItem.due_date != None,  # noqa: E711
            ChecklistItem.due_date >= start,
            ChecklistItem.due_date <= end,
            tenant_scope(Property, perms),
        )
    )).all()

    grouped: dict[tuple[int, str, date], dict] = {}
    for item, prop in rows:
        key = (prop.id, item.group_name or "General", item.due_date)
        entry = grouped.setdefault(key, {"prop": prop, "count": 0})
        entry["count"] += 1

    entries: list[CalendarEntry] = []
    for (prop_id, group, due), data in grouped.items():
        count = data["count"]
        entries.append(CalendarEntry(
            id=f"checklist-{prop_id}-{group}-{due.isoformat()}",
            type="checklist",
            entry_date=due,
            time=None,
            title=f"{data['prop'].name} — {group}",
            subtitle=f"{count} open item{'s' if count != 1 else ''}",
            link=f"/rentals/{prop_id}?tab=checklist",
        ))
    return entries


def _get_holidays(start: date, end: date) -> list[CalendarEntry]:
    """The installation's public holidays (NI-2 b2): country and optional
    region from `core/regional`, nothing when none is chosen. Until b2 this was
    South Africa on every installation, which is how a Swiss one showed
    Heritage Day. Leave counting does NOT read this (`utils/workdays.py`)."""
    reg = regional.current()
    if not reg.holiday_country:
        return []
    kwargs = {"years": list(range(start.year, end.year + 1))}
    if reg.holiday_region:
        kwargs["subdiv"] = reg.holiday_region
    try:
        calendar = holidays_lib.country_holidays(reg.holiday_country, **kwargs)
        # English names where the country's default is another language: the
        # UI is English (CLAUDE.md §3). A country already in English keeps its
        # default untouched — ZA's names must read exactly as before.
        default = calendar.default_language or ""
        if default and not default.startswith("en"):
            english = next((l for l in calendar.supported_languages if l.startswith("en")), None)
            if english:
                calendar = holidays_lib.country_holidays(
                    reg.holiday_country, language=english, **kwargs
                )
    except NotImplementedError:
        # A stored country the installed package no longer knows: no layer
        # rather than a calendar that fails to load.
        return []
    entries = []
    for d, name in sorted(calendar.items()):
        if start <= d <= end:
            entries.append(CalendarEntry(
                id=f"holiday-{d.isoformat()}",
                type="holiday",
                entry_date=d,
                time=None,
                title=name,
            ))
    return entries


def _external_entries(feed: external_calendars.CalendarFeed) -> list[CalendarEntry]:
    entries = []
    for e in feed.events:
        entry_date = e.start.date() if isinstance(e.start, datetime) else e.start
        last_day = external_calendars.last_day(e.start, e.end)
        entries.append(CalendarEntry(
            # The calendar is part of the id: one meeting can sit in two of them.
            id=f"external-{feed.calendar.id}-{e.uid}-{e.start.isoformat()}",
            type="external",
            entry_date=entry_date,
            time=None if e.all_day else e.start.strftime("%H:%M"),
            title=e.title,
            subtitle=e.location,
            link=e.url,
            color=feed.calendar.color,
            calendar_name=feed.calendar.name,
            end_date=last_day if last_day > entry_date else None,
        ))
    return entries


async def get_aggregated_calendar(
    session: AsyncSession, user: User, perms: Permissions, start: date, end: date
) -> tuple[list[CalendarEntry], list[external_calendars.CalendarFeed]]:
    """Returns (sorted entries, the subscribed calendars behind them).

    Session 12: the calendar reads from six modules, so it is the most obvious
    way for module rights to be bypassed — a POS operator with the dashboard
    would otherwise see every absence and every booking. Each LAYER is therefore
    gated on the module it draws from, and every layer additionally respects the
    companies the caller holds. Public holidays are the one unconditional layer:
    they are public information and carry no company data.
    """
    start_dt = datetime.combine(start, datetime.min.time())
    end_dt = datetime.combine(end, datetime.max.time())

    birthdays = (
        await _get_birthdays(session, perms, start, end) if perms.has("contacts") else []
    )
    tasks = await _get_tasks(session, user, perms, start_dt, end_dt)
    absences = (
        await _get_absences(session, perms, start, end) if perms.has("staff") else []
    )
    # Same gate as the absences, because it reads the same table (FB4).
    work_anniversaries = (
        await _get_work_anniversaries(session, perms, start, end)
        if perms.has("staff")
        else []
    )
    bookings = (
        await _get_bookings(session, perms, start, end) if perms.has("rentals") else []
    )
    checklist_rounds = (
        await _get_checklist_rounds(session, perms, start, end)
        if perms.has("rentals")
        else []
    )
    public_holidays = _get_holidays(start, end)
    feeds = await external_calendars.read(
        await external_calendars.visible_calendars(session, user, perms), start, end
    )
    external = [entry for feed in feeds for entry in _external_entries(feed)]

    all_entries = (birthdays + tasks + absences + work_anniversaries + bookings
                   + checklist_rounds + public_holidays + external)
    all_entries.sort(key=lambda e: (e.entry_date, e.time or "00:00"))
    return all_entries, feeds
