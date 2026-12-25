"""The notification feed (Session 23-A, D150-D152).

**Derived, not stored.** There is no `notifications` table and no module writes
into one. When the bell is opened the feed asks the four sources what is true
right now: which of my tasks are due, which stays arrive this week, which
invoices are overdue or waiting to be reviewed, who is waiting on an approval.

That was the operator’s scope-sync choice (2026-08-01) and it is the same movement as
D80 (derive `paid` instead of stamping it) and D135 (derive "done" from
`completed_at`): a stored notification row is a claim that can go stale, and a
list of stale claims is worse than no list. Finish a task and it leaves the bell
by itself; nothing has to remember to delete a row.

The price is stated plainly because it is real: **there is no history.** "Read"
is one timestamp per account (`users.notifications_seen_at`), not a flag per
item, so an item cannot be dismissed individually and a thing that stops being
true simply disappears. For the four sources here that is the honest shape —
every one of them is a STATE ("is due", "is overdue", "is waiting"), not an
event. A genuine event (a guest mail that failed to send, an aborted KB scan)
would need rows, and that is a deliberate later decision rather than something
to smuggle in by making this table-shaped now.

TWO RULES THIS FILE MUST KEEP
-----------------------------
1. **Every source hangs off its own backing module**, and a source the caller
   may not see comes back `available=False` — never an empty list. The Session
   12 rule for aggregation surfaces, and the same reasoning as the the bot
   bridge: "you may not see this" and "there is nothing" must not look alike,
   or the reader confidently concludes their week is clear.
2. **`since` is when the item BECAME TRUE**, in naive UTC so it compares
   directly against `notifications_seen_at`. A task due today became true at
   midnight (business time) on its due date; an overdue one became overdue at
   midnight the day AFTER; a stay enters the window seven days before arrival;
   a scanned draft became true when it was created. Get this wrong and the
   unread count either never clears or never fills.
"""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Final, Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.instance import module_enabled
from app.core.permissions import Permissions, tenant_scope, tenant_scope_or_global
from app.core.timezone import business_today, business_tz
from app.models.agent_suggestion import AgentSuggestion
from app.models.booking import Booking
from app.models.booking_payment import BookingPayLink
from app.models.company import Company
from app.models.employee import Employee
from app.models.guest_message import GuestMessageSend
from app.models.person import Person
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.leave_request import LeaveRequest
from app.models.property import Property
from app.models.staff_inbox import StaffInboxItem
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User
from app.services import indemnity, instance_values
from app.services.invoice_recipients import recipient_names
from app.services.payments import PAID, paid_by_invoice, payment_state
from app.services.task_links import task_url
from app.services.task_scheduling import effective_due_date

ZERO: Final = Decimal("0.00")

#: How far ahead the booking source looks. Seven days is the operator’s wording
#: ("Anreise/Abreise die nächsten 7 Tage") and matches the bridge briefing.
BOOKING_WINDOW_DAYS: Final = 7

#: source key -> (label, backing module). The module is what decides
#: `available`; it is never a second rights model of its own.
SOURCES: Final[dict[str, tuple[str, str]]] = {
    "tasks": ("Tasks", "dashboard"),
    "bookings": ("Bookings", "rentals"),
    "finance": ("Finance", "finance"),
    "staff_inbox": ("Staff inbox", "staff"),
    # Session 27. A pending suggestion is a STATE ("is waiting for you"), not an
    # event, which is the only shape this bell can carry honestly — it has no
    # history and no per-item dismissal (see the module docstring). Accept or
    # dismiss the suggestion and the line leaves by itself, exactly like a
    # completed task. Backing module `contacts`, because accepting one writes a
    # CRM note and an account without Contacts must not be shown its text.
    "suggestions": ("Suggestions", "contacts"),
    # NL-WEB-1. A website sign-up the ERP could not read, and a bounce of one of
    # our mailings while its subscriber is still active — the same cases the
    # needs-you mail announces (services/attention.py), so the two agree.
    "newsletter": ("Newsletter", "marketing"),
    # UPD-1 feedback round (the operator 2026-11-01: "als admin hätte ich die glocke
    # gerne bei verfügbaren updates"). NOT a module: see ADMIN_SOURCES below.
    "updates": ("System updates", "instance"),
}

#: Sources gated on the admin ROLE instead of a module key. `instance` above is
#: a label for the Settings area, not an entry in MODULES, and `perms.has()` is
#: never asked about it — `source_allowed()` is. Such a source is not OFFERED to
#: anyone else at all, neither in the bell nor in its settings: "not available"
#: would invite asking for a module that does not exist.
ADMIN_SOURCES: Final[frozenset[str]] = frozenset({"updates"})


def source_offered(key: str, user: User) -> bool:
    """Whether this account is shown the source at all (bell and settings).

    A module this INSTALLATION has switched off (NI-2 b) is not offered either:
    "you do not have this module" invites asking an admin for something that
    does not exist here. Seen in the BOT-1a run-through on an instance without
    Rentals, where Settings -> Profile listed "Bookings" (2026-11-23).
    """
    if key in ADMIN_SOURCES:
        return user.role == "admin"
    return module_enabled(SOURCES[key][1])


def source_allowed(key: str, user: User, perms: Permissions) -> bool:
    """Whether the source may be built for this account — the ONE rights check."""
    if key in ADMIN_SOURCES:
        return user.role == "admin"
    return perms.has(SOURCES[key][1])

#: (Removed in FB9-1.) There used to be a `DEFAULT_SOURCES` here, meaning "what
#: a user sees before they ever open the settings". It has no counterpart in the
#: new storage: every source is on unless it is in the off-set, so the default
#: is not a list somebody has to keep in step with `SOURCES` — it IS `SOURCES`.
#: A constant that can only ever equal another constant is a second copy waiting
#: to disagree.

#: Mail and Streams are deliberately absent (the operator 2026-08-01): both already
#: badge in the sidebar, and his rule was that what the menu announces must not
#: be announced twice. Adding either here is a decision, not an oversight.
EXCLUDED_BY_DESIGN: Final[frozenset[str]] = frozenset({"mail", "collaboration"})

DIGEST_CHOICES: Final[tuple[str, ...]] = ("off", "weekly_monday")


@dataclass(frozen=True)
class NotificationItem:
    """One line in the bell. `key` is stable across reads of the same fact, so
    the frontend can use it for React keys without an id from a table."""

    key: str
    source: str
    title: str
    detail: Optional[str]
    #: Frontend route this line points at. Every item is actionable; a
    #: notification you cannot follow is a worry with no next step.
    url: str
    #: The instant this became true, NAIVE UTC (see the module docstring).
    since: datetime
    #: "warn" for anything already late, "info" otherwise. Two levels, because
    #: a third would need a rule for when to use it.
    severity: str
    tenant_id: Optional[int]
    tenant_name: Optional[str]


@dataclass(frozen=True)
class SourceFeed:
    key: str
    label: str
    module: str
    available: bool
    items: list[NotificationItem]
    #: How many there are in total. Equal to `len(items)` until the list is
    #: capped for display — see `capped()`.
    total: int = 0


#: Most items one source contributes to the bell or the digest.
#:
#: Found by opening the real dev dashboard: eleven overdue supplier invoices
#: pushed everything else out of the panel, and a list nobody scrolls to the
#: bottom of is a list nobody reads. Five is enough to show a pattern and short
#: enough that the next source is still on screen.
#:
#: The cap is on DISPLAY only. `total` keeps the real number, the unread count
#: is computed before truncation, and the panel says "5 of 11" — a silent
#: truncation would read as "that is all there is", which is the failure mode
#: the house rule about capped lists exists to prevent.
MAX_ITEMS_PER_SOURCE: Final = 5


def capped(feeds: list[SourceFeed], limit: int = MAX_ITEMS_PER_SOURCE) -> list[SourceFeed]:
    """The same feeds with each source's list shortened, `total` preserved.

    Warnings first, then oldest first by `since` (GS-2, the operator 2026-10-10:
    "Warnungen zuoberst"). Oldest-first alone kept what had waited longest —
    right against "newest first", which would bury a three-week-old overdue
    invoice under today's arrivals — but it let five ARRIVALS of the coming
    week push a fresh warning ("Bitcoin link expired, unpaid", "No indemnity
    yet") behind "… more". A warning is something to act on; an arrival is
    something to know. Within each group the order is unchanged.
    """
    return [
        SourceFeed(
            key=feed.key,
            label=feed.label,
            module=feed.module,
            available=feed.available,
            items=sorted(feed.items, key=lambda i: (i.severity != "warn", i.since))[:limit],
            total=feed.total,
        )
        for feed in feeds
    ]


def _start_of_business_day(day: date) -> datetime:
    """Midnight of `day` in the town, as naive UTC.

    Naive UTC because that is what every stored timestamp in this codebase is
    (`datetime.utcnow()`, see app/core/timezone.py) and `notifications_seen_at`
    has to compare against both stored timestamps and these derived ones.
    """
    local = datetime.combine(day, time.min, tzinfo=business_tz())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def enabled_sources(user: User) -> tuple[str, ...]:
    """Every registered source except the ones this account switched OFF.

    **Read the direction, it was reversed in FB9-1 (2026-08-10) and the reversal
    is the whole point.** Until then the column stored what was SELECTED, and a
    source added later therefore arrived silently off for anyone who had ever
    configured their bell — while arriving on for everyone who never had. That
    is exactly backwards: the attentive user was the one who missed it. It is
    also invisible from the inside, because a bell that stays quiet looks like a
    week with nothing in it. Session 27's `suggestions` source hit precisely
    this, and the play-through round spent half an hour hunting a bug that did
    not exist.

    Deriving the ON set by subtraction makes every FUTURE source on by default
    for everyone, with no migration to remember. That immunity is the reason
    this costs a column rename rather than a one-line backfill.

    Unknown keys in the stored set are ignored rather than raising — the same
    forward/backward tolerance `nav_order` and the dashboard widget config have.
    A source REMOVED in a later session leaves a dead key behind, and a dead key
    in the off-set means nothing at all, which is the harmless direction.

    NULL and `[]` both mean "nothing switched off". NULL only appears on rows
    written before the migration; it is handled anyway, because a default that
    relies on nobody ever inserting a NULL is not a default.
    """
    muted = set(user.notification_sources_off or ())
    return tuple(key for key in SOURCES if key not in muted)


async def _tenant_names(session: AsyncSession, perms: Permissions) -> dict[int, str]:
    if not perms.tenant_ids:
        return {}
    rows = (
        await session.exec(select(Tenant).where(Tenant.id.in_(perms.tenant_ids)))  # type: ignore[attr-defined]
    ).all()
    return {t.id: t.display_name or t.name for t in rows}


async def _task_items(
    session: AsyncSession, user: User, perms: Permissions, today: date, names: dict[int, str]
) -> list[NotificationItem]:
    """Open tasks that are due today or already late.

    **D158 (23-B): company tasks count, not only my own.** 23-A shipped this as
    `owner == me`, and the operator’s answer to a20 in the play-through round was that
    the bell should carry the shared ones too. That is also the only reading
    under which the bell agrees with the task list on the same screen — the list
    has always shown `visibility == "company" OR owner == me` (tasks.py), so a
    bell filtered more narrowly reported a quieter week than the dashboard
    underneath it.

    Private tasks stay private. The predicate is the list's, character for
    character, which is the point: two different answers to "which tasks does
    this user have" is how one of them ends up wrong.

    `tenant_scope_or_global` rather than `tenant_scope`: since D138 a task may
    belong to no company, and the plain scope would drop exactly those — `IN` is
    never true for NULL — including ones this user just created themselves.
    """
    rows = (
        await session.exec(
            select(Task).where(
                (Task.visibility == "company") | (Task.owner_user_id == user.id),
                Task.completed_at == None,  # noqa: E711
                tenant_scope_or_global(Task, perms),
            )
        )
    ).all()

    # Whose task it is, for the ones that are not the reader's. A shared task in
    # a personal bell without a name is a line nobody can place — and worse, it
    # reads as an accusation ("overdue") aimed at whoever is looking. One query
    # for the owners actually present, not one per row.
    other_owner_ids = {t.owner_user_id for t in rows if t.owner_user_id != user.id}
    owner_names: dict[int, str] = {}
    if other_owner_ids:
        owner_names = {
            u.id: u.name
            for u in (await session.exec(select(User).where(User.id.in_(other_owner_ids)))).all()
        }

    items: list[NotificationItem] = []
    for task in rows:
        # The weekend shift (D50) is applied here rather than by the reader, for
        # the same reason the bridge applies it: a rule re-derived in two places
        # is a rule that will disagree with itself.
        effective = effective_due_date(task.due_date, task.shift_weekend_to_friday)
        if effective is None:
            continue  # undated tasks are never "due"
        due_on = effective.date()
        if due_on > today:
            continue
        overdue = due_on < today
        items.append(
            NotificationItem(
                key=f"task:{task.id}:{due_on.isoformat()}",
                source="tasks",
                title=task.title,
                detail=(
                    (f"Overdue since {due_on.isoformat()}" if overdue else "Due today")
                    + (
                        f" · {owner_names[task.owner_user_id]}"
                        if task.owner_user_id in owner_names
                        else ""
                    )
                ),
                # FB8: was hard-coded `"/"`, which is the dashboard — the same
                # bug FB3 fixed in the calendar, still open here. Every "Send
                # invoice X" reminder in the bell pointed at the one page that
                # cannot help you send it. Now the shared rule decides
                # (`services/task_links`), so the bell, the calendar and the
                # board give the same answer instead of three.
                url=task_url(task),
                # Overdue became true at midnight the day AFTER the due date;
                # due-today at midnight this morning.
                since=_start_of_business_day(due_on + timedelta(days=1) if overdue else due_on),
                severity="warn" if overdue else "info",
                tenant_id=task.tenant_id,
                tenant_name=names.get(task.tenant_id) if task.tenant_id else None,
            )
        )
    items.sort(key=lambda i: i.since)
    return items


async def _booking_items(
    session: AsyncSession, perms: Permissions, today: date, names: dict[int, str]
) -> list[NotificationItem]:
    """Arrivals and departures inside the window.

    One item per MOVEMENT, not per stay: an arrival and a departure are two
    different things somebody has to do, and a stay that starts and ends inside
    the same week produces both.
    """
    window_end = today + timedelta(days=BOOKING_WINDOW_DAYS)
    rows = (
        await session.exec(
            select(Booking, Property)
            .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
            .where(
                tenant_scope(Property, perms),
                Booking.status == "confirmed",
                Booking.check_out >= today,
                Booking.check_in <= window_end,
            )
        )
    ).all()

    items: list[NotificationItem] = []
    for booking, prop in rows:
        guest = booking.guest_name or "Guest"
        for moment, label in ((booking.check_in, "arrives"), (booking.check_out, "departs")):
            if not today <= moment <= window_end:
                continue
            when = "today" if moment == today else moment.isoformat()
            items.append(
                NotificationItem(
                    key=f"booking:{booking.id}:{label}",
                    source="bookings",
                    title=f"{guest} {label} {when}",
                    detail=prop.name,
                    url=f"/rentals/bookings/{booking.id}",
                    # It entered the window a week before the movement. Anything
                    # else would make every future stay unread again each day.
                    since=_start_of_business_day(moment - timedelta(days=BOOKING_WINDOW_DAYS)),
                    severity="info",
                    tenant_id=prop.tenant_id,
                    tenant_name=names.get(prop.tenant_id),
                )
            )

    # GS-1: a STATE like the rest ("arrives in ≤ 3 days and no indemnity is on
    # file"), so it leaves the bell by itself the moment the guest's form is
    # matched. Deliberately NOT preceded by an ingest pass: the feed reads and
    # never writes (rule 3 in tests/test_notifications.py). Submissions are
    # read by the hourly guest-automation run and whenever the review list or
    # the booking is opened, so a form can sit unread here for up to an hour.
    # GS-IND-OFF: with the online indemnity off the paper form is signed at
    # check-in, so a missing online one is no warning: nothing is asked.
    due_from = today
    due_to = today + timedelta(days=indemnity.REMINDER_DAYS_BEFORE)
    upcoming = [
        (b, p) for b, p in rows if b.check_in and due_from <= b.check_in <= due_to
    ] if await indemnity.online(session) else []
    confirmed = await indemnity.confirmed_for_bookings(session, [b.id for b, _ in upcoming])
    for booking, prop in upcoming:
        if booking.id in confirmed:
            continue
        guest = booking.guest_name or "Guest"
        when = "today" if booking.check_in == today else booking.check_in.isoformat()
        items.append(
            NotificationItem(
                key=f"booking:{booking.id}:indemnity",
                source="bookings",
                title=f"No indemnity yet: {guest} arrives {when}",
                detail=f"{prop.name}. Send the reminder from the booking.",
                url=f"/rentals/bookings/{booking.id}",
                since=_start_of_business_day(
                    booking.check_in - timedelta(days=indemnity.REMINDER_DAYS_BEFORE)
                ),
                severity="warn",
                tenant_id=prop.tenant_id,
                tenant_name=names.get(prop.tenant_id),
            )
        )

    # RENT-FIN-3 (E5): the bed question on a unit whose bed can be split, for
    # a guest the ERP cannot mail (Airbnb gives no address). A STATE: inside
    # the mail's window, until the text is marked as sent by hand (or mailed,
    # once an address is entered). The window lies inside `rows` above: it
    # opens at most 7 days before arrival.
    from app.services import guest_automation, guest_crm

    beds_rows = [
        (b, p) for b, p in rows
        if guest_automation.beds_mail_applies(b, p)
        and not (b.guest_email and guest_crm.looks_like_email(b.guest_email))
    ]
    beds_sent = set((await session.exec(
        select(GuestMessageSend.booking_id).where(
            GuestMessageSend.booking_id.in_([b.id for b, _ in beds_rows] or [0]),  # type: ignore[attr-defined]
            GuestMessageSend.touchpoint == guest_automation.BEDS_TOUCHPOINT,
            GuestMessageSend.status.in_(["sent", "skipped"]),  # type: ignore[attr-defined]
        )
    )).all()) if beds_rows else set()
    for booking, prop in beds_rows:
        window = guest_automation.beds_window(booking)
        if window is None or booking.id in beds_sent or not window.due <= today <= window.last_valid:
            continue
        guest = booking.guest_name or "Guest"
        items.append(
            NotificationItem(
                key=f"booking:{booking.id}:beds",
                source="bookings",
                title=f"Ask about the beds: {guest}, arrives {booking.check_in.isoformat()}",
                detail=(
                    f"{prop.name}. No guest email: copy the text on the booking into the "
                    "chat, then mark it as sent. Note the answer under Bed setup."
                ),
                url=f"/rentals/bookings/{booking.id}",
                since=_start_of_business_day(window.due),
                severity="warn",
                tenant_id=prop.tenant_id,
                tenant_name=names.get(prop.tenant_id),
            )
        )

    # GS-2: a Bitcoin link that ran out before arrival with money still open.
    # A STATE as well: it leaves the bell when the stay is cancelled, a new
    # link is made, or the money arrives. Nothing is cancelled automatically
    # (D32), the bell is the whole automation. Not limited to the arrival
    # window above: a link made for a stay two months out runs out long before.
    from app.services import booking_bitcoin

    linked = (
        await session.exec(
            select(Booking, Property)
            .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
            .where(
                tenant_scope(Property, perms),
                Booking.status == "confirmed",
                Booking.check_in >= today,
                Booking.id.in_(  # type: ignore[union-attr]
                    select(BookingPayLink.booking_id).where(BookingPayLink.revoked_at.is_(None))  # type: ignore[union-attr]
                ),
            )
        )
    ).all()
    for expired in await booking_bitcoin.expired_unpaid(session, list(linked), today):
        booking, prop = expired.booking, expired.prop
        guest = booking.guest_name or "Guest"
        items.append(
            NotificationItem(
                key=f"booking:{booking.id}:bitcoin_expired",
                source="bookings",
                title=f"Bitcoin link expired, unpaid: {guest}",
                detail=(
                    f"{prop.name}, arrives {booking.check_in.isoformat()}. "
                    "Cancel the booking to free the calendar, or make a new link."
                ),
                url=f"/rentals/bookings/{booking.id}",
                since=_start_of_business_day(expired.last_day + timedelta(days=1)),
                severity="warn",
                tenant_id=prop.tenant_id,
                tenant_name=names.get(prop.tenant_id),
            )
        )
    # RENT-MAIL-1: what needs a human, read from the same function that mails
    # it, so the bell and the mail cannot disagree. A STATE: it leaves the
    # bell when it is settled on its own screen. Mailboxes stay out — mail is
    # excluded from the bell by design (EXCLUDED_BY_DESIGN); they are mailed.
    from app.services import attention

    allowed = perms.tenant_ids
    for case in await attention.open_cases(
        session, kinds=("booking_import", "guest_send", "balance_reminder"), today=today,
    ):
        if case.tenant_id not in allowed:
            continue
        items.append(
            NotificationItem(
                key=f"attention:{case.key}",
                source="bookings",
                title=case.title,
                detail=case.detail,
                url=case.path,
                since=case.since,
                severity="warn",
                tenant_id=case.tenant_id,
                tenant_name=names.get(case.tenant_id),
            )
        )
    items.sort(key=lambda i: i.since)
    return items


async def _finance_items(
    session: AsyncSession, perms: Permissions, today: date, names: dict[int, str]
) -> list[NotificationItem]:
    """Overdue money in BOTH directions, plus what the intake dropped in.

    The overdue test goes through the DERIVED payment state (D80), never through
    `invoice.status`: a stored status can say "overdue" while the money has
    arrived, and the whole point of D80 was that nothing re-decides that
    question for itself. Unlike the list endpoints this one does not flip the
    stored status — reading the bell must not write to the database.
    """
    items: list[NotificationItem] = []

    invoices = (
        await session.exec(
            select(Invoice).where(
                tenant_scope(Invoice, perms),
                Invoice.due_date < today,
                Invoice.status.in_(("sent", "reminded", "overdue")),  # type: ignore[attr-defined]
                Invoice.superseded_by_id == None,  # noqa: E711
            )
        )
    ).all()
    paid_map = await paid_by_invoice(session, [inv.id for inv in invoices])
    # The Bill-To is a live link (decision 2026-07-01), so the name has to be
    # resolved rather than read off the invoice.
    names_by_invoice = await recipient_names(session, invoices)
    for inv in invoices:
        if payment_state(inv.total_amount, paid_map.get(inv.id, ZERO)) == PAID:
            continue
        items.append(
            NotificationItem(
                key=f"invoice:{inv.id}",
                source="finance",
                title=f"{inv.invoice_number} is overdue",
                detail=f"{names_by_invoice.get(inv.id, '')} · due {inv.due_date.isoformat()}",
                url=f"/finance/invoices/{inv.id}",
                since=_start_of_business_day(inv.due_date + timedelta(days=1)),
                severity="warn",
                tenant_id=inv.tenant_id,
                tenant_name=names.get(inv.tenant_id),
            )
        )

    # Money WE owe and are late with. Found while checking the bell against a
    # real dashboard: the first cut only covered outgoing invoices, so two
    # overdue supplier invoices sat on the Outstanding tile and nowhere in the
    # notifications. If anything this is the more actionable direction — a late
    # payable is somebody waiting on us.
    payables = (
        await session.exec(
            select(IncomingInvoice).where(
                tenant_scope(IncomingInvoice, perms),
                IncomingInvoice.due_date < today,
                IncomingInvoice.status.in_(("draft", "approved")),  # type: ignore[attr-defined]
            )
        )
    ).all()
    payable_paid = await paid_by_invoice(
        session, [doc.id for doc in payables], incoming=True
    )
    for doc in payables:
        if payment_state(doc.amount, payable_paid.get(doc.id, ZERO)) == PAID:
            continue
        items.append(
            NotificationItem(
                key=f"payable:{doc.id}",
                source="finance",
                title=f"{doc.counterparty_name} is overdue",
                detail=f"To pay · due {doc.due_date.isoformat()}",
                url=f"/finance/incoming/{doc.id}",
                since=_start_of_business_day(doc.due_date + timedelta(days=1)),
                severity="warn",
                tenant_id=doc.tenant_id,
                tenant_name=names.get(doc.tenant_id),
            )
        )

    # Supplier invoices the automatic intake created (Session 15-B). A draft
    # nobody looks at is precisely the failure mode that feature can have, so it
    # is the one thing here that is announced on ARRIVAL rather than on lateness.
    drafts = (
        await session.exec(
            select(IncomingInvoice).where(
                tenant_scope(IncomingInvoice, perms),
                IncomingInvoice.status == "draft",
                IncomingInvoice.needs_review == True,  # noqa: E712
            )
        )
    ).all()
    for doc in drafts:
        items.append(
            NotificationItem(
                key=f"incoming:{doc.id}",
                source="finance",
                title=f"{doc.counterparty_name} needs review",
                detail=doc.review_reason or "The scan could not read every field.",
                url=f"/finance/incoming/{doc.id}",
                since=doc.created_at,
                severity="info",
                tenant_id=doc.tenant_id,
                tenant_name=names.get(doc.tenant_id),
            )
        )

    items.sort(key=lambda i: i.since)
    return items


async def _staff_inbox_items(
    session: AsyncSession, perms: Permissions, names: dict[int, str]
) -> list[NotificationItem]:
    """Leave requests waiting for an approval, and untriaged kiosk submissions.

    Cross-tenant exception D17/D61 applies as it does on the nav badge and the
    dashboard tile: names of people who are WAITING, and nothing else. No leave
    type, no dates, no note — that substance stays inside the Staff module.
    """
    items: list[NotificationItem] = []

    waiting = (
        await session.exec(
            select(LeaveRequest, Employee)
            .join(Employee, LeaveRequest.employee_id == Employee.id)  # type: ignore[arg-type]
            .where(tenant_scope(Employee, perms), LeaveRequest.status == "submitted")
        )
    ).all()
    for request, employee in waiting:
        name = f"{employee.first_name} {employee.last_name}".strip()
        items.append(
            NotificationItem(
                key=f"approval:{request.id}",
                source="staff_inbox",
                title=f"{name} is waiting for an approval",
                detail=None,
                url="/staff/approvals",
                since=request.created_at,
                severity="info",
                tenant_id=employee.tenant_id,
                tenant_name=names.get(employee.tenant_id),
            )
        )

    kiosk = (
        await session.exec(
            select(StaffInboxItem).where(
                tenant_scope(StaffInboxItem, perms), StaffInboxItem.status == "new"
            )
        )
    ).all()
    for entry in kiosk:
        items.append(
            NotificationItem(
                key=f"kiosk:{entry.id}",
                source="staff_inbox",
                title=f"{entry.submitted_name} left a message at the kiosk",
                detail=None,
                url="/staff/inbox",
                since=entry.created_at,
                severity="info",
                tenant_id=entry.tenant_id,
                tenant_name=names.get(entry.tenant_id),
            )
        )

    items.sort(key=lambda i: i.since)
    return items


async def _suggestion_items(
    session: AsyncSession, user: User, perms: Permissions, names: dict[int, str]
) -> list[NotificationItem]:
    """Suggestions the bot filed in this person's name and nobody has resolved.

    Three things about this source are not free choices:

    The predicate is `created_by_user_id == user.id`, because the queue is
    personal — an `api_tokens` row names a HUMAN (D115), and a suggestion made
    off the operator’s private task context is not a colleague’s to read. It matches the
    router exactly, character for character; two different answers to "whose
    suggestions are these" is how one of them ends up wrong.

    `tenant_scope_or_global`, because `agent_suggestions.tenant_id` is nullable
    (D138 shape). The plain scope drops NULL rows and would hide a company-less
    suggestion from the person it was filed for.

    `since` is `created_at`: a suggestion becomes true the moment it is filed,
    with no midnight to wait for. The title carries the contact rather than the
    text, so the bell says who it is about and the reader opens it to see what
    is proposed — the substance belongs on the page where it can be accepted.
    """
    rows = (
        await session.exec(
            select(AgentSuggestion).where(
                AgentSuggestion.created_by_user_id == user.id,
                AgentSuggestion.resolved_at == None,  # noqa: E711
                tenant_scope_or_global(AgentSuggestion, perms),
            )
        )
    ).all()

    assistant = await instance_values.assistant_name(session)
    items: list[NotificationItem] = []
    for row in rows:
        if row.target_type == "person":
            contact = await session.get(Person, row.target_id)
            name = f"{contact.first_name} {contact.last_name}".strip() if contact else None
            url = f"/contacts/persons/{row.target_id}"
        else:
            company = await session.get(Company, row.target_id)
            name = company.name if company else None
            url = f"/contacts/companies/{row.target_id}"
        if name is None:
            # The contact was deleted after the suggestion was filed. Skipping
            # keeps a dead line out of the bell; the row stays in the queue,
            # where accepting it fails loudly with a 404 rather than quietly
            # writing a note onto nothing.
            continue
        items.append(
            NotificationItem(
                key=f"suggestion:{row.id}",
                source="suggestions",
                title=f"{assistant} suggests a note on {name}",
                detail="Waiting for you to accept or dismiss",
                url=url,
                since=row.created_at,
                severity="info",
                tenant_id=row.tenant_id,
                tenant_name=names.get(row.tenant_id) if row.tenant_id else None,
            )
        )
    items.sort(key=lambda i: i.since)
    return items


async def _newsletter_items(
    session: AsyncSession, perms: Permissions, names: dict[int, str]
) -> list[NotificationItem]:
    """NL-WEB-1: the newsletter cases of `attention.open_cases`, the same
    function that mails them. Strictly tenant-bound like the module."""
    from app.services import attention

    allowed = perms.tenant_ids
    items = [
        NotificationItem(
            key=f"attention:{case.key}",
            source="newsletter",
            title=case.title,
            detail=case.detail,
            url=case.path,
            since=case.since,
            severity="warn",
            tenant_id=case.tenant_id,
            tenant_name=names.get(case.tenant_id),
        )
        for case in await attention.open_cases(
            session, kinds=("newsletter_signup", "newsletter_bounce")
        )
        if case.tenant_id in allowed
    ]
    items.sort(key=lambda i: i.since)
    return items


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _update_items() -> list[NotificationItem]:
    """UPD-1: what the host's update status says, as lines for an admin.

    `since` is when a fact FIRST became true, never the status file's hourly
    `generated_at` — otherwise the same three pending packages would mark the
    bell unread every hour. Packages carry `first_seen` (bf2-updates-status.sh
    keeps it per package and target version), so a NEWER release rings again;
    for bf2 it is the date of the newest commit not yet deployed.

    Reboots are not a line here. A pending kernel is in the panel with the
    "only with someone at the box" note; the bell is for what the admin can
    act on from where they sit.
    """
    from app.services import host_updates

    view = host_updates.load()
    if not view.configured or view.status is None:
        return []
    status = view.status
    url = "/settings/instance"
    items: list[NotificationItem] = []

    def item(key: str, title: str, detail: Optional[str], since: Optional[datetime], warn: bool) -> None:
        items.append(NotificationItem(
            key=f"updates:{key}", source="updates", title=title, detail=detail, url=url,
            since=_naive_utc(since or view.generated_at or datetime.now(timezone.utc)),
            severity="warn" if warn else "info", tenant_id=None, tenant_name=None,
        ))

    apt = status.get("apt") if isinstance(status.get("apt"), dict) else {}
    installable = [
        p for p in apt.get("packages") or []
        if isinstance(p, dict) and p.get("kind") in ("security", "other")
    ]
    if installable:
        security = sum(1 for p in installable if p["kind"] == "security")
        newest = max(
            (t for t in (host_updates.parse_time(p.get("first_seen")) for p in installable) if t),
            default=None,
        )
        n = len(installable)
        item(
            "apt",
            f"{n} operating system update{'' if n == 1 else 's'} available",
            f"{security} security" if security else None,
            newest,
            warn=security > 0,
        )

    bf2 = status.get("bf2") if isinstance(status.get("bf2"), dict) else {}
    behind = bf2.get("behind")
    if isinstance(behind, int) and behind > 0:
        commits = bf2.get("commits") or []
        newest_commit = host_updates.parse_time(commits[0].get("date")) if commits and isinstance(commits[0], dict) else None
        item(
            "bf2",
            f"OpenBackoffice: {behind} new change{'' if behind == 1 else 's'} on main",
            None, newest_commit, warn=False,
        )

    for target, label in (("apt", "Operating system update"), ("bf2", "OpenBackoffice update")):
        run = view.runs.get(target)
        if run and run.state == "failed":
            item(f"{target}-failed", f"{label} failed", "Open the log in Settings → Instance",
                 run.finished_at or run.started_at, warn=True)
        elif run and run.state == "not_picked_up":
            item(f"{target}-unanswered", f"{label} was not started by the server",
                 "Are the update units installed?", run.requested_at, warn=True)

    items.sort(key=lambda i: i.since)
    return items


async def build_feed(
    session: AsyncSession, user: User, perms: Permissions
) -> list[SourceFeed]:
    """Every source this account has switched on, in registry order.

    A source is skipped entirely when the user switched it off; a source they
    kept but may not open comes back `available=False` with no items. Those two
    are different answers and the caller can tell them apart, because a bell
    that shows nothing for "off" and nothing for "forbidden" teaches the reader
    that nothing is happening.
    """
    today = business_today()
    names = await _tenant_names(session, perms)
    wanted = enabled_sources(user)

    feeds: list[SourceFeed] = []
    for key, (label, module) in SOURCES.items():
        if key not in wanted or not source_offered(key, user):
            continue
        if not source_allowed(key, user, perms):
            feeds.append(SourceFeed(key, label, module, available=False, items=[], total=0))
            continue
        if key == "updates":
            items = _update_items()
        elif key == "tasks":
            items = await _task_items(session, user, perms, today, names)
        elif key == "bookings":
            items = await _booking_items(session, perms, today, names)
        elif key == "finance":
            items = await _finance_items(session, perms, today, names)
        elif key == "suggestions":
            items = await _suggestion_items(session, user, perms, names)
        elif key == "newsletter":
            items = await _newsletter_items(session, perms, names)
        else:
            items = await _staff_inbox_items(session, perms, names)
        feeds.append(
            SourceFeed(key, label, module, available=True, items=items, total=len(items))
        )
    return feeds


# ── The lookahead (FB8, 2026-08-10) ──────────────────────────────────────────
#
# Digest-only, deliberately. The bell answers "what needs me NOW" and a bell
# that also listed next month would never go quiet. The digest answers "what
# does my week look like", and the operator’s wording for the empty case was explicit:
# "Wenn diese woche nichts anfällt: Nächste Buchungen (die 3 nächsten) und
# nächste Tasks (die 3 nächsten) ... Und wenn möglich, auch einträge des
# google-calendars einbauen."
#
# It rides ALONG, not INSTEAD (his follow-up answer): what is due or overdue
# comes first, the lookahead sits underneath. So the mail has the same shape
# every week, and the heartbeat is legible in a busy week too — which is the
# whole reason Block A exists.
#
# **No overlap with the feed, by construction rather than by de-duplication.**
# Every builder below starts exactly where its feed counterpart stops: tasks
# strictly after today (the feed takes up to and including today), stays beyond
# the feed's seven-day window. Filtering duplicates out afterwards would be a
# second rule that can disagree with the first.

#: Entries per lookahead section. Three is the operator’s number, and it is enough to
#: show what is coming without turning a weekly mail into a second calendar.
LOOKAHEAD_ITEMS: Final = 3

#: How far the subscribed calendars are expanded before it is sorted.
#:
#: Tasks and stays are an ORDER BY with a LIMIT and therefore genuinely
#: unbounded ("ab morgen, ohne Zeitgrenze"). An ICS feed is different: it has to
#: be EXPANDED over a range before there is anything to sort, so it needs an
#: outer edge or a yearly recurring event would expand forever. A year is far
#: past the horizon a weekly digest is useful over, so it behaves as "no limit"
#: while keeping the expansion finite.
LOOKAHEAD_CALENDAR_DAYS: Final = 365

#: Lookahead key -> (label, backing module). Same shape and same rule as
#: SOURCES: the module decides whether the section may be built at all.
#:
#: `calendar` has no entry in SOURCES and therefore no per-account switch. That
#: is a consequence, not an oversight: the bell has no calendar source (adding
#: one would be its own decision). Giving it a switch here would mean inventing
#: a preference that exists in exactly one surface. A calendar somebody does not
#: want here can be switched off itself (CAL-MULTI).
LOOKAHEAD_SOURCES: Final[dict[str, tuple[str, str]]] = {
    "tasks": ("Tasks ahead", "dashboard"),
    "bookings": ("Stays ahead", "rentals"),
    "calendar": ("Calendar ahead", "dashboard"),
}


async def _upcoming_task_items(
    session: AsyncSession, user: User, perms: Permissions, today: date, names: dict[int, str]
) -> list[NotificationItem]:
    """The next open tasks that are not due yet.

    The visibility predicate is `_task_items`' one character for character, for
    the reason stated there: two answers to "which tasks does this user have" is
    how one of them ends up wrong.

    The weekend shift is applied before the cut, not after. A task due Saturday
    the 15th with `shift_weekend_to_friday` is really a Friday-the-14th task,
    and sorting on the stored date would place it behind a genuine Friday one.
    """
    rows = (
        await session.exec(
            select(Task).where(
                (Task.visibility == "company") | (Task.owner_user_id == user.id),
                Task.completed_at == None,  # noqa: E711
                Task.due_date != None,  # noqa: E711
                # A generous SQL prefilter; the exact cut happens in Python
                # because the effective date can move a task backwards by two
                # days and the boundary case would otherwise be dropped here.
                Task.due_date >= datetime.combine(today, time.min),
                tenant_scope_or_global(Task, perms),
            )
        )
    ).all()

    dated: list[tuple[date, Task]] = []
    for task in rows:
        effective = effective_due_date(task.due_date, task.shift_weekend_to_friday)
        if effective is None:
            continue
        due_on = effective.date()
        if due_on <= today:
            continue  # today and everything late belong to the feed, not here
        dated.append((due_on, task))
    dated.sort(key=lambda pair: pair[0])

    return [
        NotificationItem(
            key=f"upcoming-task:{task.id}:{due_on.isoformat()}",
            source="tasks",
            title=task.title,
            detail=f"Due {due_on.strftime('%a %d %b')}",
            url=task_url(task),
            since=_start_of_business_day(due_on),
            severity="info",
            tenant_id=task.tenant_id,
            tenant_name=names.get(task.tenant_id) if task.tenant_id else None,
        )
        for due_on, task in dated[:LOOKAHEAD_ITEMS]
    ]


async def _upcoming_booking_items(
    session: AsyncSession, perms: Permissions, today: date, names: dict[int, str]
) -> list[NotificationItem]:
    """The next stays that begin AFTER the feed's seven-day window.

    One entry per stay, not per movement — the feed splits arrivals and
    departures because both are something somebody has to do this week, but a
    lookahead answers "who is coming", and listing a departure three weeks out
    beside its own arrival would spend two of three slots on one booking.
    """
    window_end = today + timedelta(days=BOOKING_WINDOW_DAYS)
    rows = (
        await session.exec(
            select(Booking, Property)
            .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
            .where(
                tenant_scope(Property, perms),
                Booking.status == "confirmed",
                Booking.check_in > window_end,
            )
            .order_by(Booking.check_in)
            .limit(LOOKAHEAD_ITEMS)
        )
    ).all()

    return [
        NotificationItem(
            key=f"upcoming-booking:{booking.id}",
            source="bookings",
            title=f"{booking.guest_name or 'Guest'} arrives {booking.check_in.strftime('%a %d %b')}",
            detail=prop.name,
            url=f"/rentals/bookings/{booking.id}",
            since=_start_of_business_day(booking.check_in),
            severity="info",
            tenant_id=prop.tenant_id,
            tenant_name=names.get(prop.tenant_id),
        )
        for booking, prop in rows
    ]


async def _upcoming_calendar_items(
    session: AsyncSession, user: User, perms: Permissions, today: date, names: dict[int, str]
) -> list[NotificationItem]:
    """The next few entries of the calendars THIS reader sees: the shared ones
    and their own, never a colleague's (`external_calendars.visible`).

    Best-effort: a calendar that is slow or unreachable must not cost somebody
    their digest, and `external_calendars.read` swallows its failure.
    """
    from app.services import external_calendars

    feeds = await external_calendars.read(
        await external_calendars.visible_calendars(session, user, perms),
        today + timedelta(days=1), today + timedelta(days=LOOKAHEAD_CALENDAR_DAYS),
    )

    dated: list[tuple[date, str, external_calendars.CalendarFeed, external_calendars.CalendarEvent]] = []
    for feed in feeds:
        for event in feed.events:
            timed = isinstance(event.start, datetime)
            day = event.start.date() if timed else event.start
            if day <= today:
                continue
            dated.append((day, event.start.strftime("%H:%M") if timed else "", feed, event))
    dated.sort(key=lambda row: row[:2])

    items: list[NotificationItem] = []
    for day, clock, feed, event in dated[:LOOKAHEAD_ITEMS]:
        when = day.strftime("%a %d %b")
        if clock:
            when += f" {clock}"
        items.append(
            NotificationItem(
                key=f"upcoming-calendar:{feed.calendar.id}:{event.uid}:{day.isoformat()}",
                source="calendar",
                title=event.title,
                detail=" · ".join(p for p in (when, event.location or "", feed.calendar.name) if p),
                url=event.url or "/",
                since=_start_of_business_day(day),
                severity="info",
                tenant_id=feed.calendar.tenant_id,
                tenant_name=names.get(feed.calendar.tenant_id) if feed.calendar.tenant_id else None,
            )
        )
    return items


async def build_lookahead(
    session: AsyncSession, user: User, perms: Permissions
) -> list[SourceFeed]:
    """What is coming, for the sections the caller may see and has kept on.

    The module gate is the same one `build_feed` applies, and for the same
    reason (Session 12): the digest is an aggregation surface, so it is exactly
    the place where module rights are bypassed by accident. Unlike the bell,
    an unavailable section is simply ABSENT rather than `available=False` — a
    mail has no reader asking a question, so "you may not see this" would be
    noise about permissions rather than an answer.
    """
    today = business_today()
    names = await _tenant_names(session, perms)
    wanted = enabled_sources(user)

    feeds: list[SourceFeed] = []
    for key, (label, module) in LOOKAHEAD_SOURCES.items():
        if not perms.has(module):
            continue
        # `calendar` has no switch of its own (see LOOKAHEAD_SOURCES); the other
        # two follow the same choice the reader made for the bell, or turning a
        # source off there would bring it back here.
        if key != "calendar" and key not in wanted:
            continue
        if key == "tasks":
            items = await _upcoming_task_items(session, user, perms, today, names)
        elif key == "bookings":
            items = await _upcoming_booking_items(session, perms, today, names)
        else:
            items = await _upcoming_calendar_items(session, user, perms, today, names)
        if items:
            feeds.append(
                SourceFeed(key, label, module, available=True, items=items, total=len(items))
            )
    return feeds


def unread_count(feeds: list[SourceFeed], seen_at: Optional[datetime]) -> int:
    """How many items are newer than the last time this account looked.

    A NULL stamp means never looked, so everything is new — the alternative
    (start at zero) would hide the very first batch, which is the batch that
    teaches somebody the bell exists.

    Call this on the UNCAPPED feeds: a badge that counts only what fits on
    screen would go quiet while things were still piling up behind the cap.
    """
    items = [item for feed in feeds for item in feed.items]
    if seen_at is None:
        return len(items)
    return sum(1 for item in items if item.since > seen_at)
