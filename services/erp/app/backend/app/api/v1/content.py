"""The content catalogue — the record, and the drafts feeding it (SO-1, SO-2 A).

What went out, what is lying around to be used again, and since SO-2 Teil A what
is meant to go out next. SO-0 measured why this exists: over 90 days ten rounds
reached Facebook, Instagram and X and exactly one of them was posted by a human
hand rather than the bot, while the record of all of it lived in a log file on
the box and nowhere else.

⚠️ **This file said "Read only, deliberately" until 2026-08-21, and the sentence
is kept here rather than deleted, because the reasoning that produced it is
worth more than the correct statement alone.** It read:

    SO-1 is the first of two stages and its job is to be the record; composing
    and scheduling are SO-2, and SO-2 is gated on whether this one changes
    anything (docs/ROADMAP.md).

Two of those three clauses still hold. The gate does not. It hung on the posting
frequency rising after SO-1 — a number SO-1 could not move, because SO-1 only
ever READ; nothing about it reaches the moment a post is composed. the operator
dissolved it on 2026-08-21 and named the measurement that actually decides:
the bot keeps every draft in process memory against ~1.5 restarts a day and a
24-hour TTL, so **a draft survives under 16 hours on average**. That is the
friction, and it is the one this half closes.

So: this module now WRITES, and the write surface is drafts — create, edit,
schedule, unschedule, delete, and upload the pictures that go with them.

⚠️ **The paragraph that stood here said "What it still cannot do, and not by
omission: publish", and SO-2 Teil C makes half of it wrong. It is corrected
rather than deleted, because the half that still holds is the load-bearing
half.** It read:

    Nothing here talks to Facebook, Instagram, X or WordPress, nothing holds a
    channel token, and there is no job that picks up a due draft. Teil C gives
    the bot a route to FETCH what is due; the direction stays the one
    `bf2_bridge.py` already has.

**Still true, and it is the design:** nothing in this file talks to a channel
and nothing here holds a channel token. The ERP cannot post and is not meant to.
**No longer true:** a due draft is now picked up. The bot FETCHES it, posts it
with the adapters it has run for months, and reports back what happened. The
direction is unchanged — the ERP never calls the bot, so no port opens on the
bot's side.

So this file gained a third half, the BRIDGE half, and it is small on purpose:
one route that hands out what is due, one route that records what came of it.

AND SINCE BLOG-1 (2026-08-27), THE STAGE BEFORE ALL OF IT
---------------------------------------------------------
The inbox: the `kind='idea'` rows the bot collects under
`~/knowledge/blog-inbox/`. They had been in this table since June and nothing
could touch them — `_assert_writable` refused every one, on a reason that turns
out not to apply to them (see the guard). Four operations now do:
`PATCH /items/{id}` (text, title and the date that IS the ordering),
`POST /items/combine` (merge duplicates, or pull material into a new blog
draft), `POST /items/{id}/discard` and `POST /items/{id}/restore`.

⚠️ **`GET /items` has THREE views since this session, not two**, and the third
had to be cut out of the old NEGATION rather than added beside it — see the
route. A view defined as "everything else" admits every state nobody has
thought of yet, and two had already slipped through it.

RIGHTS
------
Behind `require_module("marketing")`, wired in `router.py` like its two
neighbours. ⚠️ **That is one key for the subscriber list AND this catalogue**,
and the rights model has two levels rather than sub-scopes: whoever is given the
catalogue can also read 98 subscriber addresses and their consent state. the operator
chose that over a twelfth module key in the SO-1 scope sync; the reasoning and
the alternative are recorded in `models/content.py`.

⚠️ **The bridge half hangs on a SECOND include of the same prefix, at
`level="view"`**, exactly like `suggestions.router`. That is not a loophole, it
is the only way the route can be reached at all: every API token is capped at
`view` on the module axis (`Permissions.has`, Session 20), so the `manage` that
`require_module` derives from POST is unreachable for a credential by
construction. The narrowing that actually holds the write shut is one layer up,
on `TOKEN_WRITE_PATHS` — a token whose scope is not `publish` never gets past
`auth_context()` to see the module gate at all.

TENANT
------
`tenant_scope` runs on every query even though the catalogue holds one company
today. The docstring of that helper states the reason better than this one
could: a "has all tenants, skip the filter" shortcut is one forgotten branch away
from a leak.
"""
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import delete as sa_delete
from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    user_permissions,
)
from app.core.database import get_session
from app.core.permissions import tenant_scope
from app.models.content import (
    INBOX_HANDLED_STATUSES,
    INBOX_KIND,
    ITEM_KINDS,
    ITEM_STATUSES,
    PLANNABLE_CHANNELS,
    PUBLICATION_REALIZED_STATUSES,
    TAG_MAX_LENGTH,
    VOICE_SPEC_MAX_LENGTH,
    VOICE_TARGETS,
    WRITABLE_SOURCES,
    ContentAsset,
    ContentItem,
    ContentItemAsset,
    ContentPublication,
    ContentTag,
    ContentVoiceSpec,
)
from app.api.v1 import marketing_campaigns
from app.models.content_interview import ContentInterview, ContentInterviewQuote
from app.models.marketing import NewsletterCampaign
from app.models.user import User
from app.services import (
    ai_provider,
    content_ai,
    content_assets,
    content_import,
    content_lang,
    content_sections,
    content_style_corpus,
    markdown_html,
)
from app.services.marketing import ensure_default_channel
from app.services import instance_values

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/content", tags=["content"])

#: The BOT's half (SO-2 Teil C): fetch what is due, report what came of it. Same
#: prefix, its own router, because the two halves need different LEVELS and the
#: house rule is one `require_module()` per router rather than a check per
#: endpoint — the `suggestions.router` / `review_router` pattern, D137.
bridge_router = APIRouter(prefix="/content", tags=["content"])

#: The public mount from `main.py`. Sent to the client as a ready URL rather than
#: a bare ref so the frontend never has to know the storage layout — the same
#: reason avatars are handed out as paths.
MEDIA_PREFIX = "/media/content"

#: Slack on the "no plans in the past" rule, against clock drift and the round
#: trip. A plan made for "now" in a browser reaches this code a fraction of a
#: second later, and rejecting it for being one second old is a failure nobody
#: can see the cause of.
SCHEDULE_TOLERANCE = timedelta(seconds=60)

#: How late a draft may be and still go out by itself (SO-2 Teil C, the operator’s
#: scope-sync answer).
#:
#: The window exists in BOTH directions and neither is decoration. Without a
#: floor, a draft planned for Tuesday that the box slept through would surface
#: on Friday and read as a post about nothing — "ein Beitrag, der drei Wochen zu
#: spät erscheint, ist schlimmer als keiner". Without a ceiling on how far back
#: we look, this box in particular loses every plan made after 22:00, because it
#: is off between 22:00 and 08:00 (Session 18 measured that shape on the digest).
#:
#: 24 hours covers a night, a restart and a working day, and stops well short of
#: a week. Past it the draft is not failed and not touched — it stays a draft,
#: and the screen says it is too old to leave by itself.
OVERDUE_GRACE = timedelta(hours=24)


def naive_utc_now() -> datetime:
    """"Now", naive UTC — the one form this module's stored datetimes take.

    ⚠️ Spelled out rather than `datetime.utcnow()`, and the reason is not style.
    The validator below has to strip an incoming offset with
    `.astimezone(timezone.utc).replace(tzinfo=None)`, and every comparison in
    `_reject_past_plans` puts one against the other. Written the same way, a
    reader can see the two are the same kind of value instead of having to
    verify it. (`utcnow()` returns exactly this on the 3.11 in the image, and
    is deprecated from 3.12 — so this form also survives the upgrade.)
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_naive_utc(value: datetime) -> datetime:
    """An incoming datetime as naive UTC, whatever zone it claimed.

    ⚠️ **This is the load-bearing half of the timezone convention**, because the
    column cannot enforce it. `scheduled_at: datetime` in a Pydantic schema
    happily parses `"2026-08-22T09:00:00+02:00"` into an AWARE value, and three
    separate things then go wrong:

      * asyncpg REFUSES an aware datetime for `TIMESTAMP WITHOUT TIME ZONE`
        (a 500), while psycopg2 silently truncates the offset and stores 09:00
        where 07:00 was meant — the exact bug this function exists against;
      * comparing an aware value with a naive one raises `TypeError`, so the
        past check would answer 500 instead of 422;
      * and none of it is visible until Teil C exists to send the thing two
        hours early.

    A value arriving WITHOUT a zone is taken as UTC, which is what the frontend
    sends: it converts from business time before it asks.
    """
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _check_channels(values: list[str]) -> list[str]:
    """Known channels only, de-duplicated, order preserved.

    Raised as `ValueError` inside a validator so FastAPI answers 422. Silently
    dropping an unknown channel is the pattern `persons.py:335` was written
    against, and this is deliberately the other way round.
    """
    # PLANNABLE, not all of CHANNELS (INTERVIEW-1): `magazine` is recorded but
    # never planned — nothing posts to it, the operator uploads by hand.
    unknown = sorted({value for value in values if value not in PLANNABLE_CHANNELS})
    if unknown:
        raise ValueError(f"Unknown channel(s): {', '.join(unknown)}")
    return list(dict.fromkeys(values))


class AssetOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    kind: str
    url: str
    mime: str
    byte_size: int
    width: Optional[int]
    height: Optional[int]
    duration_s: Optional[int]
    alt_text: Optional[str]
    ocr_excerpt: Optional[str]
    origin: str
    origin_url: Optional[str]
    created_at: datetime
    #: How many catalogue entries use this file. The whole point of the bucket is
    #: reuse, and "used three times" is the difference between a photo worth
    #: keeping and one nobody ever reached for again.
    use_count: int = 0


class PublicationOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    channel: str
    status: str
    external_id: Optional[str]
    permalink: Optional[str]
    text: str
    published_at: Optional[datetime]
    checked_at: Optional[datetime]
    error: Optional[str]


class ItemOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    kind: str
    status: str
    source: str
    title: Optional[str]
    body: str
    occurred_at: datetime
    #: Naive UTC, no zone suffix on the wire. The client stamps the missing `Z`
    #: (`lib/datetime.ts`); reading it with a bare `new Date(s)` renders it as
    #: LOCAL time, which is the bug SO-1's feedback round already paid for once.
    scheduled_at: Optional[datetime] = None
    #: Who scheduled it. No FK, so this can name a user who no longer exists —
    #: that is the point (`models/content.py`).
    scheduled_by_user_id: Optional[int] = None
    #: The channels this is PLANNED for, which is not the same list as the
    #: channels it reached. `publications` carries both kinds of row and the
    #: status tells them apart; this is the convenience the composer needs so it
    #: does not have to re-derive the set on every render.
    planned_channels: list[str] = []
    #: Where an idea's content went when it left the inbox (BLOG-1). Set with
    #: `status='used'`, NULL for `discarded` and for everything else. The inbox
    #: renders it as a link, which is what earns the column its place —
    #: `models/content.py` says why that mattered.
    merged_into_item_id: Optional[int] = None
    publications: list[PublicationOut] = []
    assets: list[AssetOut] = []
    #: BLOG-STREAMLINE: the company the entry belongs to, both language sides
    #: of an article, which one is the original, and the author's notes.
    tenant_id: int
    title_de: Optional[str] = None
    body_de: str = ""
    source_lang: str = "en"
    notes: str = ""
    #: A sentence the composer shows once, e.g. that German text was moved to
    #: the German tab. Never stored.
    notice: Optional[str] = None


class ItemListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    items: list[ItemOut]


class AssetListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    assets: list[AssetOut]


def _asset_out(asset: ContentAsset, use_count: int = 0) -> AssetOut:
    return AssetOut(
        id=asset.id,
        kind=asset.kind,
        url=f"{MEDIA_PREFIX}/{asset.ref}",
        mime=asset.mime,
        byte_size=asset.byte_size,
        width=asset.width,
        height=asset.height,
        duration_s=asset.duration_s,
        alt_text=asset.alt_text,
        ocr_excerpt=asset.ocr_excerpt,
        origin=asset.origin,
        origin_url=asset.origin_url,
        created_at=asset.created_at,
        use_count=use_count,
    )


def _item_out(
    item: ContentItem,
    pubs: list[ContentPublication],
    assets: list[ContentAsset],
) -> ItemOut:
    """One entry as the API shape.

    Extracted in SO-2 Teil A: the list route and the by-id route had grown
    identical twelve-line copies of this, and the session adds three fields to
    both. Two copies of a projection are two places to forget a field.
    """
    return ItemOut(
        id=item.id,
        kind=item.kind,
        status=item.status,
        source=item.source,
        title=item.title,
        body=item.body,
        occurred_at=item.occurred_at,
        scheduled_at=item.scheduled_at,
        scheduled_by_user_id=item.scheduled_by_user_id,
        planned_channels=[p.channel for p in pubs if p.status == "planned"],
        merged_into_item_id=item.merged_into_item_id,
        publications=[
            PublicationOut(
                id=p.id, channel=p.channel, status=p.status,
                external_id=p.external_id, permalink=p.permalink, text=p.text,
                published_at=p.published_at, checked_at=p.checked_at, error=p.error,
            )
            for p in pubs
        ],
        assets=[_asset_out(a) for a in assets],
        tenant_id=item.tenant_id,
        title_de=item.title_de,
        body_de=item.body_de or "",
        source_lang=item.source_lang or "en",
        notes=item.notes or "",
    )


async def _load_children(
    session: AsyncSession, items: list[ContentItem]
) -> tuple[dict[int, list[ContentPublication]], dict[int, list[ContentAsset]]]:
    """Publications and assets for a page of items, in two queries.

    Not one query per item: the catalogue is read as a timeline and a page of 50
    entries would otherwise be 100 round trips.
    """
    ids = [i.id for i in items]
    if not ids:
        return {}, {}

    pubs: dict[int, list[ContentPublication]] = {}
    rows = (
        await session.exec(
            select(ContentPublication)
            .where(ContentPublication.item_id.in_(ids))
            .order_by(ContentPublication.channel)
        )
    ).all()
    for row in rows:
        pubs.setdefault(row.item_id, []).append(row)

    assets: dict[int, list[ContentAsset]] = {}
    links = (
        await session.exec(
            select(ContentItemAsset, ContentAsset)
            .where(ContentItemAsset.item_id.in_(ids))
            .where(ContentAsset.id == ContentItemAsset.asset_id)
            .order_by(ContentItemAsset.item_id, ContentItemAsset.position)
        )
    ).all()
    for link, asset in links:
        assets.setdefault(link.item_id, []).append(asset)
    return pubs, assets


@router.get("/items", response_model=ItemListOut)
async def list_items(
    kind: Optional[str] = Query(default=None, pattern="^(social|blog|idea|newsletter|interview)$"),
    channel: Optional[str] = Query(
        default=None, pattern="^(facebook|instagram|x|website|magazine)$"
    ),
    status: Optional[list[str]] = Query(
        default=None,
        description=(
            "Repeatable: `?status=partial&status=failed` means either. One value "
            "behaves exactly as it did before."
        ),
    ),
    source: Optional[str] = Query(default=None, pattern="^(bot|manual|import|meeting)$"),
    search: Optional[str] = Query(default=None, max_length=200),
    drafts: bool = Query(
        default=False,
        description=(
            "true = the drafts written here. Disjoint from the inbox and from "
            "the timeline; no row is ever in two of the three."
        ),
    ),
    inbox: bool = Query(
        default=False,
        description=(
            "true = the raw material waiting to be triaged (`kind='idea'`). "
            "Combine with `status` to separate pending from handled."
        ),
    ),
    scheduled: Optional[bool] = Query(
        default=None,
        description="true = has a plan time, false = has none. Omit for both.",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The timeline: newest first, which is how a catalogue of published work reads.

    ⚠️ **`drafts` splits this into two disjoint views, and it had to.** SO-2 Teil
    A introduced a row that this route could see and did not understand: a draft
    carries the creation time in `occurred_at` (the column is NOT NULL and the
    timeline sorts on it), so every new draft would have landed at position 1 of
    "what went out" — ahead of everything that actually did.

    The condition for "a draft written here" is `source = 'manual' AND status =
    'draft'`, and neither half alone is right:

      * `status = 'draft'` alone also catches imported rows — `draft` is the
        column default, so it is what the backfill wrote for anything it could
        not call published;
      * `scheduled_at IS NOT NULL` alone misses the COMMON case, because the
        plan time is optional and most drafts are simply unplanned.

    ⚠️ **`status` takes SEVERAL values since SO-2 Teil D**, and the reason is a
    trap rather than a convenience. The drafts screen has to show what needs
    attention — `partial` and `failed` — and the obvious shortcut is to fetch
    the last ten entries and filter them in the browser. That misses an older
    failure sitting behind ten successful posts, which is the one case the
    section exists for. A `LIMIT 10` has to be applied AFTER the condition, so
    the condition has to reach the database.

    ⚠️ **THREE views since BLOG-1, and the third had to be carved out of the
    NEGATION rather than added beside it.** Until BLOG-1 the timeline was
    literally `NOT (source='manual' AND status='draft')`, which is not a
    description of "what went out" — it is "everything else". Two things fell
    through it:

      * **raw material had always been in there.** A `kind='idea'` row is
        `source='bot'`, so it satisfied the negation and sat in the published
        catalogue behind a "Material · Never published" badge. It has a screen
        of its own now, and a catalogue of published work should not carry
        things that were never published.
      * **`used` and `discarded` would have landed there too**, silently, the
        day the migration ran — the same way `planned` slipped into the channel
        filter in SO-2 Teil A. A negation admits every value nobody thought of.

    So the three views are three POSITIVE expressions, mutually exclusive and
    exhaustive by construction, and `kind='idea'` is the first cut. An idea
    belongs to the inbox whatever its source: a hand-written "Material" entry is
    material, and having it land somewhere else depending on who typed it would
    be a rule nobody can hold in their head.
    """
    if inbox and drafts:
        raise HTTPException(422, "inbox and drafts are two views — ask for one.")

    filters = [tenant_scope(ContentItem, perms)]

    is_material = ContentItem.kind == INBOX_KIND
    # ⚠️ `WRITABLE_SOURCES`, not `== 'manual'` (INTERVIEW-1): an article created
    # from an interview is `source='meeting'` and is as much "written here" as a
    # hand-typed draft. With the old equality it would have fallen through the
    # negation into the PUBLISHED timeline on the day it was created.
    written_here = ContentItem.source.in_(WRITABLE_SOURCES) & (ContentItem.status == "draft")
    if inbox:
        filters.append(is_material)
    elif drafts:
        filters.append(~is_material & written_here)
    else:
        filters.append(~is_material & ~written_here)

    if kind:
        filters.append(ContentItem.kind == kind)
    if status:
        # Validated by hand rather than with `pattern=`, which applies to the
        # whole repeated parameter rather than to each value and would let
        # `?status=draft&status=nonsense` through. The message names the bad
        # value: "unknown status" without saying which one sends the reader
        # back to the network tab.
        unknown = sorted({value for value in status if value not in ITEM_STATUSES})
        if unknown:
            raise HTTPException(
                422, f"Unknown status: {', '.join(unknown)}"
            )
        filters.append(ContentItem.status.in_(status))
    if source:
        filters.append(ContentItem.source == source)
    if scheduled is not None:
        filters.append(
            ContentItem.scheduled_at.isnot(None)
            if scheduled
            else ContentItem.scheduled_at.is_(None)
        )
    if search:
        pattern = f"%{search}%"
        filters.append(
            ContentItem.body.ilike(pattern) | ContentItem.title.ilike(pattern)
        )
    if channel:
        # A subquery rather than a join: an item with three publications would
        # otherwise appear three times, and the fix for that (DISTINCT) breaks
        # the count.
        #
        # ⚠️ **The condition on the publication's own status is not optional.**
        # Without it — which is how this stood until SO-2 Teil A — a draft that
        # is merely INTENDED for Facebook answers "what went out on Facebook".
        # In the draft view the question flips: there "channel=facebook" can
        # only sensibly mean "planned for Facebook", since nothing in that view
        # has been anywhere yet.
        wanted_statuses = ("planned",) if drafts else PUBLICATION_REALIZED_STATUSES
        filters.append(
            ContentItem.id.in_(
                select(ContentPublication.item_id).where(
                    ContentPublication.channel == channel,
                    ContentPublication.status.in_(wanted_statuses),
                )
            )
        )

    total = (
        await session.exec(select(func.count()).select_from(ContentItem).where(*filters))
    ).one()

    # What went out reads newest-first; what is coming up reads soonest-first,
    # with the unplanned ones after them. Two different questions, two orders.
    # `id DESC` last in both cases because equal timestamps are common here (an
    # imported round shares one across its channels) and Postgres would
    # otherwise be free to return them in any order, which makes a test flaky
    # rather than wrong.
    #
    # ⚠️ **The inbox reads OLDEST first, and it is the only view that does.**
    # `occurred_at` IS the ordering there (the operator’s choice in the BLOG-1 scope
    # sync, over a separate rank column), and the order material is read in is
    # the order it will be told in — a trip starts at the beginning. `id ASC`
    # behind it for the same tie-break reason, pointing the same way.
    if inbox:
        order = (ContentItem.occurred_at.asc(), ContentItem.id.asc())
    elif drafts:
        order = (ContentItem.scheduled_at.asc().nullslast(), ContentItem.id.desc())
    else:
        order = (ContentItem.occurred_at.desc(), ContentItem.id.desc())
    items = (
        await session.exec(
            select(ContentItem).where(*filters).order_by(*order).limit(limit).offset(offset)
        )
    ).all()

    pubs, assets = await _load_children(session, list(items))
    return ItemListOut(
        total=total,
        items=[
            _item_out(item, pubs.get(item.id, []), assets.get(item.id, []))
            for item in items
        ],
    )


@router.get("/items/{item_id}", response_model=ItemOut)
async def get_item(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    item = (
        await session.exec(
            select(ContentItem).where(
                ContentItem.id == item_id, tenant_scope(ContentItem, perms)
            )
        )
    ).first()
    if item is None:
        # 404 rather than 403 for a row in another company: the difference
        # between "does not exist" and "exists but not yours" is itself
        # information.
        raise HTTPException(404, "Not found")
    pubs, assets = await _load_children(session, [item])
    return _item_out(item, pubs.get(item.id, []), assets.get(item.id, []))


@router.get("/assets", response_model=AssetListOut)
async def list_assets(
    kind: Optional[str] = Query(default=None, pattern="^(image|video)$"),
    search: Optional[str] = Query(default=None, max_length=200),
    unused: Optional[bool] = Query(
        default=None,
        description="true = only files no catalogue entry references",
    ),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The bucket. Newest first, and searchable by the alt text the sources carried.

    `unused=true` answers a question SO-0 raised and nobody could answer before:
    32 images sat in the WordPress media library attached to nothing. Here that
    is a filter rather than an archaeology session.
    """
    filters = [tenant_scope(ContentAsset, perms)]
    if kind:
        filters.append(ContentAsset.kind == kind)
    if search:
        pattern = f"%{search}%"
        filters.append(
            ContentAsset.alt_text.ilike(pattern) | ContentAsset.ocr_excerpt.ilike(pattern)
        )
    if unused is not None:
        used = select(ContentItemAsset.asset_id)
        filters.append(
            ContentAsset.id.notin_(used) if unused else ContentAsset.id.in_(used)
        )

    total = (
        await session.exec(select(func.count()).select_from(ContentAsset).where(*filters))
    ).one()
    assets = (
        await session.exec(
            select(ContentAsset)
            .where(*filters)
            .order_by(ContentAsset.created_at.desc(), ContentAsset.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    counts: dict[int, int] = {}
    if assets:
        rows = (
            await session.exec(
                select(ContentItemAsset.asset_id, func.count())
                .where(ContentItemAsset.asset_id.in_([a.id for a in assets]))
                .group_by(ContentItemAsset.asset_id)
            )
        ).all()
        counts = {asset_id: count for asset_id, count in rows}

    return AssetListOut(
        total=total,
        assets=[_asset_out(a, counts.get(a.id, 0)) for a in assets],
    )


class PullReport(BaseModel):
    """Whatever the importer reported, verbatim.

    ⚠️ `extra='allow'` is the ONE deliberate exception to the house rule in this
    file. The report is a diagnostic the importer composes — per-source counts,
    per-source errors, deletions — and pinning its shape here would mean editing
    two files every time a source is added, with the failure mode being a
    silently dropped field in the half nobody looks at until something breaks.
    """

    model_config = ConfigDict(extra="allow")


@router.post("/pull", response_model=PullReport)
async def trigger_pull(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Run the importer now, on this request's session.

    A POST, so `require_module` demands `manage` rather than `view` — the level
    is derived from the method (`core/permissions.py`). It writes nothing of its
    own: it runs exactly what the hourly job runs, and it exists because a
    backfill should not have to wait for a tick.
    """
    return PullReport(**await content_import.run_with_session(session))


# ══════════════════════════════════════════════════════════════════════════════
# The writing half — drafts (SO-2 Teil A)
#
# Everything below creates or changes rows a PERSON typed, and nothing below
# reaches a channel. The rules that hold across all of it, said once instead of
# five times:
#
#   * **Only `source='manual'` is writable.** The importer is idempotent and
#     rewrites its own rows on the next run, so an edit to one would be silently
#     gone — a change that leaves no trace is worse than a refusal.
#   * **The channel list is a REPLACEMENT, never an addition**, on every path
#     that accepts one. Two routes writing the same rows by different rules is a
#     trap; there is one rule.
#   * **Planned rows are the only ones these routes may delete.** A `published`
#     row on the same channel is history, and editing a draft must not erase it.
#   * The rights level falls out of the HTTP method (`require_module`: GET →
#     `view`, everything else → `manage`), inherited from the router include in
#     `router.py`. Nothing here re-declares it, and the second half of the gate
#     test exists because that inheritance is an assumption, not a guarantee.
# ══════════════════════════════════════════════════════════════════════════════

#: `reply` is in ITEM_KINDS since XE-1 and must not be writable here: a reply is
#: something X says one of our tweets IS, recorded by the importer. A composer
#: draft of kind `reply` would be a catalogue entry claiming a conversation that
#: never took place — and nothing in the ERP could post it, because X refuses
#: programmatic replies.
REPLY_NOT_DRAFTABLE = (
    "Replies are posted on X and recorded by the import; they cannot be drafted here."
)

#: INTERVIEW-1: an interview article is made at the recording ("Create article
#: from interview"), which is where the consent, the transcript and the
#: interviewee are. A composer draft of kind `interview` would be an interview
#: article without an interview — no quotes to check, no approval to require.
INTERVIEW_NOT_DRAFTABLE = (
    "Interview articles are created from a recorded interview, with “Create article from "
    "interview” on the recording."
)


def _assert_kind_change(item: ContentItem, new_kind: Optional[str]) -> None:
    """409 for a type change into or out of `interview`.

    Out of it would take an article past its quote check and its approval with
    one click on the type selector; into it would make an interview article out
    of something that never was one.
    """
    if new_kind is None or new_kind == item.kind:
        return
    if item.kind == "interview":
        raise HTTPException(
            409, "An interview article stays an interview article: its quotes and the "
            "interviewee's approval belong to it.",
        )
    if new_kind == "interview":
        raise HTTPException(409, INTERVIEW_NOT_DRAFTABLE)


class DraftIn(BaseModel):
    """A new draft, as typed."""

    model_config = ConfigDict(extra="forbid")

    kind: str = "social"
    title: Optional[str] = None
    body: str = ""
    channels: list[str] = []
    #: In order. Position 0 becomes the preview, which is what
    #: `models/content.py` says `position` is for.
    asset_ids: list[int] = []
    scheduled_at: Optional[datetime] = None
    #: BLOG-STREAMLINE: the German side, the original language and the notes.
    title_de: Optional[str] = Field(default=None, max_length=500)
    body_de: str = Field(default="", max_length=200_000)
    source_lang: Literal["en", "de"] = "en"
    notes: str = Field(default="", max_length=200_000)

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, value: str) -> str:
        if value not in ITEM_KINDS:
            raise ValueError(f"Unknown kind: {value}")
        if value == "reply":
            raise ValueError(REPLY_NOT_DRAFTABLE)
        if value == "interview":
            raise ValueError(INTERVIEW_NOT_DRAFTABLE)
        return value

    @field_validator("channels")
    @classmethod
    def _known_channels(cls, value: list[str]) -> list[str]:
        return _check_channels(value)

    @field_validator("scheduled_at")
    @classmethod
    def _as_naive_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return None if value is None else to_naive_utc(value)


class DraftUpdate(BaseModel):
    """A change to a draft. Absent field = untouched; present field = replaced.

    ⚠️ The difference matters most for `channels` and `asset_ids`, where the two
    readings are far apart: leaving the key out changes nothing, while sending
    `[]` clears the set. `model_fields_set` is what tells them apart — a plain
    `is None` check cannot, because `null` is also how `scheduled_at` is
    cleared.
    """

    model_config = ConfigDict(extra="forbid")

    #: ⚠️ This field was missing, and the gap was invisible from the backend
    #: side: the composer offers a type selector on an existing draft and sends
    #: the whole form, so EVERY edit answered 422 against `extra='forbid'` while
    #: the route tests — which send only what the schema knows — stayed green.
    #: Found by clicking it in the browser (2026-08-21), which is the only place
    #: a schema and its one caller are compared.
    kind: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    channels: Optional[list[str]] = None
    asset_ids: Optional[list[int]] = None
    title_de: Optional[str] = Field(default=None, max_length=500)
    body_de: Optional[str] = Field(default=None, max_length=200_000)
    source_lang: Optional[Literal["en", "de"]] = None
    notes: Optional[str] = Field(default=None, max_length=200_000)
    scheduled_at: Optional[datetime] = None
    #: **The inbox's ordering** (BLOG-1). Accepted for `kind='idea'` only — the
    #: route answers 422 otherwise, and that narrowness is the point: on
    #: anything else this column is the creation time of a draft or the send
    #: time of a post, and letting a caller set it there would let somebody
    #: rewrite when a published round went out.
    #:
    #: Naive UTC like every datetime here, and NOT checked against the clock:
    #: material is usually from the past, which is the opposite of a plan time.
    occurred_at: Optional[datetime] = None

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in ITEM_KINDS:
            raise ValueError(f"Unknown kind: {value}")
        if value == "reply":
            raise ValueError(REPLY_NOT_DRAFTABLE)
        return value

    @field_validator("occurred_at")
    @classmethod
    def _occurred_as_naive_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return None if value is None else to_naive_utc(value)

    @field_validator("channels")
    @classmethod
    def _known_channels(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        return None if value is None else _check_channels(value)

    @field_validator("scheduled_at")
    @classmethod
    def _as_naive_utc(cls, value: Optional[datetime]) -> Optional[datetime]:
        return None if value is None else to_naive_utc(value)


class ScheduleIn(BaseModel):
    """Plan time and target channels together.

    The narrower shape of the write PATCH already performs, not a second
    mechanism: both replace the channel set outright. It exists because
    "schedule this" is one action to a person, and a PATCH that had to carry the
    unchanged body along to say so would be a worse API.
    """

    model_config = ConfigDict(extra="forbid")

    scheduled_at: datetime
    channels: list[str] = []

    @field_validator("channels")
    @classmethod
    def _known_channels(cls, value: list[str]) -> list[str]:
        return _check_channels(value)

    @field_validator("scheduled_at")
    @classmethod
    def _as_naive_utc(cls, value: datetime) -> datetime:
        return to_naive_utc(value)


def _reject_past_plans(when: Optional[datetime]) -> None:
    """A plan whose time has already gone is not a plan → 422.

    ⚠️ Both sides are naive UTC, which is why `to_naive_utc` has to have run
    FIRST. Comparing against local time would reject every plan for the next two
    hours in SAST — and would look entirely correct while doing it.
    """
    if when is None:
        return
    if when < naive_utc_now() - SCHEDULE_TOLERANCE:
        raise HTTPException(422, "That time has already passed. Pick a later one.")


def _resolve_tenant(user: User, perms: Permissions) -> int:
    """The company a new row belongs to: the caller's, never the body's."""
    tenant_id = user.default_tenant_id
    if tenant_id is None:
        # Said out loud rather than left to the NOT NULL constraint, which would
        # answer 500, or to `assert_tenant_allowed`, which would answer 404
        # because `None not in perms.tenant_ids` is true. Neither names it.
        raise HTTPException(422, "No active company selected")
    assert_tenant_allowed(tenant_id, perms)
    return tenant_id


async def _new_item_tenant(
    session: AsyncSession, kind: str, user: User, perms: Permissions
) -> int:
    """The company a NEW entry belongs to.

    ⚠️ **A blog article belongs to the company the website belongs to**, not
    to the one that happens to be active (BLOG-STREAMLINE, scope sync
    2026-11-19). Draft 292 was written with tenant A active, the website is
    tenant B's, and the publish refused it with "belongs to another company"
    while the only way out was SQL. Same finding, same fix as `combine`
    (2026-08-23): the content of the row knows its company, the switcher does
    not. Only when the caller may hold that company; otherwise the old rule.
    """
    if kind == "blog":
        site = await content_import.resolve_tenant_id(session)
        if site is not None and site in perms.tenant_ids:
            return site
    return _resolve_tenant(user, perms)


def _place_languages(item: ContentItem) -> Optional[str]:
    """Keep a blog article's two sides in the right tabs; a sentence if moved.

    the operator’s scope sync: two tabs, English and German, write in either, and if
    German lands in the English tab the system notices and moves it. Only
    where it is unambiguous (`content_lang.detect`) and only into an EMPTY
    side, so nothing the author wrote is ever overwritten.
    """
    if item.kind != "blog":
        return None
    en_text = (item.body or "").strip()
    de_text = (item.body_de or "").strip()
    notice = None
    if en_text and not de_text and content_lang.detect(item.body) == "de":
        item.body_de, item.body = item.body, ""
        if (item.title or "").strip() and not (item.title_de or "").strip():
            item.title_de, item.title = item.title, None
        notice = "The text is German, so it moved to the German tab. Translate fills the English one."
    elif de_text and not en_text and content_lang.detect(item.body_de) == "en":
        item.body, item.body_de = item.body_de, ""
        if (item.title_de or "").strip() and not (item.title or "").strip():
            item.title, item.title_de = item.title_de, None
        notice = "The text is English, so it moved to the English tab. Translate fills the German one."
    # One side written, the other empty: the written side IS the original.
    en_text = (item.body or "").strip()
    de_text = (item.body_de or "").strip()
    if en_text and not de_text:
        item.source_lang = "en"
    elif de_text and not en_text:
        item.source_lang = "de"
    return notice


async def _load_item(session: AsyncSession, item_id: int, perms: Permissions) -> ContentItem:
    """One entry the caller may see, or 404.

    404 and not 403 for another company's row, matching every by-id read in this
    file: "exists but is not yours" is itself information.
    """
    item = (
        await session.exec(
            select(ContentItem).where(
                ContentItem.id == item_id, tenant_scope(ContentItem, perms)
            )
        )
    ).first()
    if item is None:
        raise HTTPException(404, "Not found")
    return item


def _assert_writable(item: ContentItem) -> None:
    """409 for anything the importer owns. Raw material is not that.

    The message says WHY rather than merely no, because the honest answer is not
    "you may not" but "it would not last": `content_import` matches on
    `(channel, external_id)` and writes its own version back on the next hourly
    run.

    ⚠️ **And for `kind='idea'` that reason is FALSE — measured, not assumed.**
    `content_import._write` handles material in its own branch and it is
    INSERT-ONLY: `if existing_item is not None: continue`. It has never rewritten
    an existing idea and structurally cannot. So this guard was protecting nine
    rows from nothing, while closing every write path to the one screen those
    rows exist for. BLOG-1 opens it for material only; the guard stands
    unchanged for the published rows the importer really does own.

    ⚠️ **This is not a licence to delete material** — see `delete_draft`. A hard
    delete DOES get undone by the importer, because it re-reads the folder.
    """
    if item.kind == INBOX_KIND:
        return
    if item.source not in WRITABLE_SOURCES:
        raise HTTPException(
            409,
            "This entry came from a channel, so the importer owns it — an edit "
            "here would be overwritten on the next collection run. Only entries "
            "written in this screen can be changed.",
        )


def _assert_material(item: ContentItem) -> None:
    """409 for anything that is not raw material. Guards the inbox routes."""
    if item.kind != INBOX_KIND:
        raise HTTPException(
            409,
            "This is not raw material, so it is not in the inbox. Merging, "
            "discarding and restoring apply to collected material only.",
        )


def _assert_still_a_draft(item: ContentItem) -> None:
    """409 for an entry that has already been out. The composer edits DRAFTS.

    ⚠️ **This guard is new in SO-2 Teil C and it closes a hole that session
    opened.** Until Teil C a hand-written entry never left `status='draft'` —
    nothing could publish it — so `_assert_writable` alone was the whole rule
    and it held. The moment the bot reports back, a `manual` entry can be
    `published`, `partial` or `failed`, and without this guard `PATCH`,
    `/schedule` and `/unschedule` would happily rewrite the body, the plan time
    and the channel list of a post that is already on Facebook. The record of
    what went out would then say something else.

    `delete_draft` has carried exactly this check inline since Teil A; it now
    reads from here so there is one sentence rather than two that can drift.

    ⚠️ **`failed` is refused too, and that is deliberate rather than an
    oversight.** Re-scheduling a round that failed is a tempting shortcut, but
    it would mean one entry carrying two attempts — and the second attempt's
    outcome would overwrite the first one's reason. A fresh entry keeps both
    facts. What a person CAN still do is record a retry they made by hand:
    `POST /content/publications` accepts a new verdict on a `failed` channel.

    ⚠️ **One way back since 2026-10-19:** `POST /items/{id}/reopen` turns a
    round that reached NO channel into a draft again. It is a route of its own
    rather than a hole in this guard — see there for why `failed` qualifies and
    `partial` does not.
    """
    if item.status in INBOX_HANDLED_STATUSES:
        # ⚠️ A separate message, because the one below would be a lie about
        # material: a discarded idea never went anywhere. Saying "it has already
        # gone out" about a photo somebody threw away sends the reader looking
        # for a post that does not exist.
        raise HTTPException(
            409,
            "This material has left the inbox, so it cannot be edited. Put it "
            "back first if you want to work on it again.",
        )
    if item.status != "draft":
        raise HTTPException(
            409,
            "This entry has already gone out, so it is part of the record rather "
            "than a draft. Write a new entry for another round.",
        )


async def _replace_planned_channels(
    session: AsyncSession, item: ContentItem, channels: list[str]
) -> None:
    """Make the planned channel set exactly `channels`.

    Idempotent by construction, and that is what makes a repeated
    `POST .../schedule` end in one row rather than two: a channel already
    planned is left alone rather than inserted again.

    ⚠️ **Only `planned` rows are touched.** A `published` row for the same
    channel is the record of something that happened; deleting it because
    somebody edited the draft would rewrite history to tidy up a form.

    ⚠️ **And a channel that has already been ATTEMPTED gets no new planned row**
    (SO-2 Teil C). Before Teil C this could not arise — a hand-written entry
    never left `draft`, so its rows were all `planned`. Now one can: three
    channels planned, Facebook reported `failed`, the other two still waiting,
    and the item still a draft. Editing the channel list at that moment used to
    INSERT a second Facebook row next to the failed one, and the partial unique
    index cannot catch it (it only counts `planned` rows). Two rows for one
    channel would then make `report_publications` pick between them by
    dictionary order, which is a coin toss over which verdict survives.

    The rule this settles: **one row per channel per entry, and an attempt that
    has happened stays the record of it.** Someone who wants to try that channel
    again writes a new entry — two attempts are two facts, not one row edited
    twice.
    """
    rows = (
        await session.exec(
            select(ContentPublication).where(ContentPublication.item_id == item.id)
        )
    ).all()
    planned = {row.channel: row for row in rows if row.status == "planned"}
    attempted = {row.channel for row in rows if row.status != "planned"}

    for channel, row in planned.items():
        if channel not in channels:
            await session.delete(row)
    for channel in channels:
        if channel not in planned and channel not in attempted:
            session.add(
                ContentPublication(
                    item_id=item.id,
                    channel=channel,
                    status="planned",
                    # NULL for all three: nothing has happened on this channel.
                    external_id=None,
                    permalink=None,
                    published_at=None,
                    text="",
                )
            )


async def _replace_assets(
    session: AsyncSession, item: ContentItem, asset_ids: list[int], perms: Permissions
) -> None:
    """Make the attached assets exactly `asset_ids`, in that order.

    The order is the payload: `position` 0 is the preview, and Instagram
    carousels and X galleries are shown in it.
    """
    ids = list(dict.fromkeys(asset_ids))
    if ids:
        owned = set(
            (
                await session.exec(
                    select(ContentAsset.id).where(
                        ContentAsset.id.in_(ids), tenant_scope(ContentAsset, perms)
                    )
                )
            ).all()
        )
        missing = [asset_id for asset_id in ids if asset_id not in owned]
        if missing:
            # 404 rather than 422, for the same reason the by-id reads do it:
            # "that id belongs to another company" is information about another
            # company. An id that never existed answers identically.
            raise HTTPException(404, "Not found")

    await session.exec(
        sa_delete(ContentItemAsset).where(ContentItemAsset.item_id == item.id)
    )
    for position, asset_id in enumerate(ids):
        session.add(
            ContentItemAsset(item_id=item.id, asset_id=asset_id, position=position)
        )


async def _fresh(session: AsyncSession, item: ContentItem) -> ItemOut:
    """Commit, then re-read the children, so the response is what was stored."""
    await session.commit()
    await session.refresh(item)
    pubs, assets = await _load_children(session, [item])
    return _item_out(item, pubs.get(item.id, []), assets.get(item.id, []))


@router.post("/items", response_model=ItemOut, status_code=201)
async def create_draft(
    body: DraftIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Write a draft here, in the ERP, where it survives a restart.

    ⚠️ **`occurred_at` gets the creation time, and that is not a placeholder to
    be cleaned up later.** The column is NOT NULL and means "when this
    happened"; the draft timeline never sorts on it, and `list_items` keeps
    drafts out of the published view entirely, so the value is never read as a
    claim that this went out. Putting the PLAN time there instead — the obvious
    shortcut, since it is the date on everybody's mind — would put the future
    into the column the published timeline sorts by.
    """
    tenant_id = await _new_item_tenant(session, body.kind, user, perms)
    _reject_past_plans(body.scheduled_at)
    bad = content_sections.invalid_youtube_markers(body.body) + content_sections.invalid_youtube_markers(
        body.body_de
    )
    if bad:
        raise HTTPException(422, f"Not a video marker: {', '.join(bad[:3])}.")

    now = naive_utc_now()
    item = ContentItem(
        tenant_id=tenant_id,
        kind=body.kind,
        status="draft",
        source="manual",
        # NULL, and the constraint permits it: `uq_content_item_source` is
        # `(tenant_id, kind, source_key)` and Postgres holds NULLs distinct, so
        # any number of hand-written drafts fit alongside each other.
        source_key=None,
        title=body.title,
        body=body.body,
        occurred_at=now,
        scheduled_at=body.scheduled_at,
        # Only when there IS a plan. A draft nobody scheduled has no scheduler,
        # and writing one anyway would make the column lie in the quiet way.
        scheduled_by_user_id=user.id if body.scheduled_at is not None else None,
        title_de=body.title_de,
        body_de=body.body_de,
        source_lang=body.source_lang,
        notes=body.notes,
        created_at=now,
        updated_at=now,
    )
    notice = _place_languages(item)
    session.add(item)
    await session.flush()

    await _replace_planned_channels(session, item, body.channels)
    await _replace_assets(session, item, body.asset_ids, perms)
    out = await _fresh(session, item)
    out.notice = notice
    return out


@router.patch("/items/{item_id}", response_model=ItemOut)
async def update_draft(
    item_id: int,
    body: DraftUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Change a draft. Only the fields actually sent are touched."""
    item = await _load_item(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)

    fields = body.model_fields_set
    if "kind" in fields:
        _assert_kind_change(item, body.kind)
    if "body" in fields or "body_de" in fields:
        # INTERVIEW-1, Baustein G: a video marker is the 11-character ID and
        # nothing else. A malformed one is refused here, with the marker named,
        # rather than becoming a video that is silently not there.
        bad = content_sections.invalid_youtube_markers(
            (body.body or "") + "\n" + (body.body_de or "")
        )
        if bad:
            raise HTTPException(
                422,
                f"Not a video marker: {', '.join(bad[:3])}. Add videos with the YouTube "
                "field, which writes the marker for you.",
            )
    if item.kind == "interview" and (
        ("scheduled_at" in fields and body.scheduled_at is not None)
        or ("channels" in fields and body.channels)
    ):
        raise HTTPException(
            409,
            "An interview article leaves through its own panel (WordPress or the magazine "
            "export), after the interviewee approved it. It has no channels and no plan time.",
        )
    if "kind" in fields and body.kind is not None:
        item.kind = body.kind
    if "title" in fields:
        item.title = body.title
    if "body" in fields:
        item.body = body.body or ""
    if "title_de" in fields:
        item.title_de = (body.title_de or "").strip() or None
    if "body_de" in fields:
        item.body_de = body.body_de or ""
    if "notes" in fields:
        item.notes = body.notes or ""
    if "source_lang" in fields and body.source_lang is not None:
        item.source_lang = body.source_lang
    notice = _place_languages(item)

    if "occurred_at" in fields:
        # ⚠️ Read AFTER `kind` was applied, on purpose: a caller that turns an
        # idea into a social round in the same PATCH is no longer editing the
        # inbox, and its ordering should not follow it out.
        if item.kind != INBOX_KIND:
            raise HTTPException(
                422,
                "The date can only be set on collected material — it is the "
                "inbox's ordering. On anything else it says when the entry "
                "went out, and that is the record.",
            )
        if body.occurred_at is None:
            # The column is NOT NULL. `null` is how `scheduled_at` is cleared,
            # so a caller reaching for the same shape here gets a sentence
            # instead of a 500 from the database.
            raise HTTPException(422, "Material always has a date. Pick one.")
        item.occurred_at = body.occurred_at

    # ⚠️ **The SECOND door to the posting queue, and it took finding.** Refusing
    # material at `/schedule` closes one of two paths: this route sets
    # `scheduled_at` and the channel set as well, so a PATCH could have queued a
    # photo the composer would never have offered to queue. Both doors carry the
    # same rule now.
    #
    # Read AFTER `kind` was applied: turning material into a social round and
    # giving it channels in one PATCH is a legitimate thing to do, and by then
    # it is not material any more. CLEARING is allowed either way — `null` and
    # `[]` take something away rather than queueing it.
    if item.kind == INBOX_KIND and (
        ("scheduled_at" in fields and body.scheduled_at is not None)
        or ("channels" in fields and body.channels)
    ):
        raise HTTPException(
            409,
            "Collected material is not a post, so it has no channels and no "
            "time. Pull it into an article first, or change its type.",
        )

    if "scheduled_at" in fields and body.scheduled_at != item.scheduled_at:
        # ⚠️ Only a CHANGED plan time is checked against the clock. An overdue
        # draft has to stay editable — a PATCH that only fixes a typo and echoes
        # the existing plan time back would otherwise answer 422, and the whole
        # point of leaving overdue drafts alone (scope sync, 2026-08-21) is that
        # they keep working.
        _reject_past_plans(body.scheduled_at)
        item.scheduled_at = body.scheduled_at
        item.scheduled_by_user_id = user.id if body.scheduled_at is not None else None

    item.updated_at = naive_utc_now()
    session.add(item)

    if "channels" in fields:
        await _replace_planned_channels(session, item, body.channels or [])
    if "asset_ids" in fields:
        await _replace_assets(session, item, body.asset_ids or [], perms)

    # ⚠️ **Clearing the plan time does NOT clear the channels here**, and that is
    # a deliberate difference from `/unschedule`. An earlier version coupled
    # them — "a draft with no time has no channels" — which is tidy and wrong at
    # the only place it shows: the composer sends the whole form, so picking
    # channels before deciding on a time made the selection vanish on save, with
    # nothing said. "Facebook and Instagram, when I get to it" is an ordinary
    # state of a draft.
    #
    # `/unschedule` still clears both, because there the person asked for it in
    # so many words. And nothing can leak out of a channel row without a time:
    # Teil C looks for `scheduled_at IS NOT NULL`.
    out = await _fresh(session, item)
    out.notice = notice
    return out


class AssetUpdate(BaseModel):
    """BLOG-STREAMLINE: the description of ONE picture, whatever its origin."""

    model_config = ConfigDict(extra="forbid")

    alt_text: str = Field(max_length=500)


@router.patch("/assets/{asset_id}", response_model=AssetOut)
async def update_asset(
    asset_id: int,
    body: AssetUpdate,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Set a picture's description (alt text).

    Until now only the cover (website panel) and a fresh upload could carry
    one; of the four Fiona pictures three had none and one a wrong one, and
    the site got `<x-img alt="">`. Imported pictures too: the description is
    ours, the importer never rewrites `alt_text` of an existing asset.
    """
    asset = (
        await session.exec(
            select(ContentAsset).where(
                ContentAsset.id == asset_id, tenant_scope(ContentAsset, perms)
            )
        )
    ).first()
    if asset is None:
        raise HTTPException(404, "Not found")
    asset.alt_text = body.alt_text.strip() or None
    session.add(asset)
    await session.commit()
    await session.refresh(asset)
    return _asset_out(asset)


@router.post("/items/{item_id}/schedule", response_model=ItemOut)
async def schedule_draft(
    item_id: int,
    body: ScheduleIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Set the plan time and the target channels.

    **Idempotent.** Calling it twice with the same body leaves the same single
    row per channel, not two — `_replace_planned_channels` inserts only what is
    missing, and the partial unique index in `models/content.py` catches any
    path that ever gets past it.

    ⚠️ **Material cannot be scheduled, and BLOG-1 had to say so out loud.**
    Before it, `_assert_writable` refused every collected idea and the question
    never arose; now that the inbox can write to them, "schedule this photo for
    Facebook on Tuesday" is a reachable request. It is also a real hazard rather
    than a nonsense one: a HAND-WRITTEN item of kind `idea` is
    `source='manual', status='draft'`, which is exactly the pair
    `list_due_drafts` fetches — so the bot would have posted raw material as if
    it were a composed round. The way out of the inbox is `/items/combine`,
    which produces a blog draft somebody then writes.
    """
    item = await _load_item(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)
    if item.kind == INBOX_KIND:
        raise HTTPException(
            409,
            "Collected material is not a post, so it cannot be scheduled. Pull "
            "it into an article first, or change its type.",
        )
    if item.kind == "interview":
        raise HTTPException(
            409,
            "An interview article is not scheduled: it leaves through WordPress or the "
            "magazine export once the interviewee approved it.",
        )
    _reject_past_plans(body.scheduled_at)

    item.scheduled_at = body.scheduled_at
    item.scheduled_by_user_id = user.id
    item.updated_at = naive_utc_now()
    session.add(item)

    await _replace_planned_channels(session, item, body.channels)
    return await _fresh(session, item)


@router.post("/items/{item_id}/unschedule", response_model=ItemOut)
async def unschedule_draft(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Take back the plan: no time, no planned channels, no planner.

    200 on a draft that was never scheduled, and nothing happens. A 404 there
    would be answering a question nobody asked — the caller wants it unplanned,
    and it is.
    """
    item = await _load_item(session, item_id, perms)
    _assert_writable(item)
    _assert_still_a_draft(item)

    item.scheduled_at = None
    item.scheduled_by_user_id = None
    item.updated_at = naive_utc_now()
    session.add(item)

    await _replace_planned_channels(session, item, [])
    return await _fresh(session, item)


@router.post("/items/{item_id}/reopen", response_model=ItemOut)
async def reopen_failed(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Turn a round that reached NO channel back into a draft, to plan it again.

    the operator, 2026-10-19, after an internet outage on the box: two rounds failed
    on every channel with DNS and timeout errors, and the drafts screen showed
    them under "Needs attention" with nothing to press. *"ich möchte, dass
    drafts, die gefailed sind, neu planbar werden"*.

    ⚠️ **This is the exception `_assert_still_a_draft` names, and it is
    narrow on purpose: `failed` only, never `partial`.** The reason that guard
    refuses re-scheduling — one entry carrying two attempts, the second
    overwriting the first one's record — rests on there BEING a record. A
    `failed` round put nothing on any channel: no post id, no permalink,
    nothing the catalogue has to remember. What is lost is the error text, and
    the operator chose that over a copy (scope sync, 2026-10-19). A `partial` round
    did reach a channel, so it stays the record and "Use again" is its way out.

    WHAT HAPPENS
    ------------
      * every `failed` row becomes `planned` again — same row, error cleared —
        so the composer opens with the same channels ticked;
      * the plan time is cleared: the old one is in the past, and a draft that
        came back with it would be "Too late to send" or, worse, picked up by
        the bot the moment it is reopened inside the grace window;
      * the entry is `draft` again, so it leaves "Needs attention" and the
        timeline and is back in the drafts list.
    """
    item = await _load_item(session, item_id, perms)
    _assert_writable(item)
    if item.status != "failed":
        raise HTTPException(
            409,
            "Only a round that reached no channel can be planned again. One that "
            "reached some is part of the record — use it again as a new entry.",
        )
    rows = (
        await session.exec(
            select(ContentPublication).where(ContentPublication.item_id == item.id)
        )
    ).all()
    # `failed` on the item says no channel published, not that every row is
    # `failed`: a `deleted` row is the importer's word, and turning it into a
    # plan would rewrite something this route does not own.
    if any(row.status != "failed" for row in rows):
        raise HTTPException(
            409,
            "This entry carries a channel status other than failed, so it cannot "
            "be planned again in place. Use it again as a new entry.",
        )

    now = naive_utc_now()
    for row in rows:
        row.status = "planned"
        row.error = None
        row.text = ""
        row.checked_at = None
        session.add(row)

    item.status = "draft"
    item.scheduled_at = None
    item.scheduled_by_user_id = None
    item.updated_at = now
    session.add(item)
    return await _fresh(session, item)


@router.post("/items/{item_id}/clone", response_model=ItemOut, status_code=201)
async def clone_item(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Use an entry again: a NEW draft carrying its text and its pictures.

    the operator, SO-2 Teil D: *"library ist noch nicht wirklich nutzbar (bspw.
    re-use this item, oder edit / clone and use)"*. The catalogue has held the
    material since SO-1 and there was no way to reach for it — every reuse
    meant retyping the caption and hunting the photo in the library.

    ⚠️ **The original is never touched, and that is the whole shape of this
    route.** The catalogue is the record of what went out; it is read, not
    edited. So this is an INSERT and nothing else — no column on the original
    changes, not even a counter.
    `test_using_an_entry_again_copies_it_and_leaves_the_original_alone` counts
    the rows on both sides.

    WHAT COMES ALONG AND WHAT DOES NOT
    ----------------------------------
      * **Text, title and kind** come along. That is the material.
      * **The pictures come along, in order** (the operator’s scope-sync answer), as
        new `content_item_assets` rows pointing at the SAME `content_assets`.
        No file is copied: reuse is the point of the bucket, and a second copy
        of the same bytes would defeat the deduplication `sha256` exists for.
      * **Channels and plan time do NOT.** They are decisions about one
        sending, not properties of the material, and inheriting last year's
        Tuesday 09:00 is the kind of default that posts something nobody meant
        to post.

    ⚠️ **No `cloned_from` column** (the operator’s scope-sync answer). It is a new
    entry, and a provenance column no surface reads is a migration without a
    reader — the class of column that looks trustworthy precisely because
    nobody checks it.

    ⚠️ **An `import` entry can be cloned, and that is the main case.** The
    material worth reusing is what already went out, and all of that carries
    `source='import'`. `_assert_writable` is deliberately NOT applied here: it
    guards changes to an entry the importer owns, and this changes nothing.
    The COPY is `source='manual'`, so it is editable from the first moment.
    """
    original = await _load_item(session, item_id, perms)
    if original.kind == "interview":
        # A copy would be an interview article with no interview behind it: no
        # transcript to check its quotes against and nobody's approval.
        raise HTTPException(409, INTERVIEW_NOT_DRAFTABLE)

    now = naive_utc_now()
    # ⚠️ The ORIGINAL's company, not the caller's active one. A post belongs to
    # the company that published it, and copying it into another company's
    # catalogue would be a cross-tenant move dressed up as a convenience.
    # `_load_item` has already established the caller may see this row.
    clone = ContentItem(
        tenant_id=original.tenant_id,
        kind=original.kind,
        status="draft",
        source="manual",
        # NULL: this is nobody's row in any source system. The importer's
        # idempotency key must not be duplicated, or the next collection run
        # would find two rows claiming to be the same post.
        source_key=None,
        title=original.title,
        body=original.body,
        # The creation time, exactly as `create_draft` does it, and for the same
        # reason: `occurred_at` is NOT NULL and the published timeline sorts on
        # it. Carrying the original's date over would file a brand-new draft
        # under the day the original went out.
        occurred_at=now,
        scheduled_at=None,
        scheduled_by_user_id=None,
        created_at=now,
        updated_at=now,
    )
    session.add(clone)
    await session.flush()

    ordered = (
        await session.exec(
            select(ContentItemAsset.asset_id)
            .where(ContentItemAsset.item_id == original.id)
            .order_by(ContentItemAsset.position.asc(), ContentItemAsset.id.asc())
        )
    ).all()
    # Through `_replace_assets` rather than a direct insert, so the tenant check
    # on every asset runs here too. It is a no-op in practice (the assets belong
    # to the same company as the item), and that is exactly the kind of filter
    # this project does not skip for being semantically empty.
    await _replace_assets(session, clone, list(ordered), perms)

    return await _fresh(session, clone)


# ── The inbox: triaging what the bot collected (BLOG-1) ─────────────────────
#
# The stage before the composer. Material arrives from `~/knowledge/blog-inbox/`
# and then has to be READ: what is here, what is the same thing twice, what is
# dead, and in what order does it get told. Four operations, and three of them
# are one mechanism with two targets.

#: How much material one call may fold together. Not a performance ceiling — 500
#: ideas would still be a handful of queries — but a shape one: a request naming
#: a thousand ids is a script or a bug, and an article assembled from a thousand
#: captions is neither reviewable nor what anybody meant by it.
COMBINE_MAX_SOURCES = 50

#: What sits between two pieces of material once they share one text. A blank
#: line, which every renderer downstream reads as a paragraph break — rather
#: than a marker like `---`, which somebody would then have to delete by hand
#: from every article. The result is a draft to be rewritten, not a document.
COMBINE_SEPARATOR = "\n\n"


#: The three things a pile of material can become, and the two of them that
#: leave the inbox as something new (BLOG-4 added the third).
#:
#: ⚠️ **`article` and `newsletter` are the same mechanism with a different
#: `kind`**, which is why they are one route and not two. What separates them is
#: not here at all: it is `content_ai.FORMS` (how the draft is written) and the
#: route it eventually leaves through — Divi for one, `newsletter_campaigns` for
#: the other. A third mode is a third line in this tuple plus a `kind`.
COMBINE_MODES: tuple[str, ...] = ("merge", "article", "newsletter")

#: What `mode` produces. `merge` is absent on purpose: its target is an existing
#: row whose kind is already `idea` and must stay that way.
COMBINE_TARGET_KIND: dict[str, str] = {"article": "blog", "newsletter": "newsletter"}


class CombineIn(BaseModel):
    """Fold several pieces of material into one thing.

    ONE ROUTE, THREE BUTTONS, AND THAT IS THE WHOLE DESIGN
    ------------------------------------------------------
    `merge`, `article` and `newsletter` do mechanically the same thing — move
    the pictures, join the texts in date order, take the sources out of the
    inbox — and differ only in WHAT they move it into:

      * **merge** — the target is one of the selected ideas (`keep_id`). This is
        the duplicate case: the same afternoon photographed twice, arriving as
        two folders.
      * **article** — the target is a NEW `kind='blog'` draft. This is the way
        out of the inbox: several distinct pieces of material become the thing
        BLOG-2 will write.
      * **newsletter** — the target is a NEW `kind='newsletter'` draft (BLOG-4).
        the operator’s *"dann haben wir den Kreis wirklich geschlossen: Social,
        Newsletter, Blog"*. Same pile of material, different destination.

    Two routes would have meant two sets of tests for one behaviour, and the
    second set is always the thinner one.

    ⚠️ **Only `article` writes gallery markers**, and the reason is a real
    difference rather than an omission: a marker means "the pictures of this
    piece of material belong here", and a newsletter has nowhere to put them.
    `newsletter_campaigns` holds a subject and two HTML bodies; there is no
    gallery module, no media library and no upload. A marker in that text would
    be machinery that reaches the reader as literal `[gallery:93]`.

    ⚠️ **The sources are marked `used`, never deleted**, for the reason spelled
    out in `models/content.py`: the importer re-reads the folder every run and
    recognises material by `(tenant_id, kind, source_key)`. A deleted row comes
    straight back. The state is what holds it out.
    """

    model_config = ConfigDict(extra="forbid")

    #: `merge`, `article` or `newsletter`.
    mode: str
    #: Every selected piece of material, INCLUDING the one to keep in merge
    #: mode. One list rather than "winner plus losers", because that is what the
    #: screen has: a set of ticked tiles, and then a choice about them.
    item_ids: list[int]
    #: Merge only. Must be one of `item_ids`.
    keep_id: Optional[int] = None
    #: Article and newsletter. Optional, because a title is the writer's job and
    #: an invented one would be the composer's first thing to delete.
    #:
    #: ⚠️ For a newsletter this field eventually becomes the **subject line**
    #: (`POST /items/{id}/campaign`), which is the answer to "who writes the
    #: subject" that BLOG-4's scope sync left open: the operator does, in the field
    #: that already exists, the same way he titles an article. The model is not
    #: asked for one — `NEWSLETTER_SHAPE` explicitly tells it not to write a
    #: subject line — because parsing a subject back out of prose is a guess,
    #: and a guessed subject is the one line 92 people see first.
    title: Optional[str] = None

    @field_validator("mode")
    @classmethod
    def _known_mode(cls, value: str) -> str:
        if value not in COMBINE_MODES:
            raise ValueError(f"mode must be one of {', '.join(COMBINE_MODES)}")
        return value

    @field_validator("item_ids")
    @classmethod
    def _sane_ids(cls, value: list[int]) -> list[int]:
        unique = list(dict.fromkeys(value))
        if not unique:
            raise ValueError("Pick at least one piece of material")
        if len(unique) > COMBINE_MAX_SOURCES:
            raise ValueError(f"At most {COMBINE_MAX_SOURCES} at a time")
        return unique

    @model_validator(mode="after")
    def _mode_fits_its_arguments(self) -> "CombineIn":
        """The cross-field rules, said once.

        ⚠️ Both directions are checked, and the second is the one that would
        have gone unnoticed: a caller sending `mode='article'` WITH a `keep_id`
        has almost certainly meant to merge, and silently ignoring the field
        would answer with a new article and no hint that half the request was
        dropped. Refusing names the confusion.
        """
        if self.mode == "merge":
            if self.keep_id is None:
                raise ValueError("merge needs keep_id — which one survives")
            if self.keep_id not in self.item_ids:
                raise ValueError("keep_id must be one of item_ids")
            if len(self.item_ids) < 2:
                raise ValueError("merge needs at least two pieces of material")
            if self.title is not None:
                raise ValueError("title applies to article mode only")
        else:
            if self.keep_id is not None:
                raise ValueError("keep_id applies to merge mode only")
        return self


@router.post("/items/combine", response_model=ItemOut)
async def combine_material(
    body: CombineIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Merge duplicates, or pull material into a new article or newsletter draft.

    ⚠️ **The pictures are COPIED onto the target, not moved off the sources**,
    and the difference only ever shows in one place — which is why it is worth a
    paragraph. `content_item_assets` is a join table over shared
    `content_assets` rows, so a second link costs one row and no bytes;
    `use_count` correctly starts saying "used twice". What it buys is that
    `/restore` gives back the material AS IT WAS. Moving the links would make
    "discarded is reversible" a half-truth: the tile would come back stripped of
    exactly the pictures that made it worth keeping.

    ⚠️ **All the material must belong to ONE company.** `tenant_scope` admits
    every company the viewer holds — the operator holds both — so without this check a
    tenant B photo could end up linked from an tenant A article, and
    `content_assets` carries its own `tenant_id` that would then disagree with
    the item pointing at it.

    **And the new article inherits the company of its MATERIAL, not the active
    one.** That is deliberate and it is the fix for a finding recorded on
    2026-08-23: `create_draft` takes `user.default_tenant_id`, so both
    hand-written entries on production landed under tenant A while the entire
    catalogue sits under tenant B — because that happened to be the company
    selected at the moment of saving. Material knows which company it belongs
    to; the company switcher does not.
    """
    items = (
        await session.exec(
            select(ContentItem).where(
                ContentItem.id.in_(body.item_ids), tenant_scope(ContentItem, perms)
            )
        )
    ).all()
    by_id = {item.id: item for item in items}
    missing = [item_id for item_id in body.item_ids if item_id not in by_id]
    if missing:
        # 404 rather than 403 for another company's row, matching every by-id
        # read in this file. The ids are named because a silent "not found" over
        # a list of twelve sends the reader to the network tab.
        raise HTTPException(
            404, f"Not found: {', '.join(str(i) for i in missing)}"
        )

    for item in items:
        _assert_material(item)
        if item.status != "draft":
            raise HTTPException(
                409,
                f"Item {item.id} has already left the inbox. Put it back first "
                "if it should go into this one.",
            )

    tenant_ids = {item.tenant_id for item in items}
    if len(tenant_ids) > 1:
        raise HTTPException(
            422,
            "That material belongs to different companies, and pictures cannot "
            "move between them. Combine one company's material at a time.",
        )
    tenant_id = tenant_ids.pop()

    # The order everything downstream inherits: the text order, the picture
    # order, and — through both — the order the story gets told in.
    ordered = sorted(items, key=lambda item: (item.occurred_at, item.id))
    now = naive_utc_now()

    if body.mode == "merge":
        target = by_id[body.keep_id]
        sources = [item for item in ordered if item.id != target.id]
    else:
        target = ContentItem(
            tenant_id=tenant_id,
            kind=COMBINE_TARGET_KIND[body.mode],
            status="draft",
            source="manual",
            source_key=None,
            title=body.title,
            body="",
            # The creation time, exactly as `create_draft` does it and for the
            # same reason: a draft is not in the published timeline, and this
            # column is overwritten with the real send time when it goes out.
            # The period the MATERIAL covers is not lost — every source points
            # here through `merged_into_item_id` and keeps its own date.
            occurred_at=now,
            created_at=now,
            updated_at=now,
        )
        session.add(target)
        await session.flush()
        sources = ordered

    # The target's own text leads in merge mode even when it is not the oldest:
    # somebody chose that tile as the one to keep, and demoting its text below
    # the duplicate's would quietly contradict the choice.
    chunks = [target.body.strip()] if target.body.strip() else []
    chunks += await _fold_material(session, target, sources, markers=body.mode == "article", now=now)
    target.body = COMBINE_SEPARATOR.join(chunks)
    target.updated_at = now
    session.add(target)
    return await _fresh(session, target)


async def _fold_material(
    session: AsyncSession,
    target: ContentItem,
    sources: list[ContentItem],
    *,
    markers: bool,
    now: datetime,
) -> list[str]:
    """Fold material into `target`: copy its pictures over, mark it used, and
    return its text as chunks (with a gallery marker where `markers`).

    Shared by `combine` (the inbox's "pull into an article") and, since
    BLOG-STREAMLINE, by "Add ideas" in the composer, which puts the chunks into
    the article's NOTES instead of its text. One fold, two doors: the gallery
    mapping (`_galleries_for` reads `merged_into_item_id`) must not depend on
    which door the material came through.
    """
    # ── the pictures each source brings, needed before the text ─────────────
    # Read up here rather than further down because the text assembly has to
    # know which sources HAVE pictures: only those get a gallery marker, and a
    # marker that resolves to nothing is noise the model would carry along.
    source_links: dict[int, list[ContentItemAsset]] = {}
    if sources:
        rows = (
            await session.exec(
                select(ContentItemAsset)
                .where(ContentItemAsset.item_id.in_([s.id for s in sources]))
                .order_by(ContentItemAsset.item_id, ContentItemAsset.position)
            )
        ).all()
        for link in rows:
            source_links.setdefault(link.item_id, []).append(link)

    # ── the text ────────────────────────────────────────────────────────────
    chunks: list[str] = []
    for source in sources:
        text = (source.body or "").strip()
        # ⚠️ **The gallery marker for this piece of material, and it is the
        # whole of BLOG-3's first half** (`services/content_sections.py`). It
        # says "the pictures of item N belong here", it is plain text so it
        # survives the final pass in the composer, and the generator is asked to
        # carry it through — which is the only way the mapping outlives the AI
        # draft that replaces this body wholesale.
        #
        # **Article mode only.** In merge mode the target is a tile in the
        # inbox, and a marker there would be machinery on a screen that has no
        # use for it: the merged idea's pictures are simply its own. In
        # newsletter mode there is no gallery to point at (see `CombineIn`), and
        # an unresolvable marker would travel all the way into a mail body.
        marker = (
            content_sections.marker_for(source.id)
            if markers and source_links.get(source.id)
            else None
        )
        if text and marker:
            chunks.append(f"{text}\n{marker}")
        elif text:
            chunks.append(text)
        elif marker:
            # Pictures without a caption still need somewhere to go. Dropping
            # the marker here would silently orphan them, which is the failure
            # this whole feature exists to prevent.
            chunks.append(marker)

    # ── the pictures ────────────────────────────────────────────────────────
    existing = (
        await session.exec(
            select(ContentItemAsset).where(ContentItemAsset.item_id == target.id)
        )
    ).all()
    known = {link.asset_id for link in existing}
    # `max + 1` rather than `len`, because a gap in the positions would
    # otherwise produce a duplicate one — and position 0 is the preview.
    next_position = max((link.position for link in existing), default=-1) + 1

    for source in sources:
        for link in source_links.get(source.id, []):
            # The same photo attached to both duplicates is ONE picture on the
            # result. `uq_content_item_asset` would refuse the second link
            # anyway; catching it here means the answer is a merged item rather
            # than a 500.
            if link.asset_id in known:
                continue
            session.add(
                ContentItemAsset(
                    item_id=target.id,
                    asset_id=link.asset_id,
                    position=next_position,
                )
            )
            known.add(link.asset_id)
            next_position += 1

    for source in sources:
        source.status = "used"
        source.merged_into_item_id = target.id
        source.updated_at = now
        session.add(source)
    return chunks


class IdeasIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_ids: list[int] = Field(min_length=1, max_length=50)


@router.post("/items/{item_id}/ideas", response_model=ItemOut)
async def add_ideas(
    item_id: int,
    body: IdeasIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Pull ideas from the inbox into an article's NOTES (BLOG-STREAMLINE).

    the operator’s scope sync 2026-11-19: open the composer, click the ideas that
    belong (Telegram or the ERP inbox), their text and pictures come in, add
    anecdotes, let it write, change it, let it write again. The ideas land in
    the notes, never in the article text, so "Write" can replace the article
    without touching them. Same fold as the inbox's "pull into an article".
    """
    target = await _load_item(session, item_id, perms)
    _assert_writable(target)
    _assert_still_a_draft(target)
    if target.kind not in ("blog", "newsletter"):
        raise HTTPException(409, "Ideas go into blog articles and newsletters.")
    items = (
        await session.exec(
            select(ContentItem).where(
                ContentItem.id.in_(body.item_ids), tenant_scope(ContentItem, perms)
            )
        )
    ).all()
    by_id = {item.id: item for item in items}
    missing = [i for i in body.item_ids if i not in by_id]
    if missing:
        raise HTTPException(404, f"Not found: {', '.join(str(i) for i in missing)}")
    for item in items:
        _assert_material(item)
        if item.status != "draft":
            raise HTTPException(409, f"Idea {item.id} has already been used or discarded.")
        if item.tenant_id != target.tenant_id:
            raise HTTPException(
                422,
                f"Idea {item.id} belongs to another company than this article, and pictures "
                "cannot move between companies.",
            )
    now = naive_utc_now()
    ordered = sorted(items, key=lambda i: (i.occurred_at, i.id))
    chunks = await _fold_material(
        session, target, ordered, markers=target.kind == "blog", now=now
    )
    notes = (target.notes or "").strip()
    target.notes = COMBINE_SEPARATOR.join(([notes] if notes else []) + chunks)
    target.updated_at = now
    session.add(target)
    return await _fresh(session, target)


@router.post("/items/{item_id}/discard", response_model=ItemOut)
async def discard_material(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Take a piece of material out of the inbox without using it.

    Not a delete, and `models/content.py` carries the measurement: the row keeps
    its `source_key`, which is the only thing standing between this material and
    the next collection run putting it back.

    `merged_into_item_id` is cleared rather than left alone — material that was
    thrown away went nowhere, and a stale pointer would render as a link to an
    article it is not in.
    """
    item = await _load_item(session, item_id, perms)
    _assert_material(item)
    if item.status != "draft":
        raise HTTPException(409, "This material has already left the inbox.")

    item.status = "discarded"
    item.merged_into_item_id = None
    item.updated_at = naive_utc_now()
    session.add(item)
    return await _fresh(session, item)


@router.post("/items/{item_id}/restore", response_model=ItemOut)
async def restore_material(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Put handled material back in the inbox.

    Works for both handled states, and the `used` case is the one worth naming:
    the text is already in an article, so restoring puts a second copy of it in
    front of somebody. That is what undo means here — the alternative, refusing
    to restore anything that was used, makes a mis-click permanent. The screen
    says which of the two it is doing.
    """
    item = await _load_item(session, item_id, perms)
    _assert_material(item)
    if item.status not in INBOX_HANDLED_STATUSES:
        raise HTTPException(409, "This material is already in the inbox.")

    item.status = "draft"
    item.merged_into_item_id = None
    item.updated_at = naive_utc_now()
    session.add(item)
    return await _fresh(session, item)


@router.delete("/items/{item_id}", status_code=204)
async def delete_draft(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Delete a draft. Drafts only — the record of what went out is not editable.

    ⚠️ **The children are deleted explicitly, and that is measured rather than
    defensive:** neither `content_publications_item_id_fkey` nor
    `content_item_assets_item_id_fkey` carries `ON DELETE CASCADE` (checked
    against `pg_constraint` on 2026-08-21). Without this, deleting a draft that
    has planned channels is an IntegrityError, i.e. a 500 on the ordinary path.

    `sa_delete` and not `session.delete()` per row, for the reason spelled out
    at `DELETE /marketing/subscribers/{id}`: the models carry no ORM
    relationship, so the unit of work is free to emit the parent first — and it
    did, there, until a test caught it. A statement executes here and now.

    The assets themselves survive. They are the library; that is the point.

    ⚠️ **Anything the importer can find again is refused, and BLOG-1 had to add
    that the moment it opened `_assert_writable` for material.** A row with a
    `source_key` is one the collection run recognises by
    `(tenant_id, kind, source_key)`; delete it and the next run does not find it
    and creates it again. A delete that quietly undoes itself within the hour is
    worse than no delete — it teaches people the screen is broken. `/discard` is
    the operation that actually holds, because the row (and its key) stays.
    """
    item = await _load_item(session, item_id, perms)
    _assert_writable(item)
    # Since SO-2 Teil C this check lives in `_assert_still_a_draft` — the same
    # rule now guards editing and scheduling too, and one sentence cannot drift
    # from itself the way two can.
    _assert_still_a_draft(item)
    # An interview article carries the recording's public id as `source_key`
    # (the bridge's idempotency), but no importer reads recordings: deleting it
    # stays deleted, and "Create article from interview" makes a fresh one.
    if item.source_key is not None and item.source != "meeting":
        raise HTTPException(
            409,
            "This was collected from the blog inbox, so deleting it here would "
            "only bring it back on the next collection run. Discard it instead "
            "— that keeps it out for good.",
        )

    await session.exec(
        sa_delete(ContentItemAsset).where(ContentItemAsset.item_id == item.id)
    )
    await session.exec(
        sa_delete(ContentPublication).where(ContentPublication.item_id == item.id)
    )
    # INTERVIEW-1: the interview row and its quotes, children first, for the
    # same no-cascade reason as above. The recording is NOT touched — it is a
    # CRM row with its own lifetime; without the article its audio simply
    # falls back to the ordinary retention.
    interview_ids = select(ContentInterview.id).where(ContentInterview.item_id == item.id)
    await session.exec(
        sa_delete(ContentInterviewQuote).where(ContentInterviewQuote.interview_id.in_(interview_ids))
    )
    await session.exec(sa_delete(ContentInterview).where(ContentInterview.item_id == item.id))
    # BLOG-STREAMLINE run-through: the ideas pulled into this article go back
    # to the inbox. Without this they stayed `used`, pointing at a row that no
    # longer exists, and a test article took real material with it. Their
    # pictures were copied, never moved (`_fold_material`), so nothing is lost.
    sources = (
        await session.exec(
            select(ContentItem).where(
                ContentItem.merged_into_item_id == item.id, ContentItem.status == "used"
            )
        )
    ).all()
    now = naive_utc_now()
    for source in sources:
        source.status = "draft"
        source.merged_into_item_id = None
        source.updated_at = now
        session.add(source)
    await session.delete(item)
    await session.commit()
    return None


@router.post("/assets", response_model=AssetOut, status_code=201)
async def upload_asset(
    file: UploadFile = File(...),
    alt_text: Optional[str] = Form(default=None),
    #: BLOG-STREAMLINE: the entry the composer uploads FOR. The picture then
    #: belongs to that entry's company instead of the active one: draft 292's
    #: four pictures sat under tenant A for exactly that reason.
    for_item_id: Optional[int] = Form(default=None),
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Add one picture or video to the library.

    SO-1 left this out on purpose — it turns a reading surface into a writing
    one. the operator reopened it on 2026-08-21 with the reason *"Ohne Bilder sind die
    Funktionen faktisch nicht nutzbar"*, and that is a measured point rather
    than a matter of taste: Instagram REQUIRES a public image URL
    (`models/content.py`), so a draft with no picture is a draft Teil C could
    never publish there.

    **Every check this needs already existed.** `content_assets.store_bytes` is
    the importer's own path: the MIME allow-list including video, the magic-byte
    check (asking the uploader what they uploaded is not a check — SEC-A-10),
    the 15 MB / 60 MB caps, the hash, the perceptual hash, the dimensions and a
    filename that cannot carry a directory. This route adds a lookup and a row.

    ⚠️ **Deduplication here is by BYTES only, deliberately unlike the importer.**
    The importer also merges perceptual twins, because each CDN hands back its
    own re-encode of one photo. Doing that here would mean uploading a picture
    and silently getting a DIFFERENT, older file attached because it looks
    similar — wrong for an action somebody took on purpose. Identical bytes are
    another matter: `uq_content_asset_sha` forbids a second row for them, and
    handing back the existing one is the honest answer.
    """
    if for_item_id is not None:
        # `_load_item` is tenant-scoped: an entry of a company the caller may
        # not hold answers 404 like one that does not exist.
        tenant_id = (await _load_item(session, for_item_id, perms)).tenant_id
    else:
        tenant_id = _resolve_tenant(user, perms)

    data = await file.read()
    # Shrunk first (a camera photo becomes 2048 px), so that the hash below is
    # of what is stored and a second upload of the same photo is found.
    data = content_assets.shrink_image(data, file.content_type or "")
    # The hash BEFORE anything is written, so a file already in the library is
    # never stored to disk twice — the same ordering `_asset_for` uses.
    digest = content_assets.sha256_of(data)
    existing = (
        await session.exec(
            select(ContentAsset).where(
                ContentAsset.tenant_id == tenant_id, ContentAsset.sha256 == digest
            )
        )
    ).first()
    if existing is not None:
        if alt_text and not existing.alt_text:
            existing.alt_text = alt_text
            session.add(existing)
            await session.commit()
            await session.refresh(existing)
        return _asset_out(existing, 0)

    # The file lives and dies with the commit (`content_assets.FileTransaction`):
    # a failed INSERT, e.g. two identical uploads racing past the lookup into
    # `uq_content_asset_sha`, must not leave the loser's file in the artefact
    # tree with no row pointing at it.
    with content_assets.FileTransaction() as files:
        try:
            stored = content_assets.store_bytes(data, file.content_type or "", files=files)
        except content_assets.AssetRejected as exc:
            # 422 with the reason verbatim: "unsupported content type
            # 'application/pdf'" and "image is 22 MB, cap is 15 MB" are both things
            # the person can act on, and neither is a server fault.
            raise HTTPException(422, str(exc))

        asset = ContentAsset(
            tenant_id=tenant_id,
            alt_text=alt_text,
            # `upload` rather than a channel name — the column exists so a later
            # cleanup can tell an imported copy from something added here.
            origin="upload",
            origin_url=None,
            **stored,
        )
        session.add(asset)
        await files.commit(session)
    await session.refresh(asset)
    return _asset_out(asset, 0)


# ══════════════════════════════════════════════════════════════════════════════
# The approved hashtags (SO-2 Teil D)
#
# ⚠️ **Nothing here filters anything.** These routes serve a list the composer
# SHOWS; no write path consults them, and a tag typed by hand that is not in the
# table goes out exactly as typed. That is the operator’s decision and the reason the
# first real post carried `#MapofAfrica` — rewriting somebody's text behind
# their back at the moment they press Save is the worse default. The fix for
# "nobody knew the list" is to show the list.
#
# The measured half beside it is the other request in the same sentence: the
# curated list says what SHOULD be used, the measured one says what HAS been,
# and the difference is itself the information.
# ══════════════════════════════════════════════════════════════════════════════

#: How far back the measured list looks. Deliberately bounded: this runs on
#: every open of the composer, and an unbounded scan over the catalogue would
#: get slower every month for a list nobody reads past the first dozen entries.
TAG_SCAN_ITEMS = 500

#: A hashtag in a body of text. Same expression the bot's cleaner uses, so the
#: two agree on what counts as a tag.
_TAG_RE = re.compile(r"#(\w+)")


class TagOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    tag: str
    group_label: str
    position: int


class UsedTagOut(BaseModel):
    """A tag that has actually appeared in a post, and in how many."""

    model_config = ConfigDict(extra="forbid")

    tag: str
    #: How many ENTRIES carried it, not how many times it occurred. An entry
    #: whose body and whose three publication texts all say `#tenant B` used one
    #: tag once, and counting four would make the busiest tag the one that went
    #: to the most channels.
    count: int
    #: Whether it is on the curated list. The screen separates the two, and
    #: computing it here keeps one definition of "on the list" rather than a
    #: second, case-sensitive one in the browser.
    curated: bool


class TagListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tags: list[TagOut]
    used: list[UsedTagOut]


class TagIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag: str
    group_label: str = ""

    @field_validator("tag")
    @classmethod
    def _a_tag_is_one_word(cls, value: str) -> str:
        """No hash, no spaces, not empty.

        The leading `#` is stripped rather than refused: it is what a person
        types, and answering 422 to the obvious input would be pedantry. Inner
        whitespace IS refused, because "#garden route" is not a hashtag on any
        channel — it posts as `#garden` followed by a stray word.
        """
        cleaned = value.strip().lstrip("#").strip()
        if not cleaned:
            raise ValueError("A tag needs at least one character.")
        if not re.fullmatch(r"\w+", cleaned):
            raise ValueError(
                "A hashtag is one word — letters, digits and underscores. "
                f"'{cleaned}' would not post as one tag."
            )
        if len(cleaned) > TAG_MAX_LENGTH:
            raise ValueError(f"A tag may be at most {TAG_MAX_LENGTH} characters.")
        return cleaned


@router.get("/tags", response_model=TagListOut)
async def list_tags(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The curated tags, plus what the catalogue shows has actually been used.

    ⚠️ **The measured half reads TWO columns, and reading only one would have
    produced an empty list.** `content_publications.text` carries what a channel
    showed — but only for entries the importer read back. For an entry posted
    FROM here, `parse_adapter_result` stores the permalink and leaves `text`
    empty, so the tags of the very post that motivated this feature live in
    `content_items.body` and nowhere else. Both columns, therefore, unioned per
    entry.
    """
    tags = (
        await session.exec(
            select(ContentTag)
            .where(tenant_scope(ContentTag, perms))
            .order_by(
                ContentTag.group_label.asc(),
                ContentTag.position.asc(),
                ContentTag.id.asc(),
            )
        )
    ).all()
    curated_keys = {row.tag_key for row in tags}

    recent = (
        await session.exec(
            select(ContentItem.id, ContentItem.body)
            .where(tenant_scope(ContentItem, perms))
            .order_by(ContentItem.occurred_at.desc(), ContentItem.id.desc())
            .limit(TAG_SCAN_ITEMS)
        )
    ).all()
    per_item: dict[int, set[str]] = {}
    display: dict[str, str] = {}

    def _collect(item_id: int, text: Optional[str]) -> None:
        for raw in _TAG_RE.findall(text or ""):
            key = raw.lower()
            per_item.setdefault(item_id, set()).add(key)
            # The FIRST spelling seen wins, and the scan runs newest first — so
            # a tag whose casing changed shows as it was written most recently
            # rather than as it was written in 2025.
            display.setdefault(key, raw)

    ids = [row[0] for row in recent]
    for item_id, body in recent:
        _collect(item_id, body)
    if ids:
        for item_id, text in (
            await session.exec(
                select(ContentPublication.item_id, ContentPublication.text).where(
                    ContentPublication.item_id.in_(ids)
                )
            )
        ).all():
            _collect(item_id, text)

    counts: dict[str, int] = {}
    for keys in per_item.values():
        for key in keys:
            counts[key] = counts.get(key, 0) + 1

    used = [
        UsedTagOut(tag=display[key], count=count, curated=key in curated_keys)
        for key, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]

    return TagListOut(
        tags=[
            TagOut(
                id=row.id,
                tag=row.tag,
                group_label=row.group_label,
                position=row.position,
            )
            for row in tags
        ],
        used=used,
    )


@router.post("/tags", response_model=TagOut, status_code=201)
async def create_tag(
    body: TagIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Add a tag to the approved list.

    A tag that already exists answers **200-shaped 201 with the existing row**
    rather than 409, and the reason is what the caller wanted: they wanted the
    tag on the list, and it is. A conflict here would make the composer show an
    error for an outcome nobody would call a failure.
    """
    tenant_id = _resolve_tenant(user, perms)
    key = body.tag.lower()

    existing = (
        await session.exec(
            select(ContentTag).where(
                ContentTag.tenant_id == tenant_id, ContentTag.tag_key == key
            )
        )
    ).first()
    if existing is not None:
        return TagOut(
            id=existing.id,
            tag=existing.tag,
            group_label=existing.group_label,
            position=existing.position,
        )

    group = body.group_label.strip()[:50]
    # At the end of its group, so an addition does not reshuffle what is there.
    last = (
        await session.exec(
            select(func.max(ContentTag.position)).where(
                ContentTag.tenant_id == tenant_id, ContentTag.group_label == group
            )
        )
    ).one()
    row = ContentTag(
        tenant_id=tenant_id,
        tag=body.tag,
        tag_key=key,
        group_label=group,
        position=(last or 0) + 1 if last is not None else 0,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return TagOut(
        id=row.id, tag=row.tag, group_label=row.group_label, position=row.position
    )


@router.delete("/tags/{tag_id}", status_code=204)
async def delete_tag(
    tag_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Take a tag off the approved list.

    ⚠️ It changes nothing about posts that already used it — the tag lives in
    their text, and the measured half of `GET /tags` will keep showing it. That
    is correct: this list is a recommendation, and removing a recommendation
    does not un-say what was said.
    """
    row = (
        await session.exec(
            select(ContentTag).where(
                ContentTag.id == tag_id, tenant_scope(ContentTag, perms)
            )
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Not found")
    await session.delete(row)
    await session.commit()


# ══════════════════════════════════════════════════════════════════════════════
# The voice specification and the article drafts (BLOG-2)
#
# The specification is append-only: every save is a new version and the current
# one is the highest. `models/content.py` says why that is cheaper than a
# mutable row plus a history table, not more expensive.
#
# ⚠️ **There is no default voice text anywhere in this codebase.** A company
# without a row cannot draft and is told so in a sentence. The alternative — a
# constant to fall back on — would rebuild the second copy that BLOG-2 exists to
# remove, and it would be the copy nobody edits because nothing looks broken.
# ══════════════════════════════════════════════════════════════════════════════


class VoiceSpecVersionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    version: int
    note: str
    created_at: datetime
    created_by_user_id: Optional[int]


class VoiceSpecOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: NULL when this company has never had one. Distinct from an empty string,
    #: which cannot occur — a save of blank text is refused.
    body: Optional[str]
    version: Optional[int]
    note: str = ""
    created_at: Optional[datetime] = None
    #: Newest first, the current one included. The list is what makes a version
    #: number mean something to a reader.
    history: list[VoiceSpecVersionOut] = []
    #: INTERVIEW-1: which publication this voice is for.
    target: str = "blog"


class VoiceSpecIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=VOICE_SPEC_MAX_LENGTH)
    note: str = Field(default="", max_length=200)


class SuggestIn(BaseModel):
    """BLOG-STREAMLINE. `write` drafts from the notes (or, without notes, from
    the text as before); `rewrite` revises the current text with the notes."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["write", "rewrite"] = "write"


class SuggestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Which language the text was written in ('en' or 'de'), i.e. which tab
    #: of the composer it belongs into.
    language: str = "en"
    model: str
    text: str
    #: Style anchors that did not fit the budget. Named, never silently absent.
    dropped_anchors: list[str] = []
    #: How many published articles were offered as style anchors. Zero is a
    #: legitimate state for a company with an empty catalogue, and it changes
    #: what the result is worth — so it is reported rather than left to be
    #: guessed from the quality of the prose.
    style_anchors_used: int = 0
    #: WHERE those anchors came from, in words (BLOG-3 Durchspielrunde). The
    #: composer prints it, because the knowledge mount falling away is a silent
    #: failure otherwise: the draft still appears, it just sounds like nobody in
    #: particular. Same reasoning as the counts above — a fact that changes what
    #: the result is worth is reported rather than left to be guessed from the
    #: prose.
    style_corpus: str = ""
    #: Gallery markers the material carried and the draft came back without
    #: (BLOG-3). The rule asking for them is a request and not a control
    #: (`ai-routing.md` §4b), so the composer has to be able to say "these
    #: pictures would end up nowhere" BEFORE somebody presses "Use this one".
    missing_galleries: list[int] = []


async def _current_voice_spec(
    session: AsyncSession, tenant_id: int, target: str = "blog"
) -> Optional[ContentVoiceSpec]:
    """The highest version for this company and target, or None.

    ⚠️ `target` defaults to `blog` so every caller from before INTERVIEW-1 reads
    exactly the row it read then; the magazine's voice is only ever asked for
    by name.
    """
    return (
        await session.exec(
            select(ContentVoiceSpec)
            .where(ContentVoiceSpec.tenant_id == tenant_id, ContentVoiceSpec.target == target)
            .order_by(ContentVoiceSpec.version.desc())
            .limit(1)
        )
    ).first()


VOICE_TARGET_QUERY = Query(default="blog", pattern="^(blog|magazine)$")


@router.get("/voice-spec", response_model=VoiceSpecOut)
async def get_voice_spec(
    target: str = VOICE_TARGET_QUERY,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """The company's voice specification, current version plus its history."""
    if target not in VOICE_TARGETS:
        raise HTTPException(422, f"Unknown target: {target}")
    tenant_id = _resolve_tenant(user, perms)
    rows = (
        await session.exec(
            select(ContentVoiceSpec)
            .where(ContentVoiceSpec.tenant_id == tenant_id, ContentVoiceSpec.target == target)
            .order_by(ContentVoiceSpec.version.desc())
        )
    ).all()
    if not rows:
        # An empty specification is a state, not an error: tenant A has never
        # had one and should not (`models/content.py`). The magazine's first
        # voice is a proposal in `docs/voice-magazine-proposal.md`, pasted by a
        # person: a starting text in the code would be one installation's
        # voice shipped to every installation (NI-1).
        return VoiceSpecOut(body=None, version=None, history=[], target=target)
    current = rows[0]
    return VoiceSpecOut(
        target=target,
        body=current.body,
        version=current.version,
        note=current.note,
        created_at=current.created_at,
        history=[
            VoiceSpecVersionOut(
                id=row.id,
                version=row.version,
                note=row.note,
                created_at=row.created_at,
                created_by_user_id=row.created_by_user_id,
            )
            for row in rows
        ],
    )


@router.put("/voice-spec", response_model=VoiceSpecOut)
async def save_voice_spec(
    body: VoiceSpecIn,
    target: str = VOICE_TARGET_QUERY,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Append a new version. Nothing is ever overwritten.

    ⚠️ **A save identical to the current version writes nothing** and returns
    what is already there. Without that, opening the editor and pressing Save
    manufactures a version, and a history in which most entries are identical
    is a history nobody reads — which costs exactly the thing versioning was
    bought for.

    Restoring an old version is not a special path: the client puts that text
    back and it becomes the newest version. History stays append-only, so the
    text that was live last Tuesday is still findable after the restore.
    """
    if target not in VOICE_TARGETS:
        raise HTTPException(422, f"Unknown target: {target}")
    tenant_id = _resolve_tenant(user, perms)
    text = body.body.strip()
    if not text:
        raise HTTPException(422, "A voice specification cannot be empty.")

    current = await _current_voice_spec(session, tenant_id, target)
    if current is not None and current.body.strip() == text:
        return await get_voice_spec(target=target, session=session, user=user, perms=perms)

    row = ContentVoiceSpec(
        tenant_id=tenant_id,
        target=target,
        version=(current.version + 1) if current is not None else 1,
        body=text,
        note=body.note.strip()[:200],
        created_by_user_id=user.id,
        created_at=naive_utc_now(),
    )
    session.add(row)
    await session.commit()
    return await get_voice_spec(target=target, session=session, user=user, perms=perms)


async def _style_anchors(
    session: AsyncSession, tenant_id: int
) -> tuple[list[content_ai.StyleAnchor], str]:
    """How this company sounds, and an honest label for where that came from.

    ⚠️ **The knowledge mount FIRST, the catalogue only as a fallback** — the
    reversal of BLOG-2, and it came from the operator reading the first real article:
    *"ich habe nicht das Gefühl, dass mein Schreibstil verwendet wurde."*
    `services/content_style_corpus.py` carries the three measurements that
    settled it; the short version is that this function used to anchor on
    exactly the eight articles the bot never reaches, flattened to a single line
    each, one of them written by the bot itself.

    **The fallback is reported, not silent.** An empty mount is a real state —
    it is dev's normal state — and the label travels to the composer so
    "the corpus is gone" cannot look like "it worked". That is the Session 15-B
    lesson applied to a read instead of a timer.

    **Longest first is the bot's rule** (`_blog_collect_style_refs` sorts by file
    size) and it is kept rather than re-decided: a substantial post carries more
    evidence of a voice than a two-paragraph note, and the number this corpus was
    calibrated against is six of them.

    ⚠️ **There is deliberately NO "exclude the entry being drafted" clause, and
    the first version of this function had one.** It looked obviously right —
    showing the model the very text it is meant to rewrite invites it to hand
    the original back — and a mutation probe proved it could never fire: a
    drafting target must be `status='draft'` (`_assert_still_a_draft`) and an
    anchor must be `status='published'`, so the two sets are disjoint by
    construction. The clause was unreachable, untestable, and its docstring
    claimed a protection that the code did not provide.

    A guard nothing can reach is the same object as a column nothing reads
    (SO-2 Teil D declined one of those): it looks trustworthy precisely because
    nobody checks it. If `_assert_still_a_draft` is ever loosened, the exclusion
    has to come back **with a test**, not on the strength of this paragraph.
    """
    catalogue_tenant = await content_import.resolve_tenant_id(session)
    corpus = content_style_corpus.read(
        tenant_is_the_catalogue=(
            catalogue_tenant is not None and tenant_id == catalogue_tenant
        ),
        site_path=await instance_values.get(
            session, instance_values.CONTENT_STYLE_SITE_PATH
        ),
    )
    if corpus.from_files:
        return corpus.anchors, corpus.source

    rows = (
        await session.exec(
            select(ContentItem)
            .where(
                ContentItem.tenant_id == tenant_id,
                ContentItem.kind == "blog",
                ContentItem.status == "published",
                func.length(ContentItem.body) > 0,
            )
            .order_by(func.length(ContentItem.body).desc(), ContentItem.id.desc())
            .limit(content_ai.STYLE_ANCHOR_LIMIT)
        )
    ).all()
    anchors = [
        content_ai.StyleAnchor(
            title=row.title or f"Article {row.id}",
            text=row.body,
        )
        for row in rows
    ]
    return anchors, (
        f"{len(anchors)} published from the catalogue" if anchors else "nothing available"
    )


@router.post("/items/{item_id}/suggest", response_model=SuggestOut)
async def suggest_article(
    item_id: int,
    body: Optional[SuggestIn] = None,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """One draft from this entry's own text and pictures.

    ⚠️ **One, not three** (the operator, Durchspielrunde 2026-08-28). The first cut
    offered three angles; on production that worked and cost 11 US cents a
    press, and his answer after using it was that the shape was wrong — he does
    the final pass himself, so a second and third opinion buy nothing and are
    paid for every time.

    ⚠️ **Nothing is written.** The draft is handed back and the composer puts it
    into the text field only when somebody presses for it. A route that
    overwrote `body` with a generated draft would destroy the material it was
    generated FROM, and that material is the part nobody can recreate — the
    `/idea` folder holds a 37-character caption, the anecdotes exist only here.

    **Blog and newsletter entries**, and the two refusals it produces are
    different things. Material (`kind='idea'`) is refused because an idea is not
    an article yet: the way forward is "pull it into an article" from the inbox,
    which is one click and produces exactly the draft this route wants. A social
    round is refused because 280 characters do not need a ghostwriter and the
    voice specification is written for long form.

    ⚠️ **The genre comes from the ITEM, never from the request** (BLOG-4).
    `content_ai.FORMS[item.kind]` decides the shape, the length ceiling and
    whether a closing line is appended, so the newsletter path cannot be reached
    by asking for it — only by having material that was pulled in as a
    newsletter. A `form` parameter in the body would have let a caller draft an
    article-shaped text onto an entry that then leaves through the campaign
    route, which is the one mismatch nothing downstream would notice.
    """
    item = await _load_item(session, item_id, perms)
    if item.kind == "interview":
        # Written from the transcript, never from `body` — which IS the article.
        raise HTTPException(
            409,
            "An interview article is written from its transcript: use “Write the article” "
            "in the interview panel.",
        )
    form = content_ai.FORMS.get(item.kind)
    if form is None:
        raise HTTPException(
            409,
            "Drafting works on blog articles and newsletters. Pull material "
            "into one from the Inbox first, and draft from that.",
        )
    _assert_still_a_draft(item)

    # BLOG-STREAMLINE: the notes are the material when there are any; the
    # article text of the ORIGINAL language is what a rewrite revises. An
    # entry without notes drafts from its text, exactly as before.
    mode = body.mode if body is not None else "write"
    language = item.source_lang if item.kind == "blog" else "en"
    text = (item.body_de if language == "de" else item.body) or ""
    notes = (item.notes or "").strip()
    material = notes or text
    current: Optional[str] = None
    if mode == "rewrite":
        if not text.strip():
            raise HTTPException(409, "There is no article text to rewrite yet. Use Write first.")
        current = text
        material = notes

    config = await ai_provider.resolve(session, ai_provider.TASK_CONTENT_DRAFT)
    spec = await _current_voice_spec(session, item.tenant_id)
    anchors, corpus_source = await _style_anchors(session, item.tenant_id)

    # The pictures in the order they will appear, described. Only assets that
    # HAVE a description: an entry of "picture 3." tells the model nothing and
    # costs a line of prompt, and worse, it invites the model to invent what
    # picture 3 shows.
    links = (
        await session.exec(
            select(ContentItemAsset, ContentAsset)
            .join(ContentAsset, ContentAsset.id == ContentItemAsset.asset_id)
            .where(ContentItemAsset.item_id == item.id)
            .order_by(ContentItemAsset.position)
        )
    ).all()
    descriptions = [
        asset.alt_text.strip()
        for _link, asset in links
        if asset.alt_text and asset.alt_text.strip()
    ]

    try:
        draft = await content_ai.generate_draft(
            voice_spec=spec.body if spec is not None else None,
            title=item.title,
            material=material,
            picture_descriptions=descriptions,
            anchors=anchors,
            config=config,
            form=form,
            user_id=user.id,
            place=await instance_values.get(session, instance_values.PLACE_NAME),
            current=current,
            language=language,
        )
    except content_ai.VoiceSpecMissing as exc:
        raise HTTPException(409, str(exc))
    except content_ai.ContentAiNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except content_ai.ContentAiProviderError as exc:
        logger.warning("%s drafting failed for item %s: %s", form.noun, item.id, exc)
        raise HTTPException(502, str(exc))

    return SuggestOut(
        language=language,
        model=config.model,
        text=draft.text,
        dropped_anchors=list(draft.dropped_anchors),
        style_anchors_used=len(anchors),
        style_corpus=corpus_source,
        missing_galleries=list(draft.missing_galleries),
    )


# ══════════════════════════════════════════════════════════════════════════════
# Galleries and the WordPress push (BLOG-3)
#
# The split between these two routes is the design, so it is worth one
# paragraph. `GET /galleries` hands over the MAPPING — which pictures belong to
# which piece of material — and that mapping is stable: it changes only when
# somebody edits the article's picture list. The PLACEMENT changes on every
# keystroke, because it is wherever the markers currently sit in the text. So
# the client resolves placement against the body it already holds, and no round
# trip happens while typing.
#
# ⚠️ **The push resolves both again, server-side.** Not out of distrust of the
# composer but because the client's view can be stale by a save, and the failure
# mode of a stale gallery is a public article with the wrong pictures under the
# wrong paragraph — the exact thing this feature exists to prevent.
# ══════════════════════════════════════════════════════════════════════════════


#: How much of the article becomes the WordPress excerpt.
EXCERPT_CHARS = 200


def _excerpt_from(body: str) -> str:
    """A readable summary line for the WordPress post list and for search.

    ⚠️ **Markers out first.** They are machinery, and an excerpt reading
    "... a great time with friends [gallery:101]" would be visible in search
    results and in the site's own post list.

    Left empty when there is no prose. WordPress generates its own excerpt from
    the content in that case — which for a Divi post is shortcode soup, but an
    invented sentence would be worse than an ugly one.
    """
    prose = content_sections.strip_markers(body)
    # Headings are titles for the parts, not a summary of them, so the excerpt
    # starts at the first real paragraph.
    for block in prose.split("\n\n"):
        line = block.strip()
        if not line or line.startswith("#"):
            continue
        flat = " ".join(line.split())
        if len(flat) <= EXCERPT_CHARS:
            return flat
        # Cut at a word boundary — a summary that ends mid-word reads as a bug
        # on a public page.
        return flat[:EXCERPT_CHARS].rsplit(" ", 1)[0] + "…"
    return ""


class GalleryOut(BaseModel):
    """One piece of material that went into this article, and its pictures."""

    model_config = ConfigDict(extra="forbid")

    #: The source item's id. This is what the marker in the text names, and it
    #: is the id rather than the date because two pieces of material can share a
    #: date — measured: items 93 and 94 on production both carry 2026-07-09.
    item_id: int
    marker: str
    #: The source's own first line, so the composer can label the gallery with
    #: something a person recognises instead of a number.
    label: str
    occurred_at: datetime
    assets: list[AssetOut] = []


class GalleryListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    galleries: list[GalleryOut] = []


async def _galleries_for(
    session: AsyncSession, item: ContentItem
) -> list[GalleryOut]:
    """The material this article was folded out of, with its pictures.

    ⚠️ **A gallery is the source's pictures INTERSECTED with the article's**,
    ordered the way the article orders them. That intersection is what keeps the
    screen honest in both directions: a picture the operator removes from the article
    in the composer disappears from its gallery too, and a picture that is on
    the article but on no source stays where it is — in the flat list, and out
    of every gallery.

    Without the intersection the composer would promise a gallery of nine and
    the push would send nine, including the one that was deliberately taken out.
    """
    sources = (
        await session.exec(
            select(ContentItem)
            .where(ContentItem.merged_into_item_id == item.id)
            .order_by(ContentItem.occurred_at, ContentItem.id)
        )
    ).all()
    if not sources:
        return []

    # What the ARTICLE currently holds, in its order. `position` is the order,
    # and position 0 is the cover.
    article_links = (
        await session.exec(
            select(ContentItemAsset, ContentAsset)
            .where(ContentItemAsset.item_id == item.id)
            .where(ContentAsset.id == ContentItemAsset.asset_id)
            .order_by(ContentItemAsset.position)
        )
    ).all()
    article_assets = [asset for _link, asset in article_links]
    article_rank = {asset.id: index for index, asset in enumerate(article_assets)}

    source_links = (
        await session.exec(
            select(ContentItemAsset).where(
                ContentItemAsset.item_id.in_([s.id for s in sources])
            )
        )
    ).all()
    by_source: dict[int, set[int]] = {}
    for link in source_links:
        by_source.setdefault(link.item_id, set()).add(link.asset_id)

    galleries: list[GalleryOut] = []
    for source in sources:
        owned = by_source.get(source.id, set())
        kept = sorted(
            (a for a in article_assets if a.id in owned),
            key=lambda a: article_rank[a.id],
        )
        if not kept:
            # A source that contributed no pictures gets no gallery and no
            # marker — `combine` never wrote one for it either. Reporting an
            # empty gallery would put an entry on the screen whose only possible
            # action is to be ignored.
            continue
        first_line = (source.body or "").strip().splitlines()
        galleries.append(
            GalleryOut(
                item_id=source.id,
                marker=content_sections.marker_for(source.id),
                label=(first_line[0][:80] if first_line else f"Material #{source.id}"),
                occurred_at=source.occurred_at,
                assets=[_asset_out(a) for a in kept],
            )
        )
    return galleries


@router.get("/items/{item_id}/galleries", response_model=GalleryListOut)
async def list_galleries(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Which pictures belong to which piece of material this article came from.

    The composer fetches this once when it opens a blog draft and resolves the
    markers in the text field against it as they are typed. Nothing here depends
    on the body, on purpose — that is what makes the live resolution possible
    without a request per keystroke.
    """
    item = await _load_item(session, item_id, perms)
    return GalleryListOut(galleries=await _galleries_for(session, item))


class CampaignFromItemOut(BaseModel):
    """What was created, named well enough to link to it and to trust it."""

    model_config = ConfigDict(extra="forbid")

    campaign_id: int
    #: The company the CAMPAIGN belongs to, which is the material's company and
    #: not the active one. Reported because the two can differ, and the
    #: difference decides who gets written to.
    tenant_id: int
    channel_id: int
    channel_name: str
    subject: str


@router.post(
    "/items/{item_id}/campaign",
    response_model=CampaignFromItemOut,
    status_code=201,
)
async def create_campaign_from_item(
    item_id: int,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Copy this newsletter draft into `newsletter_campaigns` as a draft campaign.

    **A draft, never a send.** The parallel to the WordPress push is exact and
    deliberate: that one creates a WordPress draft and leaves the publishing to
    a human in the WordPress backend, and this one creates a campaign draft and
    leaves the sending to a human in the marketing composer. Nothing here
    reaches a recipient.

    ⚠️ **The company comes from the MATERIAL, not from the switcher**, the same
    rule `combine` records with its measured occasion: `create_campaign` in the
    marketing module takes `user.default_tenant_id`, and on 2026-08-23 that put
    both hand-written entries on production under tenant A while the whole
    catalogue sits under tenant B. For a campaign the stakes are higher than a
    misfiled row — the company decides which list is written to, and consent
    given to tenant B is not consent given to tenant A.

    ⚠️ **The two guards are the marketing module's own, called rather than
    copied.** `_validate_placeholders` and `_assert_company_can_campaign` are
    private to `marketing_campaigns` by name, and reaching across for them is
    still the right call: a second implementation of "which company may have a
    campaign" is a second answer, and the day they differ this route creates
    campaigns the marketing module itself would have refused. The order is
    theirs too — placeholders first, so a typo is reported as a typo rather than
    hidden behind a company complaint.

    ⚠️ **`body_de` is deliberately empty** (the operator, Scope-Sync 2026-08-29: *"Nur
    EN generieren, DE schreibst du"*). That is a real gap, left open on purpose
    rather than filled by a second paid call — but until BLOG-4 it was a gap
    that could reach a reader: nothing in `POST /send` refused a campaign whose
    German body was empty, so a German subscriber would have received the shell,
    the heading and no text. `marketing_campaigns` now refuses that at the send,
    which is what makes this decision safe rather than a trap.
    """
    item = await _load_item(session, item_id, perms)
    if item.kind != "newsletter":
        raise HTTPException(
            409,
            "Only newsletter entries become campaigns. Pull material into a "
            "newsletter from the Inbox first.",
        )
    _assert_writable(item)
    _assert_still_a_draft(item)

    subject = (item.title or "").strip()
    if not subject:
        # The subject is the one line the recipients see before they decide
        # whether to open it, and `NEWSLETTER_SHAPE` explicitly tells the model
        # not to write one. So it is the operator’s field, and an empty one is a
        # refusal rather than a campaign called "(no subject)".
        raise HTTPException(
            422,
            "Give the newsletter a title before creating the campaign — it "
            "becomes the subject line.",
        )

    # ⚠️ Markers out before conversion. `combine` writes none in newsletter
    # mode, so this is insurance rather than a step — but text gets pasted
    # between entries, and a stray `[gallery:93]` in a mail body is machinery
    # arriving at a reader. `_excerpt_from` strips for the same reason one
    # screen over.
    prose = content_sections.strip_markers(item.body)
    if not prose:
        raise HTTPException(
            422,
            "There is no text to send. Draft the newsletter first, then create "
            "the campaign.",
        )
    body_en = markdown_html.markdown_to_html(
        prose, heading_base=markdown_html.HEADING_BASE_NEWSLETTER
    )

    existing = (
        await session.exec(
            select(NewsletterCampaign).where(
                NewsletterCampaign.content_item_id == item.id
            )
        )
    ).first()
    if existing is not None:
        # Named rather than silently creating a second one. Two identical drafts
        # in the campaign list, with nothing to say which is the meant one, is
        # the failure this check exists for — and unlike the WordPress push
        # there is no "update the same draft" option, because editing a campaign
        # body is exactly what the marketing composer is for.
        raise HTTPException(
            409,
            f"This newsletter is already campaign #{existing.id} "
            f"({existing.subject_en}). Edit it in Marketing, or delete it there "
            "before creating another.",
        )

    marketing_campaigns._validate_placeholders(subject, "", body_en, "")
    await marketing_campaigns._assert_company_can_campaign(
        item.tenant_id, user, perms, session
    )

    channel = await ensure_default_channel(session, item.tenant_id)
    campaign = NewsletterCampaign(
        tenant_id=item.tenant_id,
        channel_id=channel.id,
        subject_en=subject,
        # Empty for the same reason `body_de` is, one line down: BLOG-4 generates
        # English only. MK-5 gave the German subject its own field, which does
        # not change WHO writes it — the operator does, in the composer.
        subject_de="",
        body_en=body_en,
        body_de="",
        status="draft",
        created_by_user_id=user.id,
        content_item_id=item.id,
    )
    session.add(campaign)
    await session.commit()
    await session.refresh(campaign)

    logger.info(
        "newsletter campaign %s created from content item %s (%s chars)",
        campaign.id, item.id, len(body_en),
    )
    return CampaignFromItemOut(
        campaign_id=campaign.id,
        tenant_id=campaign.tenant_id,
        channel_id=channel.id,
        channel_name=channel.name,
        subject=campaign.subject_en,
    )


# ══════════════════════════════════════════════════════════════════════════════
# The bridge half — the bot fetches, posts, and reports back (SO-2 Teil C)
#
# TWO routes and no more. Everything about them is narrow on purpose, because
# this is the half a credential outside a browser can reach.
#
#   * **The ERP never calls the bot.** The bot pulls. That keeps the direction
#     `bf2_bridge.py` already has, opens no inbound port on the bot, and means a
#     bot that is down costs a late post rather than a failed request.
#   * **The ERP holds no channel token and reaches no channel.** It hands out
#     text, channels and picture URLs; what happens next it learns by being told.
#   * **`published` is terminal.** A second report for a channel that already
#     went out changes nothing and answers 200 — that, and not a retry counter,
#     is what stops one post going out twice.
# ══════════════════════════════════════════════════════════════════════════════


class DueAssetOut(BaseModel):
    """One picture or video, as the bot needs it rather than as the screen does.

    ⚠️ **`url` is the same relative path `AssetOut` carries, and that is
    deliberate.** The ERP does not know which of its addresses the caller can
    reach: the bot talks to `BF2_API_URL` (the LAN address) while Instagram has
    to fetch the file from the public tunnel, and only the bot knows both. It
    builds the absolute URL and refuses to hand Instagram a LAN address — the
    same rule `_link_lines` already follows for the review link.
    """

    model_config = ConfigDict(extra="forbid")

    id: int
    kind: str
    url: str
    mime: str
    alt_text: Optional[str]


class DueItemOut(BaseModel):
    """One draft whose time has come.

    Deliberately NOT `ItemOut`. That shape carries publications, use counts and
    provenance, none of which the bot has any business acting on; a narrow body
    is what keeps a caller that cannot be audited from reaching past the shape
    (the `SuggestionCreate` reasoning, one file over).
    """

    model_config = ConfigDict(extra="forbid")

    id: int
    kind: str
    title: Optional[str]
    body: str
    #: Naive UTC, like everything else on this API.
    scheduled_at: datetime
    #: ⚠️ **Only the channels still WAITING**, never the ones already reached.
    #: This is the idempotency that matters: the moment Facebook is recorded as
    #: published its row stops being `planned`, so the next fetch cannot offer
    #: it again. A failed channel is likewise gone from here — it needs a human,
    #: not a loop (scope sync: "kein Retry, der einen Kanal doppelt postet").
    channels: list[str]
    assets: list[DueAssetOut]


class DueListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[DueItemOut]
    #: Drafts past `OVERDUE_GRACE`: counted, never handed out. The bot logs the
    #: number so "nothing is going out" and "something is stuck" stay different
    #: sentences in the log.
    too_old: int


@bridge_router.get("/due", response_model=DueListOut)
async def list_due_drafts(
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """What should go out now, with everything needed to post it.

    THE CRITERION, and every clause of it was bought:

      * `source='manual' AND status='draft'` — the pair, never either half.
        `status='draft'` alone is the column DEFAULT and sweeps up imported
        rows; `source='manual'` alone would keep offering an item that already
        went out. The pair is exactly the "written here, not yet dispatched"
        set, and it is the same expression the drafts view uses.
      * `scheduled_at IS NOT NULL AND scheduled_at <= now` — a draft with no
        plan time is not due, it is merely unfinished. Most drafts are that.
      * `scheduled_at >= now - OVERDUE_GRACE` — see that constant.
      * **at least one `planned` publication row.** A plan time with no channel
        is a note to self. It is also what makes this idempotent: recording a
        channel takes its row out of `planned`, and an item whose last channel
        has been recorded stops matching here.

    ⚠️ **All of it in naive UTC.** `naive_utc_now()` against a column written by
    `to_naive_utc`. A draft planned for 09:00 South African time is stored as
    07:00 and becomes due at 07:00 UTC. Comparing against local time here would
    hold every post back by two hours and look completely correct doing it.

    A GET, so it needs no entry in `TOKEN_WRITE_PATHS` — safe methods are the
    read half of every scope. What it does need is `marketing`, which a
    view-capped credential can hold.
    """
    now = naive_utc_now()
    written_here = (ContentItem.source == "manual") & (ContentItem.status == "draft")
    planned_here = ContentItem.id.in_(
        select(ContentPublication.item_id).where(
            ContentPublication.status == "planned"
        )
    )
    base = [
        tenant_scope(ContentItem, perms),
        written_here,
        ContentItem.scheduled_at.isnot(None),
        ContentItem.scheduled_at <= now,
        planned_here,
    ]

    items = (
        await session.exec(
            select(ContentItem)
            .where(*base, ContentItem.scheduled_at >= now - OVERDUE_GRACE)
            .order_by(ContentItem.scheduled_at.asc(), ContentItem.id.asc())
        )
    ).all()
    too_old = (
        await session.exec(
            select(func.count())
            .select_from(ContentItem)
            .where(*base, ContentItem.scheduled_at < now - OVERDUE_GRACE)
        )
    ).one()

    pubs, assets = await _load_children(session, list(items))
    return DueListOut(
        too_old=too_old,
        items=[
            DueItemOut(
                id=item.id,
                kind=item.kind,
                title=item.title,
                body=item.body,
                scheduled_at=item.scheduled_at,
                channels=sorted(
                    p.channel for p in pubs.get(item.id, []) if p.status == "planned"
                ),
                assets=[
                    DueAssetOut(
                        id=a.id,
                        kind=a.kind,
                        url=f"{MEDIA_PREFIX}/{a.ref}",
                        mime=a.mime,
                        alt_text=a.alt_text,
                    )
                    for a in assets.get(item.id, [])
                ],
            )
            for item in items
        ],
    )


#: What the bot may say happened. Two values, and the three it may NOT say are
#: the point: `planned` is the ERP's own word for "not yet", while `draft` and
#: `deleted` belong to the importer reading a channel back. A caller that could
#: write those could make a post that went out look like one that never did.
REPORTABLE_STATUSES: tuple[str, ...] = ("published", "failed")


class PublicationResultIn(BaseModel):
    """What one channel did."""

    model_config = ConfigDict(extra="forbid")

    channel: str
    status: str
    #: The channel's own id for the post. REQUIRED for `published`, because a
    #: publication the catalogue cannot look up again is the exact gap SO-0
    #: measured: eight posts vanished and nothing noticed, and `checked_at`
    #: plus `(channel, external_id)` is the whole machinery that would notice.
    external_id: Optional[str] = None
    permalink: Optional[str] = None
    #: What this channel actually showed. X composes its own 280-character
    #: wording, so the per-channel text is not a copy of the item body.
    text: str = ""
    #: Verbatim, for `failed`. Required, and that is the difference between a
    #: failure and a silence — the state this session exists to end.
    error: Optional[str] = None

    @field_validator("channel")
    @classmethod
    def _known_channel(cls, value: str) -> str:
        return _check_channels([value])[0]

    @field_validator("status")
    @classmethod
    def _reportable(cls, value: str) -> str:
        if value not in REPORTABLE_STATUSES:
            raise ValueError(
                f"A caller may report {list(REPORTABLE_STATUSES)}, not {value!r}."
            )
        return value


class PublicationReportIn(BaseModel):
    """One item, and what each of its channels did.

    ⚠️ **`item_id` lives in the BODY and not in the path**, and that is not a
    taste. `TOKEN_WRITE_PATHS` matches `request.url.path` as an exact string, so
    a route with a path parameter can never be listed there — the request would
    arrive as `/api/v1/content/items/42/published` and match nothing. The full
    reasoning sits next to the entry in `deps.py`.
    """

    model_config = ConfigDict(extra="forbid")

    item_id: int
    results: list[PublicationResultIn]

    @field_validator("results")
    @classmethod
    def _one_result_per_channel(
        cls, value: list[PublicationResultIn]
    ) -> list[PublicationResultIn]:
        if not value:
            raise ValueError("Report at least one channel.")
        channels = [r.channel for r in value]
        if len(set(channels)) != len(channels):
            # Two verdicts for one channel in one body: whichever is applied
            # last would win silently, and the loser is exactly the information
            # somebody wanted.
            raise ValueError("Each channel may appear only once per report.")
        return value


def _validate_result(result: PublicationResultIn) -> None:
    """The two fields a report must carry, per status."""
    if result.status == "published" and not (result.external_id or "").strip():
        raise HTTPException(
            422,
            f"{result.channel}: a published post needs the channel's external_id — "
            "without it the catalogue can never check whether it is still there.",
        )
    if result.status == "failed" and not (result.error or "").strip():
        raise HTTPException(
            422,
            f"{result.channel}: a failed publication needs a reason. A failure "
            "nobody can read is the silence this route exists to end.",
        )


def _item_status_from(rows: list[ContentPublication]) -> str:
    """What the ITEM is, given what its channels are. The ERP decides this.

    Not the caller, and the difference is real: the bot reports one channel at a
    time and simply does not know whether the others are through.

      * anything still `planned` or `draft` -> `draft`. The round is not
        finished; it stays in the drafts view and out of the published timeline.
      * every realized row `published` -> `published`.
      * none of them `published`       -> `failed`.
      * otherwise                      -> `partial`.

    ⚠️ `partial` is not a nicety. SO-0 measured a round on 2026-06-23 where
    Facebook timed out while Instagram and X went through, and calling that
    either "published" or "failed" is a lie in one direction or the other
    (`models/content.py`).

    ⚠️ **`draft` joins `planned` here, and without it BLOG-3 would have locked
    the operator out of his own article.** A WordPress push writes a publication row
    with `status='draft'` — the article exists on the site, unpublished. That
    status IS in `PUBLICATION_REALIZED_STATUSES` (correctly: the channel filter
    has to find it), so the old reading counted it as realized-but-not-published
    and answered `failed`. `_assert_still_a_draft` refuses `failed`, so the
    first push would have made the entry uneditable and unpushable, with a
    status saying something broke when nothing had.

    **The constant is deliberately not narrowed to fix this** — its docstring
    says why, and it is right: `deleted` and `failed` are load-bearing history
    for the channel filter. The verdict is a different question from "was this
    channel reached", and only the verdict changes here.
    """
    if any(row.status in ("planned", "draft") for row in rows):
        return "draft"
    realized = [row for row in rows if row.status in PUBLICATION_REALIZED_STATUSES]
    if not realized:
        # No channel at all: nothing was ever planned for this item. Leaving it
        # a draft is the only honest answer.
        return "draft"
    published = [row for row in realized if row.status == "published"]
    if len(published) == len(realized):
        return "published"
    if not published:
        return "failed"
    return "partial"


@bridge_router.post("/publications", response_model=ItemOut)
async def report_publications(
    body: PublicationReportIn,
    session: AsyncSession = Depends(get_session),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
):
    """Record what happened on each channel. The one write a bot token may make.

    ⚠️ **This turns a `planned` row into a `published` or `failed` one IN
    PLACE** — the same row, never a second insert. Two consequences, both of
    them intended:

      * The row falls out of `uq_content_publication_planned`, whose WHERE
        clause is `status = 'planned'`. That is precisely why the index is
        partial: an unconditional `(item_id, channel)` would forbid a planned
        row and a later published row on the same channel, which is the
        transition the whole model is built for. **The same channel can be
        planned again afterwards** — a new draft, or this one re-scheduled,
        gets a fresh planned row, and the index only ever counts that one.
      * `uq_content_publication_external` — `(channel, external_id)` — starts
        applying the moment an id is written. A second, DIFFERENT id for a
        channel that already went out would collide there, which is the
        database saying what this route says one line earlier.

    **`published` is terminal.** A repeat report for a channel already recorded
    as published changes nothing and answers 200. Not 409: the caller did what
    it was asked, and answering it with an error invites a retry loop around the
    one operation that must never repeat.

    A `failed` row, by contrast, MAY be reported again — a person who retried by
    hand can record the outcome. What no timer does is retry by itself.
    """
    item = await _load_item(session, body.item_id, perms)
    # The importer owns its own rows and rewrites them hourly; a verdict written
    # onto one would be gone by morning with nothing said.
    _assert_writable(item)
    for result in body.results:
        _validate_result(result)

    rows = (
        await session.exec(
            select(ContentPublication).where(ContentPublication.item_id == item.id)
        )
    ).all()
    by_channel = {row.channel: row for row in rows}

    now = naive_utc_now()
    for result in body.results:
        row = by_channel.get(result.channel)
        if row is None:
            # Never planned for this channel. 409 rather than 404, and the
            # distinction is worth the sentence: the item exists and the caller
            # may see it — what does not exist is the instruction it claims to
            # be answering.
            raise HTTPException(
                409,
                f"{result.channel} was never planned for this entry, so there is "
                "nothing to record against it.",
            )
        if row.status == "published":
            # Terminal. Idempotency, and the only thing standing between a
            # retry and the same post appearing twice.
            continue
        if row.status not in ("planned", "failed"):
            # `draft` and `deleted` are the importer's words about a channel it
            # read back. A caller must not overwrite those.
            raise HTTPException(
                409,
                f"{result.channel} carries the status {row.status!r}, which the "
                "collection run owns. Only a planned or failed channel can be "
                "recorded here.",
            )

        row.status = result.status
        row.text = result.text
        if result.status == "published":
            row.external_id = result.external_id
            row.permalink = result.permalink
            row.published_at = now
            row.checked_at = now
            # A channel that failed and was retried by hand is no longer
            # failing; leaving the old reason attached would misread as current.
            row.error = None
        else:
            row.error = result.error
        session.add(row)

    await session.flush()
    fresh = (
        await session.exec(
            select(ContentPublication).where(ContentPublication.item_id == item.id)
        )
    ).all()
    item.status = _item_status_from(list(fresh))
    # `occurred_at` moves to the moment it actually went out, and ONLY then. A
    # draft carries its creation time there because the column is NOT NULL; once
    # the round has reached a channel the published timeline sorts on it, and a
    # post filed under the day somebody started writing it sorts wrong.
    if item.status in ("published", "partial"):
        item.occurred_at = min(
            (row.published_at for row in fresh if row.published_at is not None),
            default=item.occurred_at,
        )
    item.updated_at = now
    session.add(item)
    return await _fresh(session, item)
