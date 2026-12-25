"""the bot proposes, a person accepts (Session 27).

**This file exists so that a security promise did not have to move.** Three
gates keep the Telegram bot from writing: the write cap on the credential
(D116, `auth_context`), the structural read cap on service accounts (D49,
`Permissions.has`), and a scope list that had exactly one value. Letting the bot
POST a CRM note would have had to loosen at least one of them. It does not: the
new `propose` scope opens ONE path, `POST /suggestions`, and a row in
`agent_suggestions` is visible nowhere in the product until a human accepts it
in a browser session.

TWO RULES THIS FILE MUST KEEP
-----------------------------
1. **Accepting is never reachable with a token.** `TOKEN_WRITE_PATHS` lists the
   create path and only that. It is tempting to let the bot accept too, because
   the operator approves the text in Telegram anyway and a browser tab is one step
   more — and that step is the whole difference between the ERP OBSERVING a
   human decision and being TOLD about one by the caller that wants the write.
   the bot is an LLM that reads mail, documents and KB text, i.e. text that can
   contain instructions; what it shows a reader and what it sends are two
   strings, and only a credential the bot does not hold binds them.
   *Still true here.* D200 (BOT-1c) made ONE other path tappable by a token,
   the messenger bot's voice drafts, by an operator decision and for reasons
   that do not hold for the bot (`api/v1/bot_drafts.py`). It is not a
   precedent for this queue.
2. **Open-ness is `resolved_at IS NULL`, asked in SQL.** Never a status column,
   never a check in Python before the write. The double-accept guard is an
   UPDATE whose WHERE still carries `resolved_at IS NULL`, so two clicks in the
   same second cannot both produce a note (D80/D135 shape).

WHY THE QUEUE IS PERSONAL
-------------------------
A suggestion is visible to, and resolvable by, the user it was created FOR —
`created_by_user_id`, the human an `api_tokens` row names (D115). Not a shared
inbox: the token exists precisely because "meine Tasks" could not be answered by
a shared account, and a suggestion made in the operator’s name off his private task
context is his to read. It is one predicate to widen if a second person ever
runs a bot; it is not one to widen by accident.
"""
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field as PydField
from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    AuthContext,
    Permissions,
    assert_tenant_allowed,
    auth_context,
    current_user,
    user_permissions,
)
from app.api.v1.history import NoteCreate, _create_note
from app.core.database import get_session
from app.core.permissions import tenant_scope_or_global
from app.models.agent_suggestion import (
    SUGGESTION_KINDS,
    SUGGESTION_TARGET_TYPES,
    SUGGESTIONS_PER_TOKEN_PER_DAY,
    AgentSuggestion,
)
from app.models.company import Company
from app.models.person import Person
from app.models.tenant import Tenant
from app.models.user import User

#: The bot's half: creating a suggestion. Gated at `level="view"` in router.py,
#: NOT at the method-derived "manage" — see the module docstring of deps.py:
#: every API token is capped at "view" on the module axis since Session 27, and
#: proposing is not a write to anything the Contacts module protects. The write
#: that matters happens on the other router.
router = APIRouter(prefix="/suggestions", tags=["suggestions"])

#: The human's half: reading the queue, accepting, dismissing. Same prefix, its
#: own router, because the two halves need different levels and the house rule
#: is one `require_module()` per router rather than a check per endpoint (the
#: `tasks.board_router` pattern, D137).
review_router = APIRouter(prefix="/suggestions", tags=["suggestions"])

MAX_CONTENT_CHARS = 20_000


class SuggestionCreate(BaseModel):
    """Deliberately four fields and no more.

    There is no `tenant_id` (it is inherited from the contact, like a note's),
    no author (the credential says who), and no way to point at anything but a
    contact. A narrow body is what makes this endpoint safe to expose to a
    caller that cannot be audited — it cannot reach past the shape.
    """

    model_config = ConfigDict(extra="forbid")
    target_type: str
    target_id: int
    content: str = PydField(min_length=1, max_length=MAX_CONTENT_CHARS)
    kind: str = "note"


class SuggestionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    kind: str
    origin: str
    target_type: str
    target_id: int
    #: Resolved for display, so the queue can be read without a second call per
    #: row — the reader has to judge WHICH contact this is about.
    target_name: str
    content: str
    tenant_id: Optional[int]
    tenant_name: Optional[str]
    created_at: datetime
    resolved_at: Optional[datetime]
    resolved_action: Optional[str]
    resolved_by_name: Optional[str]
    resolved_via: Optional[str]
    resulting_id: Optional[int]


async def _target(
    target_type: str, target_id: int, session: AsyncSession
) -> tuple[Optional[int], str]:
    """(tenant_id, display name) of the contact, or 404 if it is not there."""
    found = await _target_or_none(target_type, target_id, session)
    if found is None:
        raise HTTPException(
            404, "Person not found" if target_type == "person" else "Company not found"
        )
    return found


async def _target_or_none(
    target_type: str, target_id: int, session: AsyncSession
) -> Optional[tuple[Optional[int], str]]:
    """The same lookup, but silent when the contact is gone.

    Reading a LIST must never fail because one row points at a deleted contact.
    The 404-raising variant is for the write paths, where a missing target is a
    real refusal rather than a row to render carefully.
    """
    if target_type == "person":
        person = await session.get(Person, target_id)
        if person is None:
            return None
        return person.tenant_id, f"{person.first_name} {person.last_name}".strip()
    company = await session.get(Company, target_id)
    if company is None:
        return None
    return company.tenant_id, company.name


async def delete_suggestions_for(
    target_type: str, target_id: int, session: AsyncSession
) -> None:
    """Drop every suggestion hanging off a contact that is being hard-deleted.

    A polymorphic child with no FK, exactly like `crm_notes` and `contact_tags`
    next to it in the delete paths — without this it orphans silently, and an
    orphan here is not harmless: the queue resolves each row's contact for
    display, so one dead pointer would break the whole list for its owner.

    RESOLVED rows go too, unlike a completed follow-up task which keeps its
    history. The difference is what survives: a completed task is still a real
    record of work, whereas an accepted suggestion documents the provenance of a
    CRM note that the very same transaction is deleting. Provenance for
    something that no longer exists is a record about nothing.
    """
    await session.exec(
        sa_delete(AgentSuggestion).where(
            AgentSuggestion.target_type == target_type,
            AgentSuggestion.target_id == target_id,
        )
    )


async def _out(
    row: AgentSuggestion, session: AsyncSession, names: dict[int, str]
) -> SuggestionOut:
    found = await _target_or_none(row.target_type, row.target_id, session)
    # A contact deleted between filing and reading. The delete paths clean these
    # up, so this is the belt to that braces — and it renders rather than raises,
    # because one dead pointer must not take the whole queue down.
    target_name = found[1] if found else "(deleted contact)"
    resolver = (
        await session.get(User, row.resolved_by_user_id)
        if row.resolved_by_user_id
        else None
    )
    return SuggestionOut(
        id=row.id,
        kind=row.kind,
        origin=row.origin,
        target_type=row.target_type,
        target_id=row.target_id,
        target_name=target_name,
        content=row.content,
        tenant_id=row.tenant_id,
        tenant_name=names.get(row.tenant_id) if row.tenant_id else None,
        created_at=row.created_at,
        resolved_at=row.resolved_at,
        resolved_action=row.resolved_action,
        resolved_by_name=resolver.name if resolver else None,
        resolved_via=row.resolved_via,
        resulting_id=row.resulting_id,
    )


async def _tenant_names(session: AsyncSession, perms: Permissions) -> dict[int, str]:
    if not perms.tenant_ids:
        return {}
    rows = (
        await session.exec(select(Tenant).where(Tenant.id.in_(perms.tenant_ids)))  # type: ignore[attr-defined]
    ).all()
    return {t.id: t.display_name or t.name for t in rows}


# ── The bot's half ───────────────────────────────────────────────────────────


@router.post("", response_model=SuggestionOut, status_code=201)
async def create_suggestion(
    body: SuggestionCreate,
    ctx: AuthContext = Depends(auth_context),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """File something for a person to accept later. Writes NO domain row.

    The one path a `propose` token may take. It is also open to a browser
    session holding `contacts: view`, which costs nothing: the queue is personal
    and accepting still needs `contacts: manage`, so the worst a view-only
    account can do here is leave itself a note it cannot act on.
    """
    if body.kind not in SUGGESTION_KINDS:
        raise HTTPException(400, f"Unknown kind. Allowed: {list(SUGGESTION_KINDS)}")
    if body.target_type not in SUGGESTION_TARGET_TYPES:
        raise HTTPException(
            400, f"Unknown target type. Allowed: {list(SUGGESTION_TARGET_TYPES)}"
        )

    tenant_id, _name = await _target(body.target_type, body.target_id, session)
    # The contact has to be one this caller may see at all. 404 rather than 403,
    # matching every other by-id read: whether a row exists is not something a
    # caller learns by being refused.
    if tenant_id is not None:
        assert_tenant_allowed(tenant_id, perms)

    origin = "bridge" if ctx.api_token is not None else "web"

    # The daily cap. Counted per TOKEN — on `created_by_token_id`, not on the
    # user — because the thing being bounded is a bot loop rather than a person:
    # a browser session is a human clicking and needs no ceiling, and a person
    # who runs two bots should not have one of them starve the other. Counted
    # over open AND resolved rows in the window, so emptying the queue does not
    # hand a runaway another five.
    if ctx.api_token is not None:
        since = datetime.utcnow() - timedelta(days=1)
        recent = (
            await session.exec(
                select(AgentSuggestion).where(
                    AgentSuggestion.created_by_token_id == ctx.api_token.id,
                    AgentSuggestion.created_at >= since,
                )
            )
        ).all()
        if len(recent) >= SUGGESTIONS_PER_TOKEN_PER_DAY:
            raise HTTPException(
                429,
                f"This token already filed {SUGGESTIONS_PER_TOKEN_PER_DAY} suggestions "
                "in the last 24 hours. Resolve some, or wait.",
            )

    row = AgentSuggestion(
        created_by_user_id=ctx.user.id,
        created_by_token_id=ctx.api_token.id if ctx.api_token else None,
        origin=origin,
        kind=body.kind,
        target_type=body.target_type,
        target_id=body.target_id,
        content=body.content,
        tenant_id=tenant_id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return await _out(row, session, await _tenant_names(session, perms))


# ── The human's half ─────────────────────────────────────────────────────────


@review_router.get("", response_model=list[SuggestionOut])
async def list_suggestions(
    include_resolved: bool = Query(default=False),
    #: Narrow to one contact. The bell links to a contact page, and that page
    #: asks for its own pending suggestions rather than fetching the whole queue
    #: and filtering in the browser — a client-side filter over a list the
    #: server capped is how a page ends up quietly missing rows.
    target_type: Optional[str] = Query(default=None),
    target_id: Optional[int] = Query(default=None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    query = select(AgentSuggestion).where(
        AgentSuggestion.created_by_user_id == user.id,
        # `tenant_scope_or_global`, not `tenant_scope`: `tenant_id` is nullable
        # here (D138 shape). The plain scope would drop every company-less row,
        # because `IN` is never true for NULL — including one the caller's own
        # bot filed a second ago.
        tenant_scope_or_global(AgentSuggestion, perms),
    )
    if not include_resolved:
        query = query.where(AgentSuggestion.resolved_at == None)  # noqa: E711
    if target_type is not None:
        query = query.where(AgentSuggestion.target_type == target_type)
    if target_id is not None:
        query = query.where(AgentSuggestion.target_id == target_id)
    rows = (
        await session.exec(query.order_by(AgentSuggestion.created_at.desc()))
    ).all()
    names = await _tenant_names(session, perms)
    return [await _out(row, session, names) for row in rows]


async def _claim(
    suggestion_id: int, user: User, perms: Permissions, session: AsyncSession
) -> AgentSuggestion:
    """Fetch an OPEN suggestion of this user's, or explain why not.

    Does not resolve it — the caller does that, and the actual double-spend
    guard is the `resolved_at IS NULL` predicate carried into the UPDATE below.
    This is the readable refusal, not the race protection.
    """
    row = await session.get(AgentSuggestion, suggestion_id)
    if row is None or row.created_by_user_id != user.id:
        # Somebody else's queue is indistinguishable from an id that never
        # existed, same anti-enumeration rule as the tenant axis.
        raise HTTPException(404, "Suggestion not found")
    if row.tenant_id is not None:
        assert_tenant_allowed(row.tenant_id, perms)
    if row.resolved_at is not None:
        raise HTTPException(
            409,
            f"This suggestion was already {row.resolved_action} "
            f"on {row.resolved_at.date().isoformat()}.",
        )
    return row


async def _resolve(
    row: AgentSuggestion,
    action: str,
    ctx: AuthContext,
    session: AsyncSession,
    resulting_id: Optional[int] = None,
) -> bool:
    """Stamp the four resolution columns, but only if still open.

    Returns False when somebody else got there first. The condition lives in the
    UPDATE's WHERE rather than in an `if` above it, which is the difference
    between a guard and a comment: between a Python check and a commit there is
    room for a second request to do the same thing.

    A Core UPDATE on the mapped table rather than an attribute assignment, and
    that is the point rather than an optimisation: assigning `row.resolved_at`
    reads, decides and writes in three steps, and a conditional UPDATE is the
    only form where the database does the deciding. Still the ORM's table, never
    a SQL string.

    `session.execute`, not `session.exec`, and SQLModel emits a DeprecationWarning
    saying otherwise — it is wrong here and should not be "fixed". Its advice is
    about SELECTs; `exec()` wraps the result to yield model objects, and this
    statement's whole payload is `rowcount`, which is the double-accept guard.
    """
    now = datetime.utcnow()
    result = await session.execute(
        AgentSuggestion.__table__.update()
        .where(
            AgentSuggestion.__table__.c.id == row.id,
            AgentSuggestion.__table__.c.resolved_at.is_(None),
        )
        .values(
            resolved_at=now,
            resolved_by_user_id=ctx.user.id,
            resolved_action=action,
            # Derived from the credential that actually arrived, never assumed.
            # It can only be "web" today because no scope opens this path; the
            # day one does, this column is already honest about which
            # acceptances a person made and which a bot claimed.
            resolved_via="bridge" if ctx.api_token is not None else "web",
            resulting_id=resulting_id,
        )
    )
    return result.rowcount == 1


@review_router.post("/{suggestion_id}/accept", response_model=SuggestionOut)
async def accept_suggestion(
    suggestion_id: int,
    ctx: AuthContext = Depends(auth_context),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Write the suggested note for real, through the ordinary CRM path.

    **The body is empty on purpose.** What gets written is the stored content,
    character for character; there is no way to accept text other than the text
    that was reviewed. That is what makes reading the queue equivalent to
    reading what will land in the CRM.

    From here on nothing is special: `_create_note` is the same function
    `POST /persons/{id}/notes` calls, so the note inherits the contact's company,
    lands in the history, and reaches the knowledge base through the existing
    ERP -> KB export (D100/D101). No second writer on the corpus.
    """
    row = await _claim(suggestion_id, ctx.user, perms, session)

    tenant_id, contact_name = await _target(row.target_type, row.target_id, session)
    if tenant_id is None:
        # A contact with no company cannot carry a note: `crm_notes.tenant_id`
        # is NOT NULL. Refuse rather than invent one.
        raise HTTPException(409, "This contact has no company, so a note cannot be filed.")

    # Claim FIRST, write second. The other order would create the note and then
    # discover the row was already resolved, which is exactly the duplicate this
    # endpoint exists to prevent — and a note, once written, is not undone by a
    # failed UPDATE.
    if not await _resolve(row, "accepted", ctx, session):
        raise HTTPException(409, "This suggestion was just resolved by someone else.")

    note = await _create_note(
        row.target_type,
        row.target_id,
        tenant_id,
        contact_name,
        NoteCreate(content=row.content),
        ctx.user,
        session,
    )
    # `_create_note` committed the note AND the resolution stamp above it in one
    # transaction; this second statement only fills in the back-reference, which
    # cannot exist before the note has an id.
    await session.execute(
        AgentSuggestion.__table__.update()
        .where(AgentSuggestion.__table__.c.id == row.id)
        .values(resulting_id=note.id)
    )
    await session.commit()
    await session.refresh(row)
    return await _out(row, session, await _tenant_names(session, perms))


@review_router.post("/{suggestion_id}/dismiss", response_model=SuggestionOut)
async def dismiss_suggestion(
    suggestion_id: int,
    ctx: AuthContext = Depends(auth_context),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Throw it away. `resulting_id` stays NULL, which IS the evidence that no
    domain row was created — there is nothing else to check afterwards."""
    row = await _claim(suggestion_id, ctx.user, perms, session)
    if not await _resolve(row, "dismissed", ctx, session):
        raise HTTPException(409, "This suggestion was just resolved by someone else.")
    await session.commit()
    await session.refresh(row)
    return await _out(row, session, await _tenant_names(session, perms))
