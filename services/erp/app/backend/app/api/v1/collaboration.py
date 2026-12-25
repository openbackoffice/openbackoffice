"""Collaboration: channels, posts, pinned resources, the in-channel assistant.

Session 22-A (2026-07-31). the operator’s direction change: no separate service, no
buzz.xyz adoption — one hub, one login, one rights model, channels standing next
to the data they are about.

Tenant axis (scope-sync point 1, both shapes at once):
    tenant_id IS NULL   global channel, spans both companies
    tenant_id = <id>    company channel, visible only to holders of that company
Every list query is that union, and the by-id read applies
`assert_tenant_allowed` — a company channel of a company the caller does not
hold is 404, indistinguishable from "does not exist", like everywhere else.

Rights axis (scope-sync point 4):
    open channel     visible to everyone holding the module; the membership row
                     is created lazily on first read and exists only to carry
                     `last_read_at` and `muted`
    private channel  the membership row IS the grant; a non-member gets 403

An app admin is NOT exempt from that 403. They may JOIN any channel (adding a
membership row, which everyone in the member list can see) — but there is no
invisible read. A private channel an admin can quietly open is not private, and
with three directors the honest version is worth more than the escape hatch.

Polling, not websockets (scope-sync point 5, the operator explicitly): `GET
/channels/{id}/posts?since=<iso>` returns everything created after a timestamp,
which is the whole real-time story for a three-person team.

Route order: literal paths before `/{channel_id}` — FastAPI matches in
registration order (architecture.md rule).
"""
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field as PydField, field_validator
from sqlalchemy import func, or_
from sqlmodel import delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1 import kb as kb_api
from app.api.v1 import mail as mail_api
from app.api.v1.deps import (
    Permissions,
    admin_user,
    assert_tenant_allowed,
    current_user,
    user_permissions,
)
from app.core.database import get_session
from app.core.permissions import MODULES
from app.models.booking import Booking
from app.models.collaboration import (
    AUTHOR_KINDS,
    CHANNEL_CONTEXT_TYPES,
    MEMBERSHIP_ROLES,
    RESOURCE_ENTITY_TYPES,
    RESOURCE_KINDS,
    Channel,
    ChannelKbChunk,
    ChannelMembership,
    ChannelPost,
    ChannelResource,
)
from app.models.company import Company
from app.models.incoming_invoice import IncomingInvoice
from app.models.invoice import Invoice
from app.models.mail import Mail
from app.models.person import Person
from app.models.project import Project
from app.models.property import Property
from app.models.task import Task
from app.models.tenant import Tenant
from app.models.user import User
from app.services import (
    channel_context, channel_kb_index, collaboration_ai, instance_values, screenshots,
)
from app.services.ai_provider import TASK_COLLABORATION_CHAT, resolve
from app.services.knowledge import knowledge_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/channels", tags=["collaboration"])

#: entity_type -> model, for validating a context anchor or an entity resource.
#: Staff records are absent on purpose (see models/collaboration.py).
ENTITY_MODELS = {
    "booking": Booking,
    "property": Property,
    "project": Project,
    "invoice": Invoice,
    # The SUPPLIER bill, as opposed to `invoice` above, which is the one we
    # send. Missing until the Durchspiel of 2026-08-15 — and it is the document
    # the whole FB10 scan chain exists to produce, so "we should talk about this
    # bill" had no way to point at it.
    "incoming_invoice": IncomingInvoice,
    "person": Person,
    "company": Company,
    "task": Task,
}

#: entity_type -> the module that owns its direct GET route. Mirrors the wiring
#: in `router.py`, which stays the single map of route -> module; this table is
#: the same statement for rows reached by pinning instead of by URL.
#:
#: It exists because of D-B2e (2026-08-06). Reading a pin is deliberately NOT
#: filtered per reader — pinning is sharing, the same trade D148 already made for
#: knowledge files — and that decision only holds up if the PIN is a gate. It was
#: half a gate: `_validate_entity` checked the company and not the module, so an
#: account holding Streams and one company could pin that company's invoice
#: without holding Finance and read its total back out of the assistant.
#: Measured before the fix: `GET /invoices/29` -> 403 "No access to the Finance
#: module", `POST /channels/12/resources` with the same id -> 201.
#:
#: A missing key here would be a silent hole, so `_validate_entity` refuses an
#: entity type it cannot map rather than waving it through — a new pinnable type
#: has to name its module or it does not pin at all.
#:
#: The two KB entries are `kind` values, not entity types — `_validate_entity`
#: never sees them — but they live in this table rather than in a second
#: mechanism beside it, because the statement is the same one: what a pin
#: references names the module that owns its direct route (SEC-B-18, FB6).
#: `/kb/*` has answered 403 without `knowledge` since D63; the pin, the branch
#: map and the mail draft stayed open, measured on 2026-08-06 with an account
#: holding mail+collaboration+contacts and no knowledge: `/kb/search` 403, but
#: `GET /channels/kb-branches` 200, pin `kb`/`kb_branch` 201, and
#: `POST /mail/{id}/ai-draft` returned the file CONTENT. A surface that does
#: not offer something is not a permission — the sentence from CLAUDE.md §4,
#: this time about a request parameter instead of a route.
ENTITY_MODULES = {
    "booking": "rentals",
    "property": "rentals",
    "project": "board",
    "invoice": "finance",
    "incoming_invoice": "finance",
    "person": "contacts",
    "company": "contacts",
    "task": "dashboard",
    "kb": "knowledge",
    "kb_branch": "knowledge",
}

#: How many posts a poll returns at most, and how many the assistant reads.
POST_PAGE_LIMIT = 200


# ── Schemas ──────────────────────────────────────────────────────────────────

class ChannelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = PydField(min_length=1, max_length=120)
    #: None = global channel spanning both companies. Explicit, not defaulted to
    #: the active company: "which company is this about" is the first question a
    #: channel answers, and "both" has to be sayable.
    tenant_id: Optional[int] = None
    description: Optional[str] = None
    is_private: bool = False
    context_type: Optional[str] = None
    context_ref: Optional[int] = None
    #: Extra members at create time. The creator is always a channel admin.
    member_user_ids: list[int] = []

    @field_validator("context_type")
    @classmethod
    def _check_context_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in CHANNEL_CONTEXT_TYPES:
            raise ValueError(f"context_type must be one of {sorted(CHANNEL_CONTEXT_TYPES)}")
        return v


class ChannelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = PydField(default=None, min_length=1, max_length=120)
    description: Optional[str] = None
    is_private: Optional[bool] = None
    context_type: Optional[str] = None
    context_ref: Optional[int] = None
    #: True archives, False re-opens. `archived_at` itself is never client-set.
    archived: Optional[bool] = None
    #: tenant_id is absent on purpose: moving a channel between companies would
    #: silently change who can read every post already in it.

    @field_validator("context_type")
    @classmethod
    def _check_context_type(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v not in CHANNEL_CONTEXT_TYPES:
            raise ValueError(f"context_type must be one of {sorted(CHANNEL_CONTEXT_TYPES)}")
        return v


class ChannelOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: Optional[int]
    tenant_name: Optional[str]
    name: str
    description: Optional[str]
    is_private: bool
    context_type: Optional[str]
    context_ref: Optional[int]
    created_by_user_id: Optional[int]
    created_at: datetime
    archived_at: Optional[datetime]
    #: The caller's own relationship to this channel.
    is_member: bool
    membership_role: Optional[str]
    muted: bool
    pinned: bool
    last_read_at: Optional[datetime]
    unread_count: int
    post_count: int
    last_post_at: Optional[datetime]


class MembershipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    role: str = "member"

    @field_validator("role")
    @classmethod
    def _check_role(cls, v: str) -> str:
        if v not in MEMBERSHIP_ROLES:
            raise ValueError(f"role must be one of {sorted(MEMBERSHIP_ROLES)}")
        return v


class MembershipUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    muted: Optional[bool] = None
    #: Per-user favourite; a pinned channel sorts to the top of THIS user list.
    pinned: Optional[bool] = None
    #: Explicit timestamp for "read up to here"; omitted means now.
    last_read_at: Optional[datetime] = None


class MembershipOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int
    user_name: Optional[str]
    role: str
    muted: bool
    pinned: bool
    last_read_at: Optional[datetime]
    joined_at: datetime


class PostIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body_md: str = PydField(min_length=1)
    parent_id: Optional[int] = None


class PostUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body_md: str = PydField(min_length=1)


class PostOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    channel_id: int
    author_user_id: Optional[int]
    #: "(removed user)" when a human author was purged — never the assistant.
    author_name: Optional[str]
    author_kind: str
    #: None once deleted; `deleted` says why it is empty.
    body_md: Optional[str]
    parent_id: Optional[int]
    created_at: datetime
    edited_at: Optional[datetime]
    deleted: bool


class PostCreated(BaseModel):
    model_config = ConfigDict(extra="forbid")
    post: PostOut
    #: The post summons the assistant (`@the bot`). The client then calls
    #: POST /channels/{id}/assistant. Deliberately two calls: the human's
    #: message must land at typing speed and must survive an LLM outage, and
    #: the RULE for what counts as a summons still lives in the backend.
    assistant_requested: bool


class ResourceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    label: str = PydField(min_length=1, max_length=200)
    ref: Optional[str] = None
    body: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[int] = None
    post_id: Optional[int] = None

    @field_validator("kind")
    @classmethod
    def _check_kind(cls, v: str) -> str:
        if v not in RESOURCE_KINDS:
            raise ValueError(f"kind must be one of {sorted(RESOURCE_KINDS)}")
        return v


class ResourceOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    channel_id: int
    post_id: Optional[int]
    kind: str
    label: str
    ref: Optional[str]
    body: Optional[str]
    entity_type: Optional[str]
    entity_id: Optional[int]
    created_by_user_id: Optional[int]
    created_at: datetime
    # kind='kb_branch' only (Session 22-C). Null everywhere else rather than
    # absent, so the panel renders one component for every kind.
    index_state: Optional[str] = None
    index_files_total: Optional[int] = None
    index_files_done: Optional[int] = None
    index_chunks: Optional[int] = None
    index_error: Optional[str] = None
    indexed_at: Optional[datetime] = None


class BranchOut(BaseModel):
    """One pinnable knowledge-base branch, for the picker (D146)."""

    model_config = ConfigDict(extra="forbid")
    kind: str
    value: str
    label: str
    path: str
    file_count: int
    tenants: list[str] = []
    curated: bool = False
    depth: int = 0
    #: `"<kind>:<value>"` — what the client sends back as `ref`. Precomputed so
    #: the encoding lives in one place instead of being reassembled in TypeScript.
    ref: str


class AssistantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: The question. When omitted, the triggering post's text is used.
    question: Optional[str] = None
    #: The post that summoned the assistant; the answer threads under it.
    trigger_post_id: Optional[int] = None


# ── Access helpers ───────────────────────────────────────────────────────────

async def _membership(
    channel_id: int, user_id: int, session: AsyncSession
) -> Optional[ChannelMembership]:
    return (
        await session.exec(
            select(ChannelMembership).where(
                ChannelMembership.channel_id == channel_id,
                ChannelMembership.user_id == user_id,
            )
        )
    ).first()


async def _load_channel(
    channel_id: int,
    user: User,
    perms: Permissions,
    session: AsyncSession,
) -> tuple[Channel, Optional[ChannelMembership]]:
    """Fetch a channel the caller may read, plus their membership row if any.

    404 for "does not exist" and for a company the caller may not hold — those
    two must be indistinguishable. 403 for a private channel: there the caller
    is allowed to know it exists (the id was valid) but not to read it, and
    saying so is what lets the UI offer "ask to be added" instead of pretending
    the channel is a typo.
    """
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    if channel.tenant_id is not None:
        assert_tenant_allowed(channel.tenant_id, perms)
    membership = await _membership(channel_id, user.id, session)
    if channel.is_private and membership is None:
        raise HTTPException(403, "This channel is private")
    return channel, membership


def _assert_writable(channel: Channel) -> None:
    if channel.archived_at is not None:
        raise HTTPException(409, "This channel is archived. Re-open it to post again.")


async def _may_administer(
    channel: Channel,
    membership: Optional[ChannelMembership],
    user: User,
) -> bool:
    """Who may rename, archive or change the membership of a channel.

    Channel admins (the creator, plus anyone they promote) and app admins. The
    app admin is here so a channel cannot strand — see the module docstring for
    why that does NOT extend to reading.
    """
    if user.role == "admin":
        return True
    if membership is not None and membership.role == "admin":
        return True
    return channel.created_by_user_id == user.id


async def _ensure_membership(
    channel: Channel, user: User, session: AsyncSession
) -> ChannelMembership:
    """Lazily create the row that carries `last_read_at` for an open channel."""
    row = await _membership(channel.id, user.id, session)
    if row is None:
        row = ChannelMembership(channel_id=channel.id, user_id=user.id, role="member")
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return row


async def _validate_entity(
    entity_type: str,
    entity_id: int,
    user: User,
    perms: Permissions,
    session: AsyncSession,
    *,
    field_name: str,
) -> None:
    """The referenced row must exist and be one the caller may already see.

    **Both axes, in the order the direct route applies them** (D-B2e): the module
    first, answering 403 like `require_module` does, then the company, answering
    404 like `assert_tenant_allowed` does. Getting that order wrong would swap
    the two messages and turn "you lack Finance" into "no such invoice".

    This is the gate the whole assistant rests on. Reading a pinned resource is
    deliberately not filtered per reader — pinning is sharing (D148, extended to
    ERP rows by the operator on 2026-08-06) — which means everything a channel can
    disclose has to be stopped HERE or not at all. The company half has been here
    since 22-A; the module half was missing, and Teil A's "pinning is
    rights-checked" reading of it was measured against rows of a company the
    probe did not hold, so it only ever tested the half that worked.

    Without either half this endpoint would also be an existence oracle for rows
    behind the tenant axis, and a way to smuggle another user's private task into
    a shared channel by id.
    """
    model = ENTITY_MODELS.get(entity_type)
    if model is None:
        raise HTTPException(422, f"{field_name} must be one of {sorted(ENTITY_MODELS)}")
    module = ENTITY_MODULES.get(entity_type)
    if module is None:
        # A pinnable type with no module named above. Refused rather than
        # allowed, so adding a type to ENTITY_MODELS and forgetting this table
        # fails loudly instead of opening a door.
        raise HTTPException(422, f"{field_name} cannot be linked")
    if not perms.has(module, "view"):
        raise HTTPException(403, f"No access to the {MODULES[module]} module")
    row = await session.get(model, entity_id)
    if row is None:
        raise HTTPException(422, f"Linked {entity_type} not found")
    tenant_id = getattr(row, "tenant_id", None)
    if tenant_id is not None:
        assert_tenant_allowed(tenant_id, perms)
    if entity_type == "booking":
        # A booking carries no `tenant_id` of its own — its company comes from
        # the property it hangs off, exactly as `_require_booking` resolves it.
        # Without this a booking of a company the caller may not hold would pin
        # cleanly, because `getattr(row, "tenant_id", None)` is None above.
        prop = await session.get(Property, row.property_id)
        if prop is None:
            raise HTTPException(422, "Linked booking not found")
        assert_tenant_allowed(prop.tenant_id, perms)
    # D147, settled in 24-PRE-2 rather than left open: a private task may be
    # pinned BY ITS OWNER and by nobody else.
    #
    # The half that looks like a leak and is not: once pinned, the resource
    # LABEL — a snapshot of the title, taken at pin time (D133) — is readable by
    # everyone in the channel. That is the same trade D148 named out loud for
    # knowledge files: pinning is sharing. The owner is the only person who can
    # perform it, they did it deliberately, and the frontend says so before they
    # confirm.
    #
    # What does NOT become visible is the task. `entityHref` sends a reader to
    # `/board`, which lists what that reader may see, so a private task stays
    # absent there. Nothing about this resource opens a second door onto it.
    #
    # Deleting these two lines would let anyone pin anyone's private task by
    # guessing an id, which is a title-disclosure oracle over the whole table.
    if entity_type == "task" and row.visibility == "private" and row.owner_user_id != user.id:
        raise HTTPException(403, "That task is private")


# ── Serialisation ────────────────────────────────────────────────────────────

async def _unread_counts(
    channel_ids: list[int],
    read_marks: dict[int, Optional[datetime]],
    user_id: int,
    session: AsyncSession,
) -> dict[int, int]:
    """Posts per channel the caller has not seen. Own posts never count."""
    if not channel_ids:
        return {}
    conditions = []
    for channel_id in channel_ids:
        mark = read_marks.get(channel_id)
        if mark is None:
            conditions.append(ChannelPost.channel_id == channel_id)
        else:
            conditions.append(
                (ChannelPost.channel_id == channel_id) & (ChannelPost.created_at > mark)
            )
    query = (
        select(ChannelPost.channel_id, func.count())
        .where(
            or_(*conditions),
            ChannelPost.deleted_at == None,  # noqa: E711
            or_(
                ChannelPost.author_user_id != user_id,
                ChannelPost.author_user_id == None,  # noqa: E711
            ),
        )
        .group_by(ChannelPost.channel_id)
    )
    return {row[0]: int(row[1]) for row in (await session.exec(query)).all()}


async def _post_stats(
    channel_ids: list[int], session: AsyncSession
) -> dict[int, tuple[int, Optional[datetime]]]:
    if not channel_ids:
        return {}
    query = (
        select(
            ChannelPost.channel_id,
            func.count(),
            func.max(ChannelPost.created_at),
        )
        .where(
            ChannelPost.channel_id.in_(channel_ids),  # type: ignore[attr-defined]
            ChannelPost.deleted_at == None,  # noqa: E711
        )
        .group_by(ChannelPost.channel_id)
    )
    return {row[0]: (int(row[1]), row[2]) for row in (await session.exec(query)).all()}


def _channel_out(
    channel: Channel,
    tenant_name: Optional[str],
    membership: Optional[ChannelMembership],
    unread: int,
    post_count: int,
    last_post_at: Optional[datetime],
) -> ChannelOut:
    return ChannelOut(
        id=channel.id,
        tenant_id=channel.tenant_id,
        tenant_name=tenant_name,
        name=channel.name,
        description=channel.description,
        is_private=channel.is_private,
        context_type=channel.context_type,
        context_ref=channel.context_ref,
        created_by_user_id=channel.created_by_user_id,
        created_at=channel.created_at,
        archived_at=channel.archived_at,
        is_member=membership is not None,
        membership_role=membership.role if membership else None,
        muted=bool(membership.muted) if membership else False,
        pinned=bool(membership.pinned) if membership else False,
        last_read_at=membership.last_read_at if membership else None,
        unread_count=unread,
        post_count=post_count,
        last_post_at=last_post_at,
    )


def _post_out(
    post: ChannelPost, author_names: dict[int, str], assistant_name: str,
) -> PostOut:
    deleted = post.deleted_at is not None
    if post.author_kind == "ai":
        author_name = assistant_name
    elif post.author_user_id is None:
        # A human author whose account was purged. `author_kind` is what keeps
        # this from reading as an assistant post — see models/collaboration.py.
        author_name = "(removed user)"
    else:
        author_name = author_names.get(post.author_user_id)
    return PostOut(
        id=post.id,
        channel_id=post.channel_id,
        author_user_id=post.author_user_id,
        author_name=author_name,
        author_kind=post.author_kind,
        body_md=None if deleted else post.body_md,
        parent_id=post.parent_id,
        created_at=post.created_at,
        edited_at=post.edited_at,
        deleted=deleted,
    )


async def _author_names(posts: list[ChannelPost], session: AsyncSession) -> dict[int, str]:
    ids = {p.author_user_id for p in posts if p.author_user_id is not None}
    if not ids:
        return {}
    rows = (await session.exec(select(User).where(User.id.in_(ids)))).all()  # type: ignore[attr-defined]
    return {u.id: u.name for u in rows}


def _resource_out(row: ChannelResource) -> ResourceOut:
    return ResourceOut(
        id=row.id,
        channel_id=row.channel_id,
        post_id=row.post_id,
        kind=row.kind,
        label=row.label,
        ref=row.ref,
        body=row.body,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        created_by_user_id=row.created_by_user_id,
        created_at=row.created_at,
        index_state=row.index_state,
        index_files_total=row.index_files_total,
        index_files_done=row.index_files_done,
        index_chunks=row.index_chunks,
        index_error=row.index_error,
        indexed_at=row.indexed_at,
    )


# ── Channels ─────────────────────────────────────────────────────────────────

@router.get("", response_model=list[ChannelOut])
async def list_channels(
    include_archived: bool = Query(default=False),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Every channel the caller may read, newest activity first.

    The tenant clause is the union described in the module docstring, applied
    unconditionally — a "holds every company, skip the filter" shortcut is the
    forgotten branch this project keeps warning about.
    """
    query = select(Channel).where(
        or_(
            Channel.tenant_id == None,  # noqa: E711  global channels
            Channel.tenant_id.in_(perms.tenant_ids or {-1}),  # type: ignore[attr-defined]
        )
    )
    if not include_archived:
        query = query.where(Channel.archived_at == None)  # noqa: E711
    channels = (await session.exec(query)).all()

    memberships = {
        m.channel_id: m
        for m in (
            await session.exec(
                select(ChannelMembership).where(ChannelMembership.user_id == user.id)
            )
        ).all()
    }
    # Private channels the caller is not in never appear — the 403 on the by-id
    # route tells someone with a link that it exists; the list must not.
    visible = [c for c in channels if not c.is_private or c.id in memberships]

    ids = [c.id for c in visible]
    stats = await _post_stats(ids, session)
    unread = await _unread_counts(
        ids,
        {cid: memberships[cid].last_read_at if cid in memberships else None for cid in ids},
        user.id,
        session,
    )
    tenants = {t.id: t.display_name for t in (await session.exec(select(Tenant))).all()}

    out = []
    for channel in visible:
        count, last_at = stats.get(channel.id, (0, None))
        out.append(
            _channel_out(
                channel,
                tenants.get(channel.tenant_id) if channel.tenant_id else None,
                memberships.get(channel.id),
                unread.get(channel.id, 0),
                count,
                last_at,
            )
        )
    # Liveliest first, and a channel nobody has posted in yet sorts by its own
    # creation date rather than falling to the bottom forever.
    out.sort(key=lambda c: c.last_post_at or c.created_at, reverse=True)
    return out


@router.post("", response_model=ChannelOut, status_code=201)
async def create_channel(
    body: ChannelIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    if body.tenant_id is not None:
        if not await session.get(Tenant, body.tenant_id):
            raise HTTPException(404, "Company not found")
        if not perms.may_use_tenant(body.tenant_id):
            raise HTTPException(403, "You do not have access to this company")

    if (body.context_type is None) != (body.context_ref is None):
        raise HTTPException(422, "context_type and context_ref must be set together")
    if body.context_type is not None:
        await _validate_entity(
            body.context_type, body.context_ref, user, perms, session,
            field_name="context_type",
        )

    scope = (
        Channel.tenant_id == None if body.tenant_id is None  # noqa: E711
        else Channel.tenant_id == body.tenant_id
    )
    clash = (
        await session.exec(
            select(Channel).where(scope, func.lower(Channel.name) == body.name.strip().lower())
        )
    ).first()
    if clash:
        raise HTTPException(409, "A channel with that name already exists here")

    channel = Channel(
        tenant_id=body.tenant_id,
        name=body.name.strip(),
        description=body.description,
        is_private=body.is_private,
        context_type=body.context_type,
        context_ref=body.context_ref,
        created_by_user_id=user.id,
    )
    session.add(channel)
    await session.commit()
    await session.refresh(channel)

    session.add(ChannelMembership(channel_id=channel.id, user_id=user.id, role="admin"))
    for member_id in dict.fromkeys(body.member_user_ids):
        if member_id == user.id:
            continue
        if not await session.get(User, member_id):
            raise HTTPException(404, f"User {member_id} not found")
        session.add(ChannelMembership(channel_id=channel.id, user_id=member_id))
    await session.commit()

    membership = await _membership(channel.id, user.id, session)
    tenant = await session.get(Tenant, channel.tenant_id) if channel.tenant_id else None
    return _channel_out(channel, tenant.display_name if tenant else None, membership, 0, 0, None)


class ActivityPost(BaseModel):
    """One line of the Streams widget: a post plus where it was said."""

    model_config = ConfigDict(extra="forbid")
    post_id: int
    channel_id: int
    channel_name: str
    channel_is_private: bool
    author_name: Optional[str]
    author_kind: str
    #: Trimmed to a widget-sized excerpt; the channel has the whole thing.
    excerpt: str
    created_at: datetime
    unread: bool


#: How much of a post the widget shows before it becomes a wall of text.
ACTIVITY_EXCERPT_CHARS = 140


# Literal path, so it is declared BEFORE /{channel_id} (architecture.md rule).
@router.get("/kb-branches", response_model=list[BranchOut])
async def list_kb_branches(
    kind: str = Query(default="folder", pattern="^(folder|topic)$"),
    query: Optional[str] = None,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The knowledge-base structure, as things a channel can pin (D146).

    Literal path, registered before `/{channel_id}` — FastAPI matches in
    registration order, and `kb-branches` would otherwise be read as a channel id.

    **This is where the rights axis applies.** The picker only offers branches
    whose files the caller may see, and the file counts are counted the same
    way; indexing afterwards deliberately does not re-filter, because a pin
    belongs to the channel rather than to whoever created it (see
    `knowledge.branch_files`).

    The module axis comes first (SEC-B-18, FB6): this endpoint is the MAP of
    the document store — folder names down to `Accounting/Creditors/Invoices`,
    with file counts — and until FB6 any Streams account could read it while
    `/kb/*` answered 403. Module 403 before the tenant filtering below, the
    same order `_validate_entity` applies.
    """
    if not perms.has(ENTITY_MODULES["kb_branch"], "view"):
        raise HTTPException(403, f"No access to the {MODULES['knowledge']} module")
    await kb_api.sync_topic_overrides(session)
    allowed, _active = await kb_api.tenant_context(session, user, perms)
    if kind == "folder":
        branches = await run_in_threadpool(
            knowledge_service.folder_branches, allowed_tenants=allowed
        )
    else:
        branches = await run_in_threadpool(
            knowledge_service.topic_branches, allowed_tenants=allowed
        )
    needle = (query or "").strip().lower()
    if needle:
        branches = [
            b for b in branches
            if needle in b.label.lower() or needle in b.path.lower()
        ]
    return [
        BranchOut(
            kind=b.kind, value=b.value, label=b.label, path=b.path,
            file_count=b.file_count, tenants=b.tenants, curated=b.curated,
            depth=b.depth,
            ref=channel_kb_index.make_branch_ref(b.kind, b.value),
        )
        for b in branches
    ]


@router.get("/activity", response_model=list[ActivityPost])
async def recent_activity(
    limit: int = Query(default=10, ge=1, le=50),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The newest posts across every channel the caller may read.

    Added in the 22-B feedback round, where the operator asked the widget to show
    "immer die letzten beiträge" rather than only unread ones. It is a single
    query rather than "list channels, then fetch each one's last post": the
    latter is N+1 requests for a card that has to render on every dashboard
    load, and it would still have to re-sort the results here anyway.

    Visibility repeats the list rule exactly — the tenant union of D131, minus
    private channels the caller is not in. Archived channels are left out: the
    widget is about what is happening, and an archived channel is not.
    """
    channels = (
        await session.exec(
            select(Channel).where(
                or_(
                    Channel.tenant_id == None,  # noqa: E711
                    Channel.tenant_id.in_(perms.tenant_ids or {-1}),  # type: ignore[attr-defined]
                ),
                Channel.archived_at == None,  # noqa: E711
            )
        )
    ).all()
    memberships = {
        m.channel_id: m
        for m in (
            await session.exec(
                select(ChannelMembership).where(ChannelMembership.user_id == user.id)
            )
        ).all()
    }
    readable = {c.id: c for c in channels if not c.is_private or c.id in memberships}
    if not readable:
        return []

    posts = (
        await session.exec(
            select(ChannelPost)
            .where(
                ChannelPost.channel_id.in_(readable.keys()),  # type: ignore[attr-defined]
                ChannelPost.deleted_at == None,  # noqa: E711
            )
            .order_by(ChannelPost.created_at.desc())  # type: ignore[attr-defined]
            .limit(limit)
        )
    ).all()
    names = await _author_names(list(posts), session)
    assistant = await instance_values.assistant_name(session)

    out: list[ActivityPost] = []
    for post in posts:
        channel = readable[post.channel_id]
        mark = memberships.get(channel.id)
        body = (post.body_md or "").strip().replace("\n", " ")
        if len(body) > ACTIVITY_EXCERPT_CHARS:
            body = body[:ACTIVITY_EXCERPT_CHARS].rstrip() + "…"
        out.append(
            ActivityPost(
                post_id=post.id,
                channel_id=channel.id,
                channel_name=channel.name,
                channel_is_private=channel.is_private,
                author_name=(
                    assistant if post.author_kind == "ai"
                    else names.get(post.author_user_id) or "(removed user)"
                ),
                author_kind=post.author_kind,
                excerpt=body,
                created_at=post.created_at,
                # Own posts are never unread, matching `_unread_counts`.
                unread=(
                    post.author_user_id != user.id
                    and (mark is None or mark.last_read_at is None or post.created_at > mark.last_read_at)
                ),
            )
        )
    return out


@router.get("/{channel_id}", response_model=ChannelOut)
async def get_channel(
    channel_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel, membership = await _load_channel(channel_id, user, perms, session)
    stats = await _post_stats([channel_id], session)
    count, last_at = stats.get(channel_id, (0, None))
    unread = await _unread_counts(
        [channel_id],
        {channel_id: membership.last_read_at if membership else None},
        user.id,
        session,
    )
    tenant = await session.get(Tenant, channel.tenant_id) if channel.tenant_id else None
    return _channel_out(
        channel, tenant.display_name if tenant else None, membership,
        unread.get(channel_id, 0), count, last_at,
    )


@router.put("/{channel_id}", response_model=ChannelOut)
async def update_channel(
    channel_id: int,
    body: ChannelUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel, membership = await _load_channel(channel_id, user, perms, session)
    if not await _may_administer(channel, membership, user):
        raise HTTPException(403, "Only a channel admin can change this channel")

    updates = body.model_dump(exclude_unset=True)
    archived = updates.pop("archived", None)

    if "context_type" in updates or "context_ref" in updates:
        context_type = updates.get("context_type", channel.context_type)
        context_ref = updates.get("context_ref", channel.context_ref)
        if (context_type is None) != (context_ref is None):
            raise HTTPException(422, "context_type and context_ref must be set together")
        if context_type is not None:
            await _validate_entity(
                context_type, context_ref, user, perms, session, field_name="context_type"
            )

    for field, value in updates.items():
        setattr(channel, field, value)
    if archived is not None:
        channel.archived_at = datetime.utcnow() if archived else None

    session.add(channel)
    await session.commit()
    await session.refresh(channel)

    stats = await _post_stats([channel_id], session)
    count, last_at = stats.get(channel_id, (0, None))
    tenant = await session.get(Tenant, channel.tenant_id) if channel.tenant_id else None
    return _channel_out(
        channel, tenant.display_name if tenant else None, membership, 0, count, last_at
    )


# ── Membership ───────────────────────────────────────────────────────────────

@router.get("/{channel_id}/members", response_model=list[MembershipOut])
async def list_members(
    channel_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _load_channel(channel_id, user, perms, session)
    rows = (
        await session.exec(
            select(ChannelMembership).where(ChannelMembership.channel_id == channel_id)
        )
    ).all()
    names = {
        u.id: u.name
        for u in (
            await session.exec(
                select(User).where(User.id.in_([r.user_id for r in rows] or [-1]))  # type: ignore[attr-defined]
            )
        ).all()
    }
    return [
        MembershipOut(
            user_id=r.user_id, user_name=names.get(r.user_id), role=r.role,
            muted=r.muted, pinned=r.pinned, last_read_at=r.last_read_at,
            joined_at=r.created_at,
        )
        for r in rows
    ]


@router.post("/{channel_id}/members", response_model=MembershipOut, status_code=201)
async def add_member(
    channel_id: int,
    body: MembershipIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel = await session.get(Channel, channel_id)
    if not channel:
        raise HTTPException(404, "Channel not found")
    if channel.tenant_id is not None:
        assert_tenant_allowed(channel.tenant_id, perms)
    membership = await _membership(channel_id, user.id, session)
    # Note the deliberate difference from `_load_channel`: an app admin may add
    # themselves to a private channel they cannot yet read. That is the visible
    # escape hatch — the new row shows up in the member list for everyone.
    if channel.is_private and membership is None and user.role != "admin":
        raise HTTPException(403, "This channel is private")
    if not await _may_administer(channel, membership, user):
        raise HTTPException(403, "Only a channel admin can add members")

    target = await session.get(User, body.user_id)
    if not target:
        raise HTTPException(404, "User not found")
    existing = await _membership(channel_id, body.user_id, session)
    if existing:
        existing.role = body.role
        session.add(existing)
        await session.commit()
        await session.refresh(existing)
        row = existing
    else:
        row = ChannelMembership(
            channel_id=channel_id, user_id=body.user_id, role=body.role
        )
        session.add(row)
        await session.commit()
        await session.refresh(row)
    return MembershipOut(
        user_id=row.user_id, user_name=target.name, role=row.role,
        muted=row.muted, pinned=row.pinned, last_read_at=row.last_read_at,
        joined_at=row.created_at,
    )


@router.delete("/{channel_id}/members/{member_user_id}", status_code=204)
async def remove_member(
    channel_id: int,
    member_user_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel, membership = await _load_channel(channel_id, user, perms, session)
    # Leaving on your own needs no admin rights; removing someone else does.
    if member_user_id != user.id and not await _may_administer(channel, membership, user):
        raise HTTPException(403, "Only a channel admin can remove members")
    row = await _membership(channel_id, member_user_id, session)
    if row is None:
        raise HTTPException(404, "Not a member of this channel")
    await session.delete(row)
    await session.commit()


@router.put("/{channel_id}/membership", response_model=MembershipOut)
async def update_own_membership(
    channel_id: int,
    body: MembershipUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Mute, or move the unread marker. This is how a client marks a channel read."""
    channel, _ = await _load_channel(channel_id, user, perms, session)
    row = await _ensure_membership(channel, user, session)
    updates = body.model_dump(exclude_unset=True)
    if "muted" in updates:
        row.muted = bool(updates["muted"])
    if "pinned" in updates:
        row.pinned = bool(updates["pinned"])
    if "last_read_at" in updates:
        # An explicit timestamp is honoured (the client knows which post it
        # rendered last); omitting the field means "everything up to now".
        row.last_read_at = updates["last_read_at"] or datetime.utcnow()
    elif not ({"muted", "pinned"} & set(updates)):
        # No field at all means "I have read this"; a mute or pin toggle must NOT
        # silently also mark the channel read.
        row.last_read_at = datetime.utcnow()
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return MembershipOut(
        user_id=row.user_id, user_name=user.name, role=row.role,
        muted=row.muted, pinned=row.pinned, last_read_at=row.last_read_at,
        joined_at=row.created_at,
    )


# ── Posts ────────────────────────────────────────────────────────────────────

@router.get("/{channel_id}/posts", response_model=list[PostOut])
async def list_posts(
    channel_id: int,
    since: Optional[datetime] = Query(
        default=None,
        description="only posts created AFTER this timestamp — the polling cursor",
    ),
    limit: int = Query(default=100, ge=1, le=POST_PAGE_LIMIT),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The post stream, oldest first.

    Two modes, one route: without `since` it returns the last `limit` posts (a
    fresh open), with `since` only what arrived after that cursor (the poll).
    Deleted posts are returned as tombstones rather than omitted — a poller that
    never learns about a deletion would keep showing the body forever.
    """
    channel, _ = await _load_channel(channel_id, user, perms, session)
    query = select(ChannelPost).where(ChannelPost.channel_id == channel.id)
    if since is not None:
        # Same boundary normalisation as tasks.py: the columns are TIMESTAMP
        # WITHOUT TIME ZONE but `Date.toISOString()` sends a trailing Z, which
        # asyncpg then refuses to bind. Accept either form from any client.
        if since.tzinfo is not None:
            since = since.astimezone(timezone.utc).replace(tzinfo=None)
        query = query.where(
            or_(
                ChannelPost.created_at > since,
                ChannelPost.edited_at > since,
                # `deleted_at` belongs here for the same reason `edited_at`
                # does, and leaving it out made the tombstone below unreachable
                # by the only client that needs it (found in 22-B, in the
                # browser). A soft delete touches `deleted_at` and nothing
                # else, so a post deleted AFTER a poller saw it failed both
                # other tests and never came back — the deleted body stayed on
                # screen until a reload. The rows that DID arrive as tombstones
                # were the ones created after the cursor, which is precisely
                # the case where the reader had never seen the text anyway.
                ChannelPost.deleted_at > since,
            )
        )
        posts = (await session.exec(query.order_by(ChannelPost.created_at).limit(limit))).all()
    else:
        newest = (
            await session.exec(
                query.order_by(ChannelPost.created_at.desc()).limit(limit)  # type: ignore[attr-defined]
            )
        ).all()
        posts = list(reversed(newest))
    names = await _author_names(list(posts), session)
    assistant = await instance_values.assistant_name(session)
    return [_post_out(p, names, assistant) for p in posts]


@router.post("/{channel_id}/posts", response_model=PostCreated, status_code=201)
async def create_post(
    channel_id: int,
    body: PostIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel, _ = await _load_channel(channel_id, user, perms, session)
    _assert_writable(channel)
    # Kept after the check rather than inside it: the reply's parent decides
    # whether this post summons the assistant (answering her IS asking her).
    parent: Optional[ChannelPost] = None
    if body.parent_id is not None:
        parent = await session.get(ChannelPost, body.parent_id)
        if parent is None or parent.channel_id != channel.id:
            raise HTTPException(422, "Parent post is not in this channel")

    post = ChannelPost(
        channel_id=channel.id,
        author_user_id=user.id,
        author_kind="user",
        body_md=body.body_md,
        parent_id=body.parent_id,
    )
    session.add(post)
    await session.commit()
    await session.refresh(post)

    # Posting is also reading: the author has by definition seen everything up
    # to their own message, so the unread badge must not light up for them.
    membership = await _ensure_membership(channel, user, session)
    membership.last_read_at = post.created_at
    session.add(membership)
    await session.commit()

    assistant = await instance_values.assistant_name(session)
    return PostCreated(
        post=_post_out(post, {user.id: user.name}, assistant),
        assistant_requested=collaboration_ai.summons_assistant(
            post.body_md, parent.author_kind if parent else None, assistant,
        ),
    )


@router.put("/{channel_id}/posts/{post_id}", response_model=PostOut)
async def update_post(
    channel_id: int,
    post_id: int,
    body: PostUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel, _ = await _load_channel(channel_id, user, perms, session)
    post = await session.get(ChannelPost, post_id)
    if post is None or post.channel_id != channel.id:
        raise HTTPException(404, "Post not found")
    if post.deleted_at is not None:
        raise HTTPException(409, "This post was deleted")
    # Only the author, and never an assistant post: rewriting what the
    # assistant said would turn an answer nobody can check into one that looks
    # checked. Admins are not exempt — an edited quote is worse than a wrong one.
    if post.author_kind != "user" or post.author_user_id != user.id:
        raise HTTPException(403, "You can only edit your own posts")
    post.body_md = body.body_md
    post.edited_at = datetime.utcnow()
    session.add(post)
    await session.commit()
    await session.refresh(post)
    assistant = await instance_values.assistant_name(session)
    return _post_out(post, {user.id: user.name}, assistant)


@router.delete("/{channel_id}/posts/{post_id}", response_model=PostOut)
async def delete_post(
    channel_id: int,
    post_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Soft delete. The row stays so replies keep their parent and pollers learn
    about it; the body stops being served."""
    channel, membership = await _load_channel(channel_id, user, perms, session)
    post = await session.get(ChannelPost, post_id)
    if post is None or post.channel_id != channel.id:
        raise HTTPException(404, "Post not found")
    is_own = post.author_kind == "user" and post.author_user_id == user.id
    if not is_own and not await _may_administer(channel, membership, user):
        raise HTTPException(403, "You can only delete your own posts")
    if post.deleted_at is None:
        post.deleted_at = datetime.utcnow()
        session.add(post)
        await session.commit()
        await session.refresh(post)
    return _post_out(post, {}, await instance_values.assistant_name(session))


@router.delete("/{channel_id}/posts/{post_id}/permanently", status_code=204)
async def purge_post(
    channel_id: int,
    post_id: int,
    user: User = Depends(admin_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Remove a post and everything of it, for good (FB3).

    WHY THIS EXISTS NEXT TO THE SOFT DELETE, RATHER THAN REPLACING IT.
    The tombstone is right for the ordinary case: somebody posted in the wrong
    channel, and the fact that a message stood there is part of the
    conversation. It is wrong for the case this endpoint is for — a screenshot
    of this ERP carrying a bank field, an ID number or a salary, pasted by
    accident. There "the body stops being served" is not enough, because the
    row and the file are still there.

    So THIS ONE ACTUALLY DELETES, and that obliges it to be thorough:

      · the screenshot FILES, via `screenshots.delete_screenshot` — leaving the
        bytes on disk while removing the row would defeat the only reason
        somebody reaches for this;
      · the image/attachment ROWS hanging off the post;
      · REPLIES, and their images too. A reply quoting a leaked number carries
        the leak. It also has nowhere to go: `parent_id` is a real FK, and
        nulling it would silently promote "yes, agreed" to a top-level post
        nobody wrote. The confirm dialog names the count before it happens.

    Pinned resources are the deliberate exception — `channel_resources.post_id`
    is nullable, so a pinned file that merely ENTERED the channel through this
    post survives with the link cleared. It is channel material that outlived
    the message, not part of the message.

    `admin_user`, not `_may_administer`: a channel admin is whoever made the
    channel, which is not the same standing as being trusted to erase history.
    """
    channel, _membership = await _load_channel(channel_id, user, perms, session)
    post = await session.get(ChannelPost, post_id)
    if post is None or post.channel_id != channel.id:
        raise HTTPException(404, "Post not found")

    replies = (await session.exec(
        select(ChannelPost).where(ChannelPost.parent_id == post.id)
    )).all()
    doomed_ids = [post.id, *(r.id for r in replies)]

    attachments = (await session.exec(
        select(ChannelResource).where(ChannelResource.post_id.in_(doomed_ids))  # type: ignore[attr-defined]
    )).all()
    for row in attachments:
        if row.kind == "image":
            # Best-effort: a missing file must not stop the row from going. The
            # database is the record that matters, and a stray orphan byte is a
            # smaller problem than a post that refuses to die.
            try:
                screenshots.delete_screenshot(row.ref)
            except OSError:
                logger.warning("Could not remove screenshot %s", row.ref, exc_info=True)
            await session.delete(row)
        else:
            # Pinned material outlives the post that carried it in.
            row.post_id = None
            session.add(row)
    await session.flush()

    # Two passes with a flush between, NOT one loop. Ordering the list is not
    # enough: SQLAlchemy batches deletes per mapper into a single executemany,
    # so both rows go in one statement and Postgres sees the parent leave while
    # a reply still points at it. The flush forces the replies to land first.
    for reply in replies:
        await session.delete(reply)
    await session.flush()
    await session.delete(post)
    await session.commit()
    logger.info(
        "Post %s purged from channel %s by user %s (%s repl(ies), %s image(s))",
        post_id, channel.id, user.id, len(replies),
        sum(1 for a in attachments if a.kind == "image"),
    )


# ── Resources ────────────────────────────────────────────────────────────────

@router.get("/{channel_id}/resources", response_model=list[ResourceOut])
async def list_resources(
    channel_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    await _load_channel(channel_id, user, perms, session)
    rows = (
        await session.exec(
            select(ChannelResource)
            .where(ChannelResource.channel_id == channel_id)
            .order_by(ChannelResource.created_at.desc())  # type: ignore[attr-defined]
        )
    ).all()
    return [_resource_out(r) for r in rows]


@router.post("/{channel_id}/resources", response_model=ResourceOut, status_code=201)
async def add_resource(
    channel_id: int,
    body: ResourceIn,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Pin something to the channel.

    One validator per kind, so a resource can never be half a thing — a 'link'
    without a URL or an 'entity' without an id would render as an empty card
    nobody could act on.
    """
    channel, _ = await _load_channel(channel_id, user, perms, session)
    _assert_writable(channel)

    if body.post_id is not None:
        post = await session.get(ChannelPost, body.post_id)
        if post is None or post.channel_id != channel.id:
            raise HTTPException(422, "That post is not in this channel")

    if body.kind == "image":
        # An image resource can only be born in the upload endpoint, where the
        # filename is GENERATED. Here `ref` would be caller-supplied, and `ref`
        # is what the serving endpoint turns into a filesystem read. Refused
        # rather than sanitised: there is no legitimate caller, so the honest
        # answer is that this door does not exist.
        raise HTTPException(
            422, "Post a screenshot through POST /channels/{id}/screenshot instead"
        )

    if body.kind == "note":
        if not (body.body or "").strip():
            raise HTTPException(422, "A note needs text")
    elif body.kind in ("link", "kb"):
        if not (body.ref or "").strip():
            raise HTTPException(422, f"A {body.kind} resource needs a reference")
        if body.kind == "kb":
            # SEC-B-18 (FB6): module first (403), then the whitelist (422) —
            # the order `_validate_entity` applies. The other way round, "you
            # lack Knowledge" would read as "no such path", and the whitelist
            # answer would resolve paths for an account the module refuses.
            if not perms.has(ENTITY_MODULES["kb"], "view"):
                raise HTTPException(
                    403, f"No access to the {MODULES['knowledge']} module"
                )
            if not knowledge_service.is_allowed_path(body.ref):
                # Same whitelist the knowledge module serves from — otherwise
                # this endpoint would be a way to name any path on the host.
                raise HTTPException(422, "That path is not in the knowledge base")
    elif body.kind == "kb_branch":
        # SEC-B-18 (FB6): same gate as `kind="kb"`, before the ref is even
        # parsed — `describe_branch` counts files, and a count is already an
        # answer about the store.
        if not perms.has(ENTITY_MODULES["kb_branch"], "view"):
            raise HTTPException(403, f"No access to the {MODULES['knowledge']} module")
        try:
            branch_kind, branch_value = channel_kb_index.parse_branch_ref(body.ref)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        if branch_kind == "folder" and not knowledge_service.is_allowed_path(
            branch_value.rstrip("/") + "/"
        ):
            raise HTTPException(422, "That folder is not in the knowledge base")
        _label, files = await channel_kb_index.describe_branch(body.ref)
        if not files:
            raise HTTPException(
                422,
                "That branch has no files in it. Pick another, or check that the "
                "knowledge base has synced.",
            )
        if len(files) > channel_kb_index.MAX_BRANCH_FILES:
            # Refused with the number rather than indexed halfway: a silent cap
            # would leave a pin that looks complete and answers from a third of
            # the folder.
            raise HTTPException(
                422,
                f"That branch holds {len(files)} files, more than the "
                f"{channel_kb_index.MAX_BRANCH_FILES} this can index at once. "
                "Pin a folder further down instead.",
            )
    elif body.kind == "entity":
        if body.entity_type is None or body.entity_id is None:
            raise HTTPException(422, "An entity resource needs entity_type and entity_id")
        if body.entity_type not in RESOURCE_ENTITY_TYPES:
            raise HTTPException(
                422, f"entity_type must be one of {sorted(RESOURCE_ENTITY_TYPES)}"
            )
        await _validate_entity(
            body.entity_type, body.entity_id, user, perms, session, field_name="entity_type"
        )
    elif body.kind == "mail":
        if body.entity_id is None:
            raise HTTPException(422, "A mail resource needs the mail id")
        if not perms.has("mail", "view"):
            # The same half that was missing for entities (D-B2e). A pinned mail
            # travels further than a pinned invoice: `_mail_snapshot` puts the
            # BODY into the assistant's context, so pinning one without holding
            # Mail would be a full read of a shared mailbox through Streams.
            raise HTTPException(403, f"No access to the {MODULES['mail']} module")
        mail = await session.get(Mail, body.entity_id)
        if mail is None:
            raise HTTPException(422, "Mail not found")
        if mail.owner_user_id is None and not mail_api._may_see(mail, user, perms):
            # The company axis, borrowed from the direct route rather than
            # rewritten here (D-B2a). Mail is cross-tenant, so this is not the
            # ACTIVE company — it is "may this caller hold that company at all".
            # 404 like `_get_mail`, so a pin attempt is not an existence oracle.
            raise HTTPException(404, "Mail not found")
        if mail.owner_user_id is not None:
            # D94: a personal mailbox is private to its owner. The label of a
            # resource is a stored snapshot of the subject, so attaching one
            # here would publish it to everyone in the channel — including the
            # owner's colleagues. Refused rather than filtered on read, because
            # the leak would already have happened by then.
            raise HTTPException(
                403,
                "That mail is in a personal mailbox. Only mail from a shared "
                "mailbox can be pinned to a channel.",
            )

    row = ChannelResource(
        channel_id=channel.id,
        post_id=body.post_id,
        kind=body.kind,
        label=body.label.strip(),
        ref=body.ref,
        body=body.body,
        entity_type=body.entity_type if body.kind == "entity" else (
            "mail" if body.kind == "mail" else None
        ),
        entity_id=body.entity_id if body.kind in ("entity", "mail") else None,
        index_state="pending" if body.kind == "kb_branch" else None,
        created_by_user_id=user.id,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)

    if row.kind == "kb_branch":
        # In the background, with its own session: embedding a folder takes
        # minutes, and a pin has to land at click speed. Progress is readable
        # from this same row, which the panel already polls.
        background.add_task(channel_kb_index.run_index_job, row.id, user.id)
    return _resource_out(row)


@router.post(
    "/{channel_id}/resources/{resource_id}/rescan", response_model=ResourceOut
)
async def rescan_resource(
    channel_id: int,
    resource_id: int,
    background: BackgroundTasks,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Re-read a pinned branch from the mount now (D149).

    What this does NOT do is pull from OneDrive: the ERP reads the mounted copy,
    and that copy is refreshed by the box's own daily rclone job. Saying so in
    the UI matters — a button called "sync" that quietly means "re-read what
    arrived last night" would be a promise the ERP cannot keep.

    Files already embedded and unchanged are skipped, so this is cheap to press
    twice and is also the way out of a failed or interrupted pass.
    """
    channel, _ = await _load_channel(channel_id, user, perms, session)
    row = await session.get(ChannelResource, resource_id)
    if row is None or row.channel_id != channel.id or row.kind != "kb_branch":
        raise HTTPException(404, "Resource not found")
    row.index_state = "pending"
    row.index_error = None
    row.index_started_at = None
    await session.commit()
    await session.refresh(row)
    background.add_task(channel_kb_index.run_index_job, row.id, user.id)
    return _resource_out(row)


@router.delete("/{channel_id}/resources/{resource_id}", status_code=204)
async def remove_resource(
    channel_id: int,
    resource_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    channel, membership = await _load_channel(channel_id, user, perms, session)
    row = await session.get(ChannelResource, resource_id)
    if row is None or row.channel_id != channel.id:
        raise HTTPException(404, "Resource not found")
    if row.created_by_user_id != user.id and not await _may_administer(
        channel, membership, user
    ):
        raise HTTPException(403, "Only a channel admin can remove someone else's resource")
    if row.kind == "kb_branch":
        # Unpinning purges the derived text (D148). The FK cascade would do this
        # too; deleting explicitly keeps the guarantee from depending on which
        # database the row happens to live in, and makes it visible here where
        # someone reading the endpoint asks "what happens to the content?".
        await session.exec(
            delete(ChannelKbChunk).where(ChannelKbChunk.resource_id == row.id)
        )
    if row.kind == "image":
        # The row is the only reference to the file. Leaving it behind would
        # accumulate screenshots nobody can reach and nobody can find — and they
        # go into the nightly artefact archive, so they would grow the backup
        # forever as well.
        screenshots.delete_screenshot(row.ref)
    await session.delete(row)
    await session.commit()


# ── Screenshots ──────────────────────────────────────────────────────────────

class ScreenshotPosted(BaseModel):
    """What the capture dialog gets back: the post, and the image on it."""

    model_config = ConfigDict(extra="forbid")
    post: PostOut
    resource: ResourceOut
    assistant_requested: bool


@router.post("/{channel_id}/screenshot", response_model=ScreenshotPosted, status_code=201)
async def post_screenshot(
    channel_id: int,
    file: UploadFile = File(...),
    #: Optional since FB5. This endpoint began as the Report tool's sink, where
    #: an uncaptioned screenshot is a puzzle and the composer enforces a caption
    #: CLIENT-side (it still does). Then a colleague took a screenshot with his own
    #: tool and found the channel composer "erlaubt gar keine medien" — and in a
    #: conversation, an image following three lines of context IS the message.
    #: The caption rule belongs to the reporting surface, not to the wire.
    body_md: str = Form(""),
    #: One line the client assembles from what only it knows — route, theme,
    #: text scale, viewport. Appended as a footer rather than trusted as prose:
    #: a bug report without "which screen, how wide" costs a round trip every
    #: time, and asking the reporter to type it is how it stops happening.
    context: Optional[str] = Form(None),
    label: Optional[str] = Form(None),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Post an image as a new message in one call — the Report tool's sink,
    and since FB5 also the channel composer's attach/paste path.

    ONE endpoint, not "upload then post", and the reason is failure shape: an
    image with no post is invisible to everyone, and a post promising a
    screenshot that failed to store is worse than no post. Here either both
    exist or neither does.

    Note the ORDER inside: the file is written before the rows, and the rows are
    committed together. A write that succeeds and a commit that fails leaves an
    orphan file — cheap, invisible, and cleaned up by nothing. The inverse, a
    row pointing at a file that was never written, renders as a broken image in
    the channel forever. Of the two, the orphan is the one to prefer.
    """
    channel, _ = await _load_channel(channel_id, user, perms, session)
    _assert_writable(channel)

    text = body_md.strip()

    filename, size = await screenshots.save_screenshot(channel.id, file)

    if context and context.strip():
        # Inline code, not `<sub>`. The stream renders Markdown and — correctly —
        # escapes raw HTML, so the first version printed the angle brackets
        # verbatim in the channel. Caught in the browser; the suite could not
        # have seen it, because the string it asserts on is exactly what was
        # wrong.
        # Backticks rather than `_italics_`: a route or query string may contain
        # an underscore and would silently break the emphasis, while a backtick
        # cannot appear in one. Stripped anyway — the client supplies this.
        text = f"{text}\n\n`{context.strip().replace('`', '')}`"

    post = ChannelPost(
        channel_id=channel.id,
        author_user_id=user.id,
        author_kind="user",
        body_md=text,
    )
    session.add(post)
    await session.flush()  # need post.id for the resource, same transaction

    resource = ChannelResource(
        channel_id=channel.id,
        post_id=post.id,
        kind="image",
        label=(label or "").strip()[:200] or "Screenshot",
        ref=filename,
        created_by_user_id=user.id,
    )
    session.add(resource)

    # Posting is reading — see create_post for why the author's own message must
    # not light up their own unread badge.
    membership = await _ensure_membership(channel, user, session)
    membership.last_read_at = post.created_at
    session.add(membership)
    await session.commit()
    await session.refresh(post)
    await session.refresh(resource)

    logger.info(
        "screenshot posted to channel %s by user %s (%d bytes)", channel.id, user.id, size
    )
    assistant = await instance_values.assistant_name(session)
    return ScreenshotPosted(
        post=_post_out(post, {user.id: user.name}, assistant),
        resource=_resource_out(resource),
        # Same rule, and no parent to pass: a screenshot post is always a root
        # (the client sends no `parent_id` on this route). Routed through the
        # shared helper anyway so the two call sites cannot drift apart.
        assistant_requested=collaboration_ai.summons_assistant(post.body_md, name=assistant),
    )


@router.get("/{channel_id}/images/{resource_id}")
async def get_screenshot(
    channel_id: int,
    resource_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Stream one screenshot, behind the same gate as the channel's text.

    Never a static mount. `services/uploads.py` draws the line this follows: a
    face and a bottle of beer are public, anything carrying PII is not — and a
    screenshot of this ERP can hold a bank field, a salary or an ID number. So
    `_load_channel` runs first, which means a private channel's images are
    readable by its members and by nobody else, through exactly the check that
    governs its posts.
    """
    channel, _ = await _load_channel(channel_id, user, perms, session)
    row = await session.get(ChannelResource, resource_id)
    if row is None or row.channel_id != channel.id or row.kind != "image":
        raise HTTPException(404, "Image not found")

    # A deleted post leaves a tombstone and stops serving its body. The picture
    # is the body here, so it has to disappear with it — otherwise "delete"
    # would remove the words and leave the screenshot.
    if row.post_id is not None:
        post = await session.get(ChannelPost, row.post_id)
        if post is not None and post.deleted_at is not None:
            raise HTTPException(404, "Image not found")

    path = screenshots.screenshot_file(row.ref)
    if path is None:
        raise HTTPException(404, "Image not found")

    return FileResponse(
        path,
        media_type=screenshots.content_type_for(row.ref),
        headers={
            # NOT cached, and the reason is worth the line. The bytes behind an
            # id never change (the filename carries a uuid), so `max-age` was
            # the obvious choice — and it was wrong: the browser's HTTP cache is
            # keyed by URL alone and remembers nothing about WHO fetched it.
            # `private` only keeps shared proxies out, not the next person to
            # log in on the same machine. Measured: with `private, max-age=3600`
            # a fetch carrying no token at all answered 200 from cache, while
            # the same request with the cache bypassed answered 401. On the
            # staging box, where the operator and a colleague test through one browser
            # profile, that is the exact shape of the leak this endpoint exists
            # to prevent.
            # What it costs to give up: one refetch per page visit on a LAN —
            # the component holds the blob for its whole lifetime anyway.
            "Cache-Control": "no-store",
        },
    )


# ── The assistant ────────────────────────────────────────────────────────────

@router.post("/{channel_id}/assistant", response_model=PostOut, status_code=201)
async def ask_assistant(
    channel_id: int,
    body: AssistantIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Answer in the channel, from the channel.

    Everything the model sees is assembled HERE — the channel's own posts, the
    resources someone pinned to it, the passages retrieved from its pinned
    knowledge branches — and handed to `collaboration_ai` as plain text. That
    service gets no database session, so the only write this whole path can
    perform is the one post below. D49's promise ("the bot reads, it does not
    write") is kept structurally rather than by a permission row.

    **What this context is NOT, and the docstring used to claim it was.** Until
    2026-08-06 the line here read "from rows this caller may already read". That
    was false, and being false in a docstring was worse than the gap itself: two
    review rounds read it and took the path for checked. The context is scoped to
    the CHANNEL, not to the reader — a member sees what other members pinned,
    including rows their own permissions would refuse on the direct route.

    That is deliberate (the operator, 2026-08-06, D-B2e), and it is the same trade D148
    already made out loud for knowledge files: **pinning is sharing.** A channel
    whose answers changed depending on who asked would be a channel nobody could
    reason about, and the pinned invoice is usually the whole reason the channel
    exists.

    What carries the guarantee instead is the PIN. `_validate_entity` refuses to
    attach a row the pinner could not read themselves, on both axes — module and
    company — so nothing enters a channel that someone entitled did not put
    there. Weakening that function weakens this endpoint, and nothing else has to
    be touched for the leak to come back.
    """
    channel, _ = await _load_channel(channel_id, user, perms, session)
    _assert_writable(channel)

    trigger: Optional[ChannelPost] = None
    if body.trigger_post_id is not None:
        trigger = await session.get(ChannelPost, body.trigger_post_id)
        if trigger is None or trigger.channel_id != channel.id:
            raise HTTPException(422, "That post is not in this channel")

    question = body.question or (trigger.body_md if trigger else "")
    assistant = await instance_values.assistant_name(session)
    question = collaboration_ai.strip_mention(question, assistant)

    posts = (
        await session.exec(
            select(ChannelPost)
            .where(
                ChannelPost.channel_id == channel.id,
                ChannelPost.deleted_at == None,  # noqa: E711
            )
            .order_by(ChannelPost.created_at.desc())  # type: ignore[attr-defined]
            .limit(collaboration_ai.MAX_POSTS_IN_CONTEXT)
        )
    ).all()
    names = await _author_names(list(posts), session)
    transcript = [
        collaboration_ai.TranscriptLine(
            author=(
                assistant if p.author_kind == "ai"
                else names.get(p.author_user_id) or "(removed user)"
            ),
            body=p.body_md,
            is_assistant=p.author_kind == "ai",
        )
        for p in reversed(posts)
    ]

    # ONLY channel-level pins (`post_id IS NULL`). A row attached to a single
    # MESSAGE is a reference for that message, not material for the channel, and
    # since the Durchspiel of 2026-08-15 the two are different gestures:
    # "Attach" on a post, "Pin" in the panel.
    #
    # the operator’s words for why he wanted the split: "Ich wollte eigentlich wie einen
    # bezug herstellen können bei gewissen nachrichten, nicht immer im ganzen
    # channel." His decision on this line specifically: an attachment is NOT
    # assistant context.
    #
    # This narrows D148 ("anheften IST teilen") rather than contradicting it:
    # pinning still shares, and it is still the only thing the panel shows —
    # what changed is that there is now a second, lighter gesture that does not
    # pin. Whoever wants the bot to know a document pins it.
    resources = list(
        (
            await session.exec(
                select(ChannelResource).where(
                    ChannelResource.channel_id == channel.id,
                    ChannelResource.post_id == None,  # noqa: E711
                )
            )
        ).all()
    )

    # Freshness before retrieval (D149): a file changed by last night's sync is
    # re-embedded now, bounded so one question cannot turn into a long wait.
    await channel_kb_index.refresh_pins(session, resources, user_id=user.id)

    resource_lines, knowledge = await channel_context.build_resource_context(
        session, resources
    )
    # The retrieval half. Scoped to THIS channel by a column, which is the whole
    # security story of 22-C: a passage indexed for another channel is not
    # reachable from here, whatever anyone pinned where.
    retrieval_failed = False
    try:
        passages = await channel_context.retrieve_passages(
            session, channel.id, question, user_id=user.id
        )
        knowledge += [(p.citation, p.text) for p in passages]
    except channel_context.RetrievalUnavailable:
        # Answer anyway, but never let this read as "nothing is pinned" — that
        # sentence would be false and would send someone to re-pin a folder
        # that is perfectly fine (walkthrough finding, 2026-08-01).
        retrieval_failed = True

    context = collaboration_ai.ChannelContext(
        channel_name=channel.name,
        company=await channel_context.tenant_name(session, channel.tenant_id),
        purpose=channel.description,
        anchor=(
            f"{channel.context_type} #{channel.context_ref}"
            if channel.context_type else None
        ),
        resources=resource_lines,
        transcript=transcript,
        knowledge=knowledge,
        assistant_name=assistant,
        business_about=await instance_values.get(session, instance_values.AI_BUSINESS_ABOUT),
    )

    # Its own routing task since D140/D142: this is the most frequent AI call in
    # the app and the cheapest to move to a self-hosted model, which is the whole
    # point of splitting the two fixed slots into a task table.
    config = await resolve(session, TASK_COLLABORATION_CHAT)
    try:
        reply = await collaboration_ai.generate_channel_reply(
            question, context, config, user_id=user.id,
            retrieval_failed=retrieval_failed,
        )
    # 503 "not configured" vs 502 "provider said no": the first is a setting the
    # admin can fix in Settings -> Integrations, the second is somebody else's
    # outage. Collapsing them would send the operator to the wrong screen.
    except collaboration_ai.MailAiNotConfigured as exc:
        raise HTTPException(503, str(exc))
    except collaboration_ai.MailAiProviderError as exc:
        raise HTTPException(502, str(exc))

    post = ChannelPost(
        channel_id=channel.id,
        author_user_id=None,
        author_kind="ai",
        body_md=reply,
        parent_id=trigger.id if trigger else None,
    )
    session.add(post)
    await session.commit()
    await session.refresh(post)
    return _post_out(post, {}, assistant)
