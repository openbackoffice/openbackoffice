"""Collaboration (Session 22-A): channels, memberships, posts, resources.

The decision that shapes every table here is the operator’s direction change of
2026-07-31: collaboration is not a second product bolted next to the ERP, it is
a surface *inside* it. That is why a channel can point at a booking, why a post
can carry an invoice, and why none of this has its own login.

**Tenant semantics — both, deliberately (scope-sync 22-A, point 1).**
`channels.tenant_id` is NULLABLE and that is the whole feature: NULL means a
global channel ("ERP bugs", "Updates"), an id means a company channel ("tenant A
finance"). Every list query is therefore `tenant_id IS NULL OR tenant_id IN
(companies the caller holds)` — the union, not a filter. Note what this is NOT:
a global channel is visible to everyone holding the module, but a COMPANY
channel of a company the caller may not see is invisible, exactly like every
other cross-tenant module since Session 12.

**The context anchor is a SOFT reference** (`context_type` + `context_ref`), no
foreign key. A channel about a booking must survive that booking being deleted —
the conversation is not a child of the row it started from, and a hard FK would
either block the delete or take the discussion with it.

**`author_user_id` is nullable, but `author_kind` is the discriminator.** Both
an AI post (never had an author) and a post whose author was later purged carry
NULL there, and those two must not read as the same thing: `services/user_purge`
derives its buckets from the metadata and will clear this column as an ordinary
audit stamp. Without a separate discriminator, purging a user would silently
re-attribute their posts to the assistant. Renderers show `author_kind='user'`
with a NULL author as "(removed user)".
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, LargeBinary, Text, UniqueConstraint
from sqlmodel import Field, SQLModel

#: What a channel may be anchored to. Deliberately excludes anything class-4
#: (staff records): an anchor is visible to every member of the channel, and a
#: channel is not a place where HR data acquires a second, weaker gate.
CHANNEL_CONTEXT_TYPES: frozenset[str] = frozenset({
    "booking", "property", "project", "invoice", "person", "company", "task",
})

#: Resource kinds (scope-sync 22-A, point 7 — the operator picked all of them and
#: added the first one: "man soll auch manuell infos hinzufügen können,
#: copy&paste").
#:
#:   note       a pasted snippet, markdown, lives in `body`
#:   link       any URL, typically the OneDrive picker's output, lives in `ref`
#:   entity     an ERP row, `entity_type` + `entity_id`
#:   mail       a mail from a SHARED mailbox, `entity_id` (see api for why shared)
#:   kb         a whitelisted knowledge-base path, lives in `ref`
#:   kb_branch  a whole SUBTREE of the knowledge base, indexed for retrieval
#:              (Session 22-C, D146). `ref` carries the selector, see below.
#:   image      an annotated screenshot (Session 23-X). `ref` is the BARE
#:              filename under /app/data/channel-screenshots, never a path —
#:              see `services/screenshots.py` for why that distinction is the
#:              whole security story. Always attached to a post (`post_id`).
RESOURCE_KINDS: frozenset[str] = frozenset({
    "note", "link", "entity", "mail", "kb", "kb_branch", "image",
})

#: How a `kb_branch` resource names what it pinned. Stored in `ref` as
#: `"<kind>:<value>"` — one column, self-describing, and it keeps the resource
#: table the same shape for every kind.
#:
#:   folder:wiki/company/tenant A/Accounting   everything under that path
#:   topic:town-planning-rezoning                 every file carrying that topic
#:
#: Both exist because the operator needs both (D146): "für den accounting stream
#: muss ich den gesamten accounting-ordnerzweig auswählen können", and the
#: curated topics from Session 19 cut across folders, which is what a subject
#: like town planning actually looks like on disk.
BRANCH_KINDS: frozenset[str] = frozenset({"folder", "topic"})

#: Where a pinned branch stands. Only `kb_branch` resources use these.
#:
#:   pending   accepted, the indexer has not started
#:   indexing  running; `index_files_done` / `index_files_total` are live
#:   ready     every file embedded and current
#:   error     the indexer gave up; `index_error` says why, in plain words
INDEX_STATES: frozenset[str] = frozenset({"pending", "indexing", "ready", "error"})

#: Which ERP rows a `kind='entity'` resource may point at. Same reasoning as
#: the context types above, and kept as its own name so the two can diverge.
#:
#: ⚠️ A pinnable type needs FOUR entries, not one, and the API refuses on the
#: first one it does not find — so a half-added type reads as "that is not a
#: thing" rather than as a missing wiring. The four:
#:   1. here (the request-level whitelist),
#:   2. `ENTITY_MODELS` in api/v1/collaboration.py (the row to load),
#:   3. `ENTITY_MODULES` there too (which module may see it — D-B2e),
#:   4. `channel_context._entity_snapshot` (what the assistant is told).
#: Plus `entityHref` and the picker on the frontend. `incoming_invoice` was
#: added on 2026-08-15 and cost exactly this lesson: two of the four were done
#: and the endpoint still said the type did not exist.
RESOURCE_ENTITY_TYPES: frozenset[str] = frozenset({
    "booking", "property", "project", "invoice", "incoming_invoice",
    "person", "company", "task",
})

MEMBERSHIP_ROLES: frozenset[str] = frozenset({"member", "admin"})
AUTHOR_KINDS: frozenset[str] = frozenset({"user", "ai"})


class Channel(SQLModel, table=True):
    __tablename__ = "channels"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: NULL = global channel, spanning both companies. See module docstring.
    tenant_id: Optional[int] = Field(default=None, foreign_key="tenants.id", index=True)

    name: str
    description: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    #: Private channels need an explicit membership row; open ones do not
    #: (scope-sync 22-A, point 4).
    is_private: bool = Field(default=False)

    #: Soft anchor to the ERP row this channel is about — no FK, see docstring.
    context_type: Optional[str] = Field(default=None, index=True)
    context_ref: Optional[int] = Field(default=None, index=True)

    #: Nullable so a channel outlives the account that opened it: the purge
    #: clears audit stamps and BLOCKS on NOT NULL references.
    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    #: Archived channels stay readable and stop accepting posts. There is no
    #: hard delete in 22-A on purpose — a conversation is a record.
    archived_at: Optional[datetime] = Field(default=None, index=True)


class ChannelMembership(SQLModel, table=True):
    """One row per (channel, user). Carries the unread marker.

    For an OPEN channel this row is created lazily the first time someone reads
    it — membership there is implicit, and the row exists only to remember
    `last_read_at`. For a PRIVATE channel the row IS the access grant.
    """

    __tablename__ = "channel_memberships"
    __table_args__ = (
        UniqueConstraint("channel_id", "user_id", name="uq_channel_membership"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    channel_id: int = Field(foreign_key="channels.id", index=True)
    user_id: int = Field(foreign_key="users.id", index=True)
    role: str = Field(default="member")  # 'member' | 'admin'
    #: NULL = never opened, so everything is unread.
    last_read_at: Optional[datetime] = None
    muted: bool = Field(default=False)
    #: Per-user favourite (22-B feedback round). It lives on the MEMBERSHIP, not
    #: on the channel: pinning is one person's ordering preference, and a flag on
    #: the channel would let anyone rearrange everyone else's list.
    pinned: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ChannelPost(SQLModel, table=True):
    __tablename__ = "channel_posts"

    id: Optional[int] = Field(default=None, primary_key=True)
    channel_id: int = Field(foreign_key="channels.id", index=True)
    #: NULL for an AI post AND for a purged author — `author_kind` tells them
    #: apart. See the module docstring; this is not a detail.
    author_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    author_kind: str = Field(default="user")  # 'user' | 'ai'

    body_md: str = Field(sa_column=Column(Text, nullable=False))
    #: Threading: a reply points at the post it answers. One level is what the
    #: UI will render in 22-B; the column does not enforce that.
    parent_id: Optional[int] = Field(default=None, foreign_key="channel_posts.id", index=True)

    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    edited_at: Optional[datetime] = None
    #: Soft delete: the row stays so replies do not lose their parent, the body
    #: stops being served. Same shape as `mails.soft_deleted` (D99).
    deleted_at: Optional[datetime] = None


class ChannelResource(SQLModel, table=True):
    """Something worth keeping, pinned to a channel (and optionally to a post).

    `channel_id` is NOT NULL although the session prompt sketched both keys as
    nullable. A resource always belongs to a channel — that is what makes the
    channel's resource panel one query instead of a union — and a post-only
    resource would have been a row nobody could find.

    **Labels are snapshots.** An entity resource stores the title it had when it
    was attached and is never re-resolved on read. Two reasons: resolving live
    would mean reading another module's rows on behalf of a user who may not
    hold that module (the D63 mistake, one layer down), and a receipt-style
    snapshot is what the POS session already established for anything already
    handed to someone. The deep link still works — and if the reader lacks the
    module, the target route refuses on its own.
    """

    __tablename__ = "channel_resources"

    id: Optional[int] = Field(default=None, primary_key=True)
    channel_id: int = Field(foreign_key="channels.id", index=True)
    #: Set when the resource was attached to one specific post.
    post_id: Optional[int] = Field(default=None, foreign_key="channel_posts.id", index=True)

    kind: str = Field(index=True)  # see RESOURCE_KINDS
    label: str

    #: URL (kind='link'), knowledge-base path (kind='kb'), or the
    #: `"<kind>:<value>"` branch selector (kind='kb_branch', see BRANCH_KINDS).
    ref: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    #: The pasted text of kind='note'.
    body: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    #: kind='entity' (type from RESOURCE_ENTITY_TYPES) and kind='mail'.
    entity_type: Optional[str] = None
    entity_id: Optional[int] = None

    # ── Indexing state, kind='kb_branch' only (Session 22-C) ─────────────────
    # On the resource rather than in a side table because the pin IS the unit of
    # work: it is created, progresses and is deleted as one thing, and a second
    # table would have to be kept in step with a row it can never outlive.
    index_state: Optional[str] = Field(default=None, index=True)  # see INDEX_STATES
    index_files_total: Optional[int] = None
    index_files_done: Optional[int] = None
    index_chunks: Optional[int] = None
    #: Plain-language reason the indexer stopped, shown in the resource panel.
    index_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    #: Last time a pass finished, and when the running pass started. The second
    #: one is what makes a crashed pass recoverable: an `indexing` row whose
    #: start is long past is resumed rather than believed.
    indexed_at: Optional[datetime] = None
    index_started_at: Optional[datetime] = None

    created_by_user_id: Optional[int] = Field(default=None, foreign_key="users.id", index=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)


class ChannelKbChunk(SQLModel, table=True):
    """One embedded window of one knowledge-base file, pinned to one channel.

    **`channel_id` is the security boundary and therefore a column**, not
    something derived through `resource_id` at query time. Retrieval filters on
    it directly, so "a chunk from channel A can never reach channel B" is one
    `WHERE` that every read shares, rather than a join a future caller could get
    wrong. It is denormalised on purpose and the duplication is the point.

    **The chunks are a derived index, and that is the documented exception to
    the link-only principle** (D148): the ERP stores a copy of knowledge-base
    text here. It is rebuildable from the mount at any time, it is deleted when
    the branch is unpinned, and it is never the canonical copy — the bot's
    corpus stays the original, exactly as D100 requires.

    `model` and `dim` are stored with the vector because a dot product between
    two different embedding models is a meaningless number, not an error. When
    the admin repoints the `embedding` task, rows produced by the old model no
    longer match and are re-embedded instead of quietly ranking as noise.
    """

    __tablename__ = "channel_kb_chunks"
    __table_args__ = (
        UniqueConstraint(
            "resource_id", "file_path", "chunk_index", name="uq_channel_kb_chunk"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    #: See the docstring: this is the scope, and it is checked on every read.
    channel_id: int = Field(foreign_key="channels.id", index=True)
    #: Cascade so unpinning a branch cannot leave its content behind. The
    #: endpoint deletes explicitly as well — the cascade is the guarantee, the
    #: explicit delete is what makes the count reportable.
    resource_id: int = Field(
        sa_column=Column(
            ForeignKey("channel_resources.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )

    file_path: str = Field(index=True)
    #: The file's identity at index time. A changed mtime or size is what makes
    #: the pass idempotent AND what triggers a re-embed of just that file.
    file_mtime: float
    file_size: int
    #: Title as the knowledge service derived it, snapshotted for the citation.
    file_title: str

    chunk_index: int
    heading: Optional[str] = None
    content: str = Field(sa_column=Column(Text, nullable=False))

    embedding: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    dim: int
    model: str

    created_at: datetime = Field(default_factory=datetime.utcnow)
