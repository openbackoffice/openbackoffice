"""The the bot bridge (Session 20) — one read that answers a Telegram briefing.

the operator’s scope-sync (2026-07-29) picked a purpose-built endpoint over letting the
bot assemble `/tasks` and `/bookings` itself. The reason is where the logic ends
up: the bot is a 14'000-line single file with no test suite, so every rule that
lives there (which tasks count, how a weekend shift is applied, what "this week"
means) is a rule nobody can verify. Here it sits next to the rest of the domain
logic and under the same pytest run.

Two things this endpoint does NOT do, deliberately:

  - It does not aggregate across users. "Meine Tasks" means the tasks of the
    person the calling credential belongs to, which is why the whole per-user
    token model exists (see `app/models/api_token.py`). A briefing that mixed in
    other people's tasks would be a different feature with a different name.
  - It does not paper over missing rights. If the caller holds no Dashboard
    module, `tasks_available` comes back false rather than an empty list — "you
    may not see this" and "there is nothing" are different answers, and a bot
    that cannot tell them apart will confidently report a clear week.
"""
from datetime import date, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import current_user, user_permissions
from app.core.database import get_session
from app.core.permissions import Permissions, tenant_scope, tenant_scope_or_global
from app.core.timezone import business_now, business_today
from app.models.booking import Booking
from app.models.property import Property
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User
from app.services.task_scheduling import effective_due_date

router = APIRouter(prefix="/bridge", tags=["bridge"])

DEFAULT_WINDOW_DAYS = 7
MAX_WINDOW_DAYS = 60


class BriefingTask(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    title: str
    #: The day this task wants attention on — the weekend shift (D50) is already
    #: applied, because the bot has no business re-deriving that rule.
    due_on: date
    #: The stored date, present only when the shift moved it. A reminder that
    #: says "due Friday (nominally Sunday the 24th)" is the readable version.
    nominal_due_on: Optional[date]
    overdue: bool
    #: NULLABLE, because `tasks.tenant_id` is (D138) and `_tasks` filters with
    #: `tenant_scope_or_global` — it deliberately COLLECTS the company-less rows.
    #:
    #: This said `int` from Session 20 until 2026-08-11, and the mismatch was a
    #: 500 lying in wait: the whole endpoint died on `ValidationError` the first
    #: time a company-less task carried a due date. It fired on production at
    #: 07:17 UTC on task 42, a project task with no company — so the briefing
    #: stayed broken for every task the caller had, because one row could not be
    #: serialised.
    #:
    #: **The lesson is the general one, and it is why this comment is long:
    #: whoever widens a FILTER reads the OUTPUT MODEL in the same change.** D138
    #: widened the query across the codebase; here the model was left behind, and
    #: nothing failed until real data reached the new branch months later.
    #:
    #: Not filtering the rows back out was the operator’s explicit call: project tasks
    #: and general tasks without a company "müssen natürlich gelistet werden".
    tenant_id: Optional[int]
    #: Stays `str`: `names.get(None, "")` already yields empty, and the bot
    #: adapter only prints a company when there is one (`_task_line`).
    tenant_name: str
    visibility: str
    module: Optional[str]


class BriefingBooking(BaseModel):
    """Deliberately NOT nullable on `tenant_id`/`property_id`, checked 2026-08-11
    while fixing the task side, because it is the same class of bug one model
    down and worth stating rather than re-deriving:

    `Property.tenant_id` and `Booking.property_id` are both NOT NULL in the
    models, `_bookings` uses an INNER join on Property, and it filters with the
    plain `tenant_scope` rather than `tenant_scope_or_global` — and `IN` is never
    true for NULL. A booking with no company therefore cannot reach this model
    from either direction. If a later session ever moves that query to
    `tenant_scope_or_global`, this docstring is the thing that must change with
    it.
    """

    model_config = ConfigDict(extra="forbid")
    id: int
    property_id: int
    property_name: str
    tenant_id: int
    tenant_name: str
    guest_name: Optional[str]
    check_in: date
    check_out: date
    nights: int
    #: The guest is already on the property today (check-out is exclusive).
    in_house: bool
    channel: Optional[str]


class BriefingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generated_at: datetime  # business time (SAST), not the container clock
    user_name: str
    window_days: int
    window_end: date

    tasks_available: bool
    tasks_overdue: list[BriefingTask]
    tasks_due: list[BriefingTask]
    #: Every open task of this user, including undated ones — the number that
    #: makes "3 due this week" mean something.
    open_tasks_total: int

    bookings_available: bool
    bookings: list[BriefingBooking]


async def _tenant_names(session: AsyncSession, perms: Permissions) -> dict[int, str]:
    if not perms.tenant_ids:
        return {}
    rows = (
        await session.exec(select(Tenant).where(Tenant.id.in_(perms.tenant_ids)))  # type: ignore[attr-defined]
    ).all()
    return {t.id: t.display_name or t.name for t in rows}


async def _tasks(
    session: AsyncSession,
    user: User,
    perms: Permissions,
    today: date,
    window_end: date,
    names: dict[int, str],
) -> tuple[list[BriefingTask], list[BriefingTask], int]:
    rows = (
        await session.exec(
            select(Task).where(
                Task.owner_user_id == user.id,
                Task.completed_at == None,  # noqa: E711
                tenant_scope_or_global(Task, perms),
            )
        )
    ).all()

    overdue: list[BriefingTask] = []
    due: list[BriefingTask] = []
    for task in rows:
        effective = effective_due_date(task.due_date, task.shift_weekend_to_friday)
        if effective is None:
            continue  # undated: counted in the total, never announced as due
        due_on = effective.date()
        nominal = task.due_date.date() if task.due_date else due_on
        entry = BriefingTask(
            id=task.id,
            title=task.title,
            due_on=due_on,
            nominal_due_on=nominal if nominal != due_on else None,
            overdue=due_on < today,
            tenant_id=task.tenant_id,
            tenant_name=names.get(task.tenant_id, ""),
            visibility=task.visibility,
            module=task.module,
        )
        if entry.overdue:
            overdue.append(entry)
        elif due_on <= window_end:
            due.append(entry)

    overdue.sort(key=lambda t: t.due_on)
    due.sort(key=lambda t: t.due_on)
    return overdue, due, len(rows)


async def _bookings(
    session: AsyncSession,
    perms: Permissions,
    today: date,
    window_end: date,
    names: dict[int, str],
) -> list[BriefingBooking]:
    # Same window semantics as GET /bookings: a stay counts when it occupies at
    # least one night inside the window (check_out exclusive). Only `confirmed`,
    # matching the dashboard's Bookings widget — cancelled stays are noise and
    # owner blocks carry no guest to brief anyone about.
    rows = (
        await session.exec(
            select(Booking, Property)
            .join(Property, Booking.property_id == Property.id)  # type: ignore[arg-type]
            .where(
                tenant_scope(Property, perms),
                Booking.status == "confirmed",
                Booking.check_out > today,
                Booking.check_in <= window_end,
            )
            .order_by(Booking.check_in, Booking.id)  # type: ignore[arg-type]
        )
    ).all()
    return [
        BriefingBooking(
            id=b.id,
            property_id=p.id,
            property_name=p.name,
            tenant_id=p.tenant_id,
            tenant_name=names.get(p.tenant_id, ""),
            guest_name=b.guest_name,
            check_in=b.check_in,
            check_out=b.check_out,
            nights=(b.check_out - b.check_in).days,
            in_house=b.check_in <= today < b.check_out,
            channel=b.channel,
        )
        for b, p in rows
    ]


@router.get("/briefing", response_model=BriefingOut)
async def briefing(
    days: int = Query(default=DEFAULT_WINDOW_DAYS, ge=1, le=MAX_WINDOW_DAYS),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Everything a Telegram briefing needs: my open tasks, and the coming stays.

    Each half hangs off its own backing module, not off one gate for the whole
    router — the rule for aggregation surfaces from Session 12. A user with
    Dashboard but no Rentals gets their tasks and an honest `bookings_available:
    false`, which is what the dashboard widgets already do.
    """
    today = business_today()
    window_end = today + timedelta(days=days)
    names = await _tenant_names(session, perms)

    tasks_available = perms.has("dashboard")
    overdue, due, total = (
        await _tasks(session, user, perms, today, window_end, names)
        if tasks_available
        else ([], [], 0)
    )

    bookings_available = perms.has("rentals")
    stays = (
        await _bookings(session, perms, today, window_end, names)
        if bookings_available
        else []
    )

    return BriefingOut(
        generated_at=business_now(),
        user_name=user.name,
        window_days=days,
        window_end=window_end,
        tasks_available=tasks_available,
        tasks_overdue=overdue,
        tasks_due=due,
        open_tasks_total=total,
        bookings_available=bookings_available,
        bookings=stays,
    )
