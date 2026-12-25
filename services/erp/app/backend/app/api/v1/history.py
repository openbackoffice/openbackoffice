from datetime import date, datetime, time
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.models.agent_suggestion import AgentSuggestion
from app.models.person import Person
from app.models.company import Company
from app.models.crm_note import CrmNote, note_author_name
from app.models.task import Task
from app.models.user import User
from app.services import kb_export
from app.api.v1.deps import Permissions, assert_tenant_allowed, current_user, user_permissions
# Shared with the tasks area on purpose: ticking a follow-up off here is the
# same fact as ticking it off there, so a recurring one spawns its next
# instance either way (D135).
from app.api.v1.tasks import _spawn_next_recurrence

persons_router = APIRouter(prefix="/persons", tags=["history"])
companies_router = APIRouter(prefix="/companies", tags=["history"])

# Follow-ups are REAL tasks since Session 10 (decision the operator 2026-07-25):
# a note's follow-up date creates a task (crm_note_id back-reference) instead
# of living in a column of its own. The API shape is unchanged — clients still
# send/read `follow_up_date` — but the value is now derived from the linked
# OPEN task, so completing the task clears the date here too. One data source.

FOLLOW_UP_DUE_TIME = time(9, 0)  # matches the frontend's default task time


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    follow_up_date: Optional[date] = None
    # Link to a source document (OneDrive/email/KB) — deliberately a URL, not an
    # upload: same pattern as incoming_invoices.document_link (scoping decision).
    document_url: Optional[str] = None


class NoteUpdate(BaseModel):
    """Every field is optional, and `None` MEANS SOMETHING for two of them.

    `follow_up_date: None` clears the follow-up; `document_url: None` clears the
    link. Omitting either leaves it alone. So the endpoint decides on
    `model_fields_set`, never on the value — the same rule D138 established for
    the nullable `tenant_id` on tasks, and for the same reason: once `None` is a
    legal value, "is it set" and "is it null" stop being the same question.

    Author and created_at are deliberately absent: an edited note keeps its
    provenance. Only what a person wrote can be rewritten.
    """
    model_config = ConfigDict(extra="forbid")
    content: Optional[str] = None
    follow_up_date: Optional[date] = None
    document_url: Optional[str] = None


class NoteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    content: str
    follow_up_date: Optional[date]
    document_url: Optional[str] = None
    author_name: str
    created_at: datetime
    # entry_type is always 'note' for now; future values: 'invoice', 'email', 'task'
    entry_type: str = "note"
    # Session 27 — where this note came from, when it did not come from someone
    # typing it. Two separate facts rather than one summary (the operator’s pick, and
    # the 16-B receipt-log rule): `proposed_via` is how the TEXT arrived
    # ("bridge" = the bot over Telegram), `accepted_via` is how the DECISION
    # arrived ("web" = a browser session). Both NULL for an ordinary note.
    #
    # Read from `agent_suggestions` rather than stamped onto `crm_notes`,
    # deliberately: the suggestion row already holds the fact, and a copy in a
    # second table is a copy that can disagree with the original.
    proposed_via: Optional[str] = None
    accepted_via: Optional[str] = None
    # CRM-FU-1 — the follow-up that was ticked off, so a done follow-up stays
    # visible on the note instead of vanishing (the operator, 2026-12-05). Only set
    # while the note has NO open follow-up: an open one is the current state
    # and `follow_up_date` already carries it. `follow_up_date` keeps its
    # meaning (the OPEN follow-up) because the edit form sends it back, and a
    # done date in that field would quietly create a new task on save.
    follow_up_done_due: Optional[date] = None
    follow_up_done_at: Optional[datetime] = None


class FollowUpState(BaseModel):
    """CRM-FU-1: the tick next to Edit and Delete. `done: false` reopens."""
    model_config = ConfigDict(extra="forbid")
    done: bool


class HistoryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: list[NoteOut]


async def _open_follow_up_dates(
    session: AsyncSession, note_ids: list[int]
) -> dict[int, date]:
    """note_id -> due date of its open follow-up task (batch). A completed
    follow-up shows no date — same as the old UI, where only pending
    follow-ups were surfaced."""
    if not note_ids:
        return {}
    result = await session.exec(
        select(Task).where(
            Task.crm_note_id.in_(note_ids),  # type: ignore[attr-defined]
            Task.completed_at == None,  # noqa: E711
            Task.due_date != None,  # noqa: E711
        )
    )
    dates: dict[int, date] = {}
    for task in result.all():
        due = task.due_date.date()
        # Guard against duplicates: surface the earliest pending follow-up.
        if task.crm_note_id not in dates or due < dates[task.crm_note_id]:
            dates[task.crm_note_id] = due
    return dates


async def _done_follow_ups(
    session: AsyncSession, note_ids: list[int]
) -> dict[int, tuple[Optional[date], datetime]]:
    """note_id -> (due date, completed at) of its most recently completed
    follow-up task (batch), CRM-FU-1.

    Reads the same back-reference as `_open_follow_up_dates`, so a follow-up
    ticked off in the tasks area shows as done here too, including every one
    completed before this existed: completing a task never cleared
    `crm_note_id`, only deleting the note does.
    """
    if not note_ids:
        return {}
    result = await session.exec(
        select(Task).where(
            Task.crm_note_id.in_(note_ids),  # type: ignore[attr-defined]
            Task.completed_at != None,  # noqa: E711
        )
    )
    done: dict[int, tuple[Optional[date], datetime]] = {}
    for task in result.all():
        previous = done.get(task.crm_note_id)
        if previous is None or task.completed_at > previous[1]:
            due = task.due_date.date() if task.due_date else None
            done[task.crm_note_id] = (due, task.completed_at)
    return done


async def _note_provenance(
    session: AsyncSession, note_ids: list[int]
) -> dict[int, tuple[str, Optional[str]]]:
    """note_id -> (how the text arrived, how the decision arrived), Session 27.

    One batched query, not one per note: the CRM history of an old contact is
    dozens of rows and almost none of them came from a suggestion.
    """
    if not note_ids:
        return {}
    rows = (await session.exec(
        select(AgentSuggestion).where(
            AgentSuggestion.resulting_id.in_(note_ids),  # type: ignore[attr-defined]
            AgentSuggestion.kind == "note",
            AgentSuggestion.resolved_action == "accepted",
        )
    )).all()
    return {r.resulting_id: (r.origin, r.resolved_via) for r in rows if r.resulting_id}


async def _get_history(
    target_type: str,
    target_id: int,
    user: User,
    session: AsyncSession,
) -> HistoryOut:
    result = await session.exec(
        select(CrmNote)
        .where(CrmNote.target_type == target_type, CrmNote.target_id == target_id)
        .order_by(CrmNote.created_at.desc())
    )
    notes = result.all()
    return HistoryOut(entries=await _notes_out(session, notes))


async def _notes_out(session: AsyncSession, notes: list[CrmNote]) -> list[NoteOut]:
    """The one place a stored note becomes a `NoteOut`, batched.

    History, edit and the follow-up tick all answer with it, so the tick's
    response cannot show a note differently from the list it was clicked in.
    """
    note_ids = [n.id for n in notes]
    follow_ups = await _open_follow_up_dates(session, note_ids)
    done = await _done_follow_ups(session, note_ids)
    provenance = await _note_provenance(session, note_ids)
    entries = []
    for n in notes:
        proposed_via, accepted_via = provenance.get(n.id, (None, None))
        open_date = follow_ups.get(n.id)
        done_due, done_at = (None, None) if open_date else done.get(n.id, (None, None))
        entries.append(NoteOut(
            id=n.id,
            content=n.content,
            follow_up_date=open_date,
            document_url=n.document_url,
            author_name=await note_author_name(session, n),
            created_at=n.created_at,
            proposed_via=proposed_via,
            accepted_via=accepted_via,
            follow_up_done_due=done_due,
            follow_up_done_at=done_at,
        ))
    return entries


async def _create_note(
    target_type: str,
    target_id: int,
    target_tenant_id: int,
    contact_name: str,
    body: NoteCreate,
    user: User,
    session: AsyncSession,
) -> NoteOut:
    note = CrmNote(
        # Notes inherit the tenant of the contact they belong to, not the
        # author's active tenant — CRM is cross-tenant (decision 2026-07-10).
        tenant_id=target_tenant_id,
        target_type=target_type,
        target_id=target_id,
        content=body.content,
        document_url=body.document_url,
        author_id=user.id,
    )
    session.add(note)
    await session.flush()  # need note.id for the follow-up task's back-reference

    if body.follow_up_date is not None:
        session.add(Task(
            tenant_id=target_tenant_id,
            owner_user_id=user.id,
            title=f"Follow up: {contact_name}",
            description=body.content,
            due_date=datetime.combine(body.follow_up_date, FOLLOW_UP_DUE_TIME),
            visibility="company",  # follow-ups were always visible to everyone
            contact_id=target_id,
            contact_type=target_type,
            crm_note_id=note.id,
        ))

    await session.commit()
    await session.refresh(note)
    # D101/D104: notes and their open follow-ups are exactly the company
    # knowledge the bot cannot see today. Best-effort — see kb_export.py.
    await kb_export.export_contact_safe(session, target_type, target_id)
    return NoteOut(
        id=note.id,
        content=note.content,
        follow_up_date=body.follow_up_date,
        document_url=note.document_url,
        author_name=user.name,
        created_at=note.created_at,
    )


async def _update_note(
    note: CrmNote,
    contact_name: str,
    body: NoteUpdate,
    user: User,
    session: AsyncSession,
) -> NoteOut:
    """Edit a note in place, keeping its follow-up task in step.

    The follow-up is not a column — it is an OPEN task pointing back here
    (Session 10, D37). So "change the date" means find that task and move it,
    "set a date" means create one where there was none, and "clear the date"
    means delete it. A COMPLETED follow-up is history and is never touched: it
    already happened, and reopening it by editing the note would rewrite the
    record of what someone did.
    """
    fields = body.model_fields_set
    if "content" in fields and body.content is not None:
        note.content = body.content
    if "document_url" in fields:
        note.document_url = body.document_url
    session.add(note)

    if "follow_up_date" in fields:
        result = await session.exec(
            select(Task).where(Task.crm_note_id == note.id, Task.completed_at == None)  # noqa: E711
        )
        open_tasks = result.all()
        if body.follow_up_date is None:
            for task in open_tasks:
                await session.delete(task)
        elif open_tasks:
            for task in open_tasks:
                task.due_date = datetime.combine(body.follow_up_date, FOLLOW_UP_DUE_TIME)
                task.description = note.content
                session.add(task)
        else:
            session.add(Task(
                tenant_id=note.tenant_id,
                owner_user_id=user.id,
                title=f"Follow up: {contact_name}",
                description=note.content,
                due_date=datetime.combine(body.follow_up_date, FOLLOW_UP_DUE_TIME),
                visibility="company",
                contact_id=note.target_id,
                contact_type=note.target_type,
                crm_note_id=note.id,
            ))
    elif "content" in fields:
        # The task's description mirrors the note it came from. Editing only the
        # text would otherwise leave the reminder quoting a sentence that no
        # longer exists anywhere.
        result = await session.exec(
            select(Task).where(Task.crm_note_id == note.id, Task.completed_at == None)  # noqa: E711
        )
        for task in result.all():
            task.description = note.content
            session.add(task)

    await session.commit()
    await session.refresh(note)
    await kb_export.export_contact_safe(session, note.target_type, note.target_id)
    return (await _notes_out(session, [note]))[0]


async def _set_follow_up_done(
    note: CrmNote, body: FollowUpState, session: AsyncSession
) -> NoteOut:
    """CRM-FU-1: tick a note's follow-up off, or reopen it. The note itself is
    never touched, let alone deleted: the tick changes `completed_at` on the
    linked task(s) and nothing else.

    Idempotent both ways, so a double click or a retry is harmless:
    - done: every OPEN follow-up of the note is completed (normally one). None
      open but one already done: nothing to do.
    - reopen: the most recently completed follow-up is opened again, unless the
      note already has an open one (two open reminders for one note would be a
      state the edit form cannot show).
    A note that never had a follow-up is a 404: there is nothing to tick.
    """
    tasks = (await session.exec(select(Task).where(Task.crm_note_id == note.id))).all()
    if not tasks:
        raise HTTPException(404, "This note has no follow-up")
    open_tasks = [t for t in tasks if t.completed_at is None]

    if body.done:
        now = datetime.utcnow()
        for task in open_tasks:
            task.completed_at = now
            session.add(task)
            await _spawn_next_recurrence(task, session)
    elif not open_tasks:
        latest = max(tasks, key=lambda t: t.completed_at)
        latest.completed_at = None
        session.add(latest)

    await session.commit()
    await session.refresh(note)
    # Open follow-ups are part of the contact's KB page (D101/D104).
    await kb_export.export_contact_safe(session, note.target_type, note.target_id)
    return (await _notes_out(session, [note]))[0]


async def detach_follow_up_tasks(
    target_type: str, target_id: int, session: AsyncSession
) -> None:
    """Free every follow-up task hanging off this contact's notes, so the notes
    can be bulk-deleted with the contact.

    Same rule as `_delete_note` one contact at a time: an OPEN follow-up dies
    with its note, a COMPLETED one keeps its history and only loses the
    back-reference. Without this, a hard delete of a contact that ever had a
    follow-up dies on `fk_tasks_crm_note_id` — and dies as a 500, because the
    bulk DELETE fires before the IntegrityError guard around commit(). Latent
    since Session 10 turned follow-ups into real tasks (D37); found in Session 19
    while cleaning up verification data.
    """
    note_ids = (await session.exec(
        select(CrmNote.id).where(
            CrmNote.target_type == target_type, CrmNote.target_id == target_id
        )
    )).all()
    if not note_ids:
        return
    result = await session.exec(select(Task).where(Task.crm_note_id.in_(note_ids)))  # type: ignore[attr-defined]
    for task in result.all():
        if task.completed_at is None:
            await session.delete(task)
        else:
            task.crm_note_id = None
            session.add(task)
    await session.flush()


async def _delete_note(note: CrmNote, session: AsyncSession) -> None:
    """Open follow-up tasks die with their note; completed ones keep their
    history but lose the back-reference (FK would otherwise block the delete).
    Explicit flush before the parent delete — SQLModel without relationship()
    definitions has no delete topology (Session 5 lesson)."""
    result = await session.exec(select(Task).where(Task.crm_note_id == note.id))
    for task in result.all():
        if task.completed_at is None:
            await session.delete(task)
        else:
            task.crm_note_id = None
            session.add(task)
    await session.flush()
    target_type, target_id = note.target_type, note.target_id
    await session.delete(note)
    await session.commit()
    await kb_export.export_contact_safe(session, target_type, target_id)


# ── Routes ───────────────────────────────────────────────────────
# CRM is cross-tenant, but "cross-tenant" never means "for everyone": every
# route below checks the contact's company against the caller's rights, like
# GET /persons/{id} does. Until CRM-FU-1 these routes only checked that the
# contact existed, so a user holding one company could read, write and delete
# the notes of a contact in the other (found 2026-12-05). 404, not 403: a
# contact you may not see reads as one that does not exist.


async def _person_or_404(person_id: int, perms: Permissions, session: AsyncSession) -> Person:
    p = await session.get(Person, person_id)
    if not p:
        raise HTTPException(404, "Person not found")
    assert_tenant_allowed(p.tenant_id, perms)
    return p


async def _company_or_404(company_id: int, perms: Permissions, session: AsyncSession) -> Company:
    company = await session.get(Company, company_id)
    if not company:
        raise HTTPException(404, "Company not found")
    assert_tenant_allowed(company.tenant_id, perms)
    return company


async def _note_or_404(
    target_type: str, target_id: int, note_id: int, session: AsyncSession
) -> CrmNote:
    note = await session.get(CrmNote, note_id)
    if not note or note.target_type != target_type or note.target_id != target_id:
        raise HTTPException(404, "Note not found")
    return note


def _person_name(p: Person) -> str:
    return f"{p.first_name} {p.last_name}".strip()


@persons_router.get("/{person_id}/history", response_model=HistoryOut)
async def get_person_history(
    person_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _person_or_404(person_id, perms, session)
    return await _get_history("person", person_id, user, session)


@persons_router.post("/{person_id}/notes", response_model=NoteOut, status_code=201)
async def add_person_note(
    person_id: int,
    body: NoteCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await _person_or_404(person_id, perms, session)
    return await _create_note("person", person_id, p.tenant_id, _person_name(p), body, user, session)


@persons_router.put("/{person_id}/notes/{note_id}", response_model=NoteOut)
async def update_person_note(
    person_id: int,
    note_id: int,
    body: NoteUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    p = await _person_or_404(person_id, perms, session)
    note = await _note_or_404("person", person_id, note_id, session)
    return await _update_note(note, _person_name(p), body, user, session)


@persons_router.put("/{person_id}/notes/{note_id}/follow-up", response_model=NoteOut)
async def set_person_follow_up_done(
    person_id: int,
    note_id: int,
    body: FollowUpState,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """CRM-FU-1: tick the note's follow-up off (`done: true`) or reopen it."""
    await _person_or_404(person_id, perms, session)
    note = await _note_or_404("person", person_id, note_id, session)
    return await _set_follow_up_done(note, body, session)


@persons_router.delete("/{person_id}/notes/{note_id}", status_code=204)
async def delete_person_note(
    person_id: int,
    note_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _person_or_404(person_id, perms, session)
    note = await _note_or_404("person", person_id, note_id, session)
    await _delete_note(note, session)


@companies_router.get("/{company_id}/history", response_model=HistoryOut)
async def get_company_history(
    company_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _company_or_404(company_id, perms, session)
    return await _get_history("company", company_id, user, session)


@companies_router.post("/{company_id}/notes", response_model=NoteOut, status_code=201)
async def add_company_note(
    company_id: int,
    body: NoteCreate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    company = await _company_or_404(company_id, perms, session)
    return await _create_note("company", company_id, company.tenant_id, company.name, body, user, session)


@companies_router.put("/{company_id}/notes/{note_id}", response_model=NoteOut)
async def update_company_note(
    company_id: int,
    note_id: int,
    body: NoteUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    company = await _company_or_404(company_id, perms, session)
    note = await _note_or_404("company", company_id, note_id, session)
    return await _update_note(note, company.name, body, user, session)


@companies_router.put("/{company_id}/notes/{note_id}/follow-up", response_model=NoteOut)
async def set_company_follow_up_done(
    company_id: int,
    note_id: int,
    body: FollowUpState,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """CRM-FU-1: tick the note's follow-up off (`done: true`) or reopen it."""
    await _company_or_404(company_id, perms, session)
    note = await _note_or_404("company", company_id, note_id, session)
    return await _set_follow_up_done(note, body, session)


@companies_router.delete("/{company_id}/notes/{note_id}", status_code=204)
async def delete_company_note(
    company_id: int,
    note_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _company_or_404(company_id, perms, session)
    note = await _note_or_404("company", company_id, note_id, session)
    await _delete_note(note, session)
