"""
What happens AROUND an employee being recorded (Session 4g, scope-sync 2026-07-19).

Two integrations, both called from the staff router inside the same transaction
as the employee row itself:

1. CRM sync — the operator’s decision, deliberately overriding the narrower
   tenant-bound proposal: recorded employees land in the CRM automatically, as
   perfectly normal persons — employer company as the tenant badge, the
   "Employee" tag, and the CONTACT-level data (name, email, phone, address,
   birthday). Bank details, ID numbers and everything else in the personnel
   file stay in the staff module (class 4): the CRM person is a contact card,
   not a second personnel record. Copy happens at creation only — afterwards
   the two records live their own lives (same snapshot reasoning as
   incoming_invoices contact data; a two-way sync would need a conflict story
   nobody asked for).

2. Onboarding tasks — four hardcoded tasks (scope-sync: no template system for
   a 3-user setup). Owner = the tenant's HR notify user (4f setting), falling
   back to whoever records the employee while that setting is unset.

The email match below exists so that recording a person who is ALREADY in the
CRM (Elton predates the staff module) links the records instead of creating a
duplicate. Exact primary-email match only: a name match would happily merge two
different John Smiths, and an email is the one identifier both sides spell the
same way.
"""
import logging
from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app import jurisdictions
from app.models.employee import Employee
from app.models.person import Person
from app.models.tag import ContactTag, Tag
from app.models.task import Task
from app.models.tenant import Tenant
from app.services import leave_balance, leave_cycles, notifications, tenant_crm

logger = logging.getLogger(__name__)

EMPLOYEE_TAG_NAME = "Employee"
EMPLOYEE_TAG_COLOR = "#0e7490"  # cyan-700 — distinct from the gray tag default

# Two weeks to file the signed contract / hand the UIF forms to the accountant;
# sixty days of lead time on a work-permit renewal (immigration paperwork is
# measured in months, not days).
ONBOARDING_DUE_DAYS = 14
WORK_PERMIT_LEAD_DAYS = 60
#: How long probation runs before the confirming conversation (FB4). Three
#: months is what the employment contract's own clause says, so the number
#: lives here rather than being asked per employee — if that ever varies by
#: person it becomes a column, not a second constant.
PROBATION_MONTHS = 3


# ── CRM sync ─────────────────────────────────────────────────────

async def _ensure_employee_tag(session: AsyncSession, person_id: int) -> None:
    """Make sure the person carries the "Employee" tag (creating the tag itself
    on first use — tags are global, so this happens exactly once per system)."""
    tag = (await session.exec(select(Tag).where(Tag.name == EMPLOYEE_TAG_NAME))).first()
    if not tag:
        tag = Tag(name=EMPLOYEE_TAG_NAME, color=EMPLOYEE_TAG_COLOR)
        session.add(tag)
        await session.flush()
    existing = (await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag.id,
            ContactTag.target_type == "person",
            ContactTag.target_id == person_id,
        )
    )).first()
    if not existing:
        session.add(ContactTag(tag_id=tag.id, target_type="person", target_id=person_id))


async def remove_employee_tag(session: AsyncSession, person_id: Optional[int]) -> bool:
    """Take the "Employee" tag off a contact whose staff record is being deleted.

    the operator’s call (FB10 Teil 2b): the PERSON stays — a contact is worth keeping
    whether or not they are on the payroll, and deleting one because a staff
    record went away would throw out notes, relationships and mail links that
    have nothing to do with employment. But the tag is a claim about the
    present, and once the staff record is gone it is false.

    The tag ROW itself is left alone: tags are global, and other people wear it.
    """
    if person_id is None:
        return False
    tag = (await session.exec(select(Tag).where(Tag.name == EMPLOYEE_TAG_NAME))).first()
    if not tag:
        return False
    link = (await session.exec(
        select(ContactTag).where(
            ContactTag.tag_id == tag.id,
            ContactTag.target_type == "person",
            ContactTag.target_id == person_id,
        )
    )).first()
    if not link:
        return False
    await session.delete(link)
    return True


async def ensure_crm_person(
    session: AsyncSession, emp: Employee, created_by_user_id: int
) -> tuple[Person, str]:
    """Give the employee a CRM person: reuse the explicit link if one exists,
    match an existing person by primary email, or create a new one. Sets
    emp.crm_person_id and the Employee tag in every branch. Returns
    (person, "linked" | "matched" | "created") — the caller commits.
    """
    if emp.crm_person_id is not None:
        person = await session.get(Person, emp.crm_person_id)
        if person:
            await _ensure_employee_tag(session, person.id)
            return person, "linked"
        # A dangling id (person hard-deleted since) falls through to match/create.

    person = None
    if emp.email:
        person = (await session.exec(
            select(Person).where(
                func.lower(Person.primary_email) == emp.email.lower(),
                Person.is_archived == False,  # noqa: E712
            )
        )).first()

    how = "matched" if person else "created"
    if person is None:
        person = Person(
            # The employer company is the badge (CRM tenant_id is a badge, not a
            # filter — architecture.md). Which company employs them is exactly
            # what the badge should say.
            tenant_id=emp.tenant_id,
            first_name=emp.first_name,
            last_name=emp.last_name,
            primary_email=emp.email,
            phone=emp.phone,
            address=emp.address,
            birthday=emp.date_of_birth,
            # FB3 REVERSES THIS ONE. It used to stay False, citing scoping
            # decision C2 ("calendar birthdays are opt-in per person"), and that
            # decision still stands — for CONTACTS. C2 protects a customer or a
            # supplier from being put on a shared team calendar because someone
            # once typed their date of birth into a CRM card.
            #
            # A colleague is the case C2 was never about. the operator: "employee or
            # team-birthdays: always show in company calendar". Nobody enters a
            # personnel file in order to keep the birthday private, and the
            # opt-in cost a manual flip per person that in practice never
            # happened — so the calendar quietly had none of them.
            #
            # Still a per-person flag, so it can be turned off again on the CRM
            # card for anyone who would rather not be listed. What changes is
            # only which way it starts.
            show_birthday_in_calendar=True,
            created_by_user_id=created_by_user_id,
        )
        session.add(person)
        await session.flush()  # need person.id for the link + tag
    elif person.birthday and not person.show_birthday_in_calendar:
        # A MATCHED person — the contact card already existed, typically because
        # the new hire was a supplier or a guest first. They are staff now, so
        # the same rule applies; anything else would make the calendar depend on
        # whether a card happened to exist beforehand.
        person.show_birthday_in_calendar = True
        session.add(person)

    emp.crm_person_id = person.id
    session.add(emp)
    await _ensure_employee_tag(session, person.id)
    # …and list them on the employer's own CRM card (D169, 2026-08-02). The tag
    # says "this contact is staff somewhere"; the relationship says WHERE, which
    # is what makes the company card usable as a directory by the people who
    # cannot open Company Settings. Their position is the role where it is on
    # file — a directory that only says "Employee" repeats what the tag already
    # said.
    await tenant_crm.ensure_employee_membership(
        session, person.id, emp.tenant_id, emp.position
    )
    return person, how


# ── Onboarding tasks ─────────────────────────────────────────────

async def resolve_task_owner(
    session: AsyncSession, tenant: Tenant, fallback_user_id: int
) -> int:
    """Scope-sync decision: tasks go to the tenant's HR notify user (4f),
    falling back to whoever is recording the employee while that setting is
    unset (it still is, as of 4g — resolve_hr_notify_user logs the gap)."""
    owner = await notifications.resolve_hr_notify_user(session, tenant)
    return owner.id if owner else fallback_user_id


def _first_future_anniversary(hire_date: date, today: date) -> date:
    """The next hire-date anniversary strictly after today — for a backfilled
    employee whose first anniversaries already passed, the task lands on the
    next real one. Always derived fresh from hire_date (assumption A4: never
    iterate from a previous cycle, or month-end/leap dates drift)."""
    years = 1
    anniversary = leave_cycles.add_months(hire_date, leave_cycles.ANNUAL_CYCLE_MONTHS)
    while anniversary <= today:
        years += 1
        anniversary = leave_cycles.add_months(
            hire_date, leave_cycles.ANNUAL_CYCLE_MONTHS * years
        )
    return anniversary


def _task(
    emp: Employee,
    owner_user_id: int,
    title: str,
    due: date,
    description: str,
    recurrence: Optional[str] = None,
) -> Task:
    return Task(
        tenant_id=emp.tenant_id,
        owner_user_id=owner_user_id,
        title=title,
        description=description,
        due_date=datetime.combine(due, time.min),
        recurrence=recurrence,
        recurrence_interval=1,
        contact_id=emp.crm_person_id,
        contact_type="person" if emp.crm_person_id else None,
        # The marker models/task.py has always reserved for this (FB10 Teil 2b).
        # Without it a task the system created is indistinguishable from one a
        # person typed, and `delete_employee` had no safe way to tell which of a
        # contact's tasks were its own artefacts.
        module="staff",
    )


def work_permit_renewal_task(emp: Employee, owner_user_id: int) -> Task:
    """Standalone because the PUT handler also needs it: a changed expiry date
    (permit renewed → new expiry) spawns a fresh renewal task."""
    assert emp.work_permit_expires is not None
    due = max(
        emp.work_permit_expires - timedelta(days=WORK_PERMIT_LEAD_DAYS),
        date.today(),
    )
    name = f"{emp.first_name} {emp.last_name}"
    return _task(
        emp,
        owner_user_id,
        title=f"Work permit expires {emp.work_permit_expires.isoformat()} — renew ({name})",
        due=due,
        description=(
            f"Auto-created from the staff record of {name}. "
            "Start the renewal paperwork — immigration lead times are long. "
            "When the new permit arrives, update the expiry date on the staff "
            "record (that spawns the next renewal task)."
        ),
    )


async def create_onboarding_tasks(
    session: AsyncSession, emp: Employee, owner_user_id: int
) -> list[Task]:
    """The four scope-synced tasks (2026-07-19), each only when it applies.
    Adds to the session; the caller commits."""
    today = date.today()
    name = f"{emp.first_name} {emp.last_name}"
    tasks: list[Task] = []
    # NI-4: the contract PDF and the registration task exist only under a
    # jurisdiction package — a company without one files its own contract.
    package = jurisdictions.of_tenant(await session.get(Tenant, emp.tenant_id))

    # 1 · Annual review — yearly on the hire anniversary (D1: review = cycle
    #     turnover). Only for quota-carrying employees: casuals/contractors have
    #     no leave cycle, so there is no anniversary conversation to schedule.
    if emp.hire_date is not None and not leave_balance.is_quota_exempt(emp):
        tasks.append(_task(
            emp, owner_user_id,
            title=f"Annual review — {name}",
            due=_first_future_anniversary(emp.hire_date, today),
            description=(
                f"Auto-created from the staff record of {name} (hired "
                f"{emp.hire_date.isoformat()}). The annual review sits on the "
                "hire-date anniversary — the moment the leave cycle turns over "
                "and carry-over is decided. Recurs yearly on completion."
            ),
            recurrence="yearly",
        ))

    # 1b · Probation review — a single conversation three months in (FB4).
    #
    #      the operator: "probation period 3 months soll als task zum gespräch, wie
    #      annual, angelegt werden." Like the annual review in shape, and
    #      deliberately UNLIKE it in one respect: no recurrence. Probation
    #      happens once per employment; a yearly repeat would put "probation
    #      review" in the feed of someone who has been here for six years.
    #
    #      Skipped when the date has already passed, which is the honest
    #      behaviour for a backfilled record: `_first_future_anniversary` exists
    #      because an annual review always has a NEXT one, and a probation
    #      review does not. Creating it in the past would land an overdue task
    #      on the notification bell the moment an old employee is entered.
    if emp.hire_date is not None and not leave_balance.is_quota_exempt(emp):
        probation_due = leave_cycles.add_months(emp.hire_date, PROBATION_MONTHS)
        if probation_due > today:
            tasks.append(_task(
                emp, owner_user_id,
                title=f"Probation review — {name}",
                due=probation_due,
                description=(
                    f"Auto-created from the staff record of {name} (hired "
                    f"{emp.hire_date.isoformat()}). {PROBATION_MONTHS} months in: "
                    "sit down, confirm the appointment or address what is not "
                    "working. Happens once, so this task does not recur."
                ),
            ))

    # 2 · Signed contract filed — for everyone (BCEA written particulars apply
    #     to casuals too).
    tasks.append(_task(
        emp, owner_user_id,
        title=f"Contract signed + filed in OneDrive — {name}",
        due=today + timedelta(days=ONBOARDING_DUE_DAYS),
        description=(
            f"Auto-created from the staff record of {name}. Generate the "
            "contract PDF from the staff record, get it signed, file it in the "
            "shared OneDrive workspace and link it on the contract entry."
        ) if package is not None else (
            f"Auto-created from the staff record of {name}. Get the employment "
            "contract signed, file it in the shared OneDrive workspace and link "
            "it on the contract entry."
        ),
    ))

    # 3 · Registration with the insurer — only for contributors (the checkbox
    #     on the information form), and only where the jurisdiction has one
    #     (ZA: UIF via uFiling).
    if emp.uif_contributor and package is not None and package.registration_task:
        title, text = package.registration_task
        tasks.append(_task(
            emp, owner_user_id,
            title=f"{title} — {name}",
            due=today + timedelta(days=ONBOARDING_DUE_DAYS),
            description=f"Auto-created from the staff record of {name}. {text}",
        ))

    # 4 · Work-permit renewal — only when an expiry date is on file.
    if emp.work_permit_expires is not None:
        tasks.append(work_permit_renewal_task(emp, owner_user_id))

    for t in tasks:
        session.add(t)
    logger.info(
        "Onboarding: %d task(s) created for employee %s (owner user %d)",
        len(tasks), emp.id, owner_user_id,
    )
    return tasks


async def delete_onboarding_tasks(session: AsyncSession, emp: Employee) -> int:
    """Clear up the auto-tasks when the employee they describe is deleted.

    Deliberately RIGHT NEXT to the function that creates them (FB10 Teil 2b):
    the two have to agree about what an onboarding task looks like, and a
    creator and a remover that live in different files drift apart. the operator found
    this by deleting a test employee and keeping the tasks it had spawned.

    Three rules, each with a reason:

    * OPEN tasks only. A completed task is history — somebody did the thing, and
      deleting the record of it would be rewriting what happened.
    * `module == "staff"` AND the contact link. Either alone is too wide: the
      contact may have tasks a person typed, and `module` alone would sweep the
      whole staff module.
    * Children before parents. `recurrence_parent_id` is a REAL foreign key
      (unlike `contact_id`), so deleting a parent first raises — the very error
      class the 2026-08-12 comment on `delete_employee` describes.

    Without `crm_person_id` there is no trail back to the tasks at all, so this
    is a deliberate no-op; the delete dialog says so.
    """
    if emp.crm_person_id is None:
        return 0

    rows = (await session.exec(
        select(Task).where(
            Task.contact_id == emp.crm_person_id,
            Task.contact_type == "person",
            Task.module == "staff",
            Task.completed_at.is_(None),  # type: ignore[union-attr]
        )
    )).all()
    if not rows:
        return 0

    ids = {t.id for t in rows}
    children = [t for t in rows if t.recurrence_parent_id in ids]
    parents = [t for t in rows if t.recurrence_parent_id not in ids]
    for task in children + parents:
        await session.delete(task)
    logger.info(
        "Onboarding: %d open auto-task(s) removed with employee %s", len(rows), emp.id
    )
    return len(rows)
