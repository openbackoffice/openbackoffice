"""Marketing — newsletter subscribers, channels and consent (Session MK-1).

**The subscribers half of the module.** The composer, the send path and the
unsubscribe link arrived with MK-2 Teil B and live next door, in
`marketing_campaigns.py` and `newsletter_public.py` — split by size, not by
security: the first two sit behind the same module gate, and only the
unsubscribe route is ungated, because the person clicking it has no account.

Tenant semantics: STRICTLY BOUND, like Staff and unlike the CRM. A subscriber
belongs to one company, `tenant_id` is NOT NULL, and every query goes through
`tenant_scope`. The consent someone gave to tenant B is not consent given to tenant A
Ridge, so there is no cross-tenant view to be had here.

Rights: the module is held by exactly one account (scope sync 7f), and both
broad presets are excluded from handing it out (`PRESET_EXCLUDED` in
core/permissions.py). That exclusion was expected to END with MK-2 and
deliberately did not — see the note there for the reason and its new condition.
"""
import hashlib
import uuid
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, ConfigDict, EmailStr
from sqlalchemy import delete as sa_delete
from sqlalchemy import or_
from sqlalchemy import update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.database import get_session
from app.models.mail import Mail
from app.models.marketing import (
    NewsletterCampaignSend,
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.models.newsletter_intake import NewsletterIntake
from app.models.person import Person
from app.models.user import User
from app.services.marketing import (
    CHANNEL_DEFINITIONS,
    LANGUAGES,
    SUBSCRIBER_STATUSES,
    apply_channel_choice,
    apply_plan,
    apply_status_to_subscriptions,
    channels_of,
    clear_language_choice,
    ensure_channels,
    normalize_email,
)
from app.services.marketing import resolve_marketing_tenant_id
from app.services.marketing_import import build_plan, parse_blocklist, parse_contacts
from app.services import newsletter_intake

router = APIRouter(prefix="/marketing", tags=["marketing"])


# ── Schemas ──────────────────────────────────────────────────────────────────


class SubscriberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    #: Optional, and `None` means "not stated" rather than "invalid" (MK-2 Teil
    #: A). It used to default to 'en', which wrote a language nobody had entered
    #: AND stamped it `language_source='manual'` — a stated choice, invented by
    #: the schema. A missing language now produces ('both', 'unknown').
    #:
    #: ⚠️ `extra="forbid"` above forbids UNKNOWN keys, not missing ones, so a
    #: client that simply omits `language` is unaffected by it.
    language: Optional[str] = None
    #: Optional link to a CRM contact. One-directional and optional by design
    #: (decision 4): a mailing list must not flood the contact list.
    person_id: Optional[int] = None
    consent_at: Optional[datetime] = None
    notes: Optional[str] = None
    #: Which channels to put them on, as KEYS (NL-WEB-1), the same contract as
    #: `SubscriberUpdate.channel_keys`. `None` keeps the old default: every
    #: public channel. A list replaces it, and an empty list is allowed — a
    #: subscriber on no list yet, with a row on every channel saying so.
    channel_keys: Optional[list[str]] = None


class SubscriberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: Optional[EmailStr] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    language: Optional[str] = None
    status: Optional[str] = None
    person_id: Optional[int] = None
    consent_at: Optional[datetime] = None
    notes: Optional[str] = None
    #: Which channels this person is on, as KEYS (MK-5). `None` means "leave the
    #: memberships alone", which is what every existing caller sends; a list —
    #: including an empty one — replaces them.
    #:
    #: ⚠️ **Keys, not ids, and that is not a style choice.** A channel id belongs
    #: to one company, so an id-based edit screen has to know which company's
    #: `magazine` it is looking at before it can even render. The key is the same
    #: word in both companies, and `ensure_channel` resolves it against the
    #: SUBSCRIBER's company — so a wrong-company id cannot be smuggled in,
    #: because no id is accepted at all.
    #:
    #: ⚠️ It goes through `apply_channel_choice`, the same function the public
    #: preference page uses, so an unticked channel becomes 'unsubscribed' rather
    #: than losing its row. Two writers, one rule; a second implementation here
    #: is exactly how the global and the per-channel status axis drift apart.
    #:
    #: ⚠️ **Unlike the public page, ALL channels are in scope here**, the internal
    #: test list included. This is the manager's screen: it is the one place the
    #: test list can be populated at all, which is the whole reason MK-5 added
    #: this field.
    channel_keys: Optional[list[str]] = None


class SubscriberChannelOut(BaseModel):
    """One channel and whether this subscriber is on it (MK-5).

    Added because the subscriber tile showed a language and nothing else, and
    the operator read his own row after answering the preference page: *"auf der
    subscriber-seite sehe ich bei mir selber, dass nur noch die sprache steht.
    aber ich habe beide häkchen gelassen bei welchen newsletter."* Both ticks
    WERE stored — measured on production, `Friends & Family` and `Magazine` both
    `subscribed` — the screen simply never showed them. A screen that omits the
    answer to the question the mail just asked is how a working feature gets
    reported as broken.

    `is_public` travels so the tile can mark the test list as ours rather than
    letting it sit among the real ones looking like something a subscriber chose.
    """

    model_config = ConfigDict(extra="forbid")
    key: str
    name: str
    subscribed: bool
    is_public: bool


class SubscriberOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    email: str
    first_name: Optional[str]
    last_name: Optional[str]
    language: str
    language_source: str
    status: str
    status_source: Optional[str]
    status_at: Optional[datetime]
    consent_source: Optional[str]
    consent_at: Optional[datetime]
    person_id: Optional[int]
    #: Denormalised for the list screen so it can show the contact's name
    #: without a second round trip. `person_is_archived` is carried because
    #: archiving a Person deliberately changes NOTHING here (A.4 case 2) — the
    #: link stays and the screen says so, rather than the row quietly changing
    #: meaning.
    person_name: Optional[str] = None
    person_is_archived: Optional[bool] = None
    import_batch_id: Optional[str]
    imported_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime
    notes: Optional[str]
    #: Every channel of this subscriber's company, each with a yes or no (MK-5).
    #: ALL of them rather than only the subscribed ones, because "not on the
    #: magazine" is an answer the screen has to be able to show — a list of ticks
    #: with no boxes cannot say which question was asked.
    #:
    #: ⚠️ The `[]` default is a BELT, not a route anybody takes. `_out` is the
    #: only producer of this schema (checked, MK-5) and all four subscriber
    #: routes go through it with memberships attached, so an empty list never
    #: actually ships. It is spelled out anyway because a required field here
    #: would turn "somebody added a fifth route and forgot" into a 500 on a read
    #: route, and an empty chip row is the better failure of those two.
    channels: list[SubscriberChannelOut] = []


class ChannelOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    key: str
    name: str
    description: Optional[str]
    is_active: bool
    #: NL-WEB-1: the add-subscriber form ticks public lists by default and
    #: marks the internal one, without knowing its key.
    is_public: bool
    subscriber_count: int


class RowNoteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_number: int
    email: str
    detail: str


class ImportReportOut(BaseModel):
    """What the run did, or would do. Identical shape for both.

    Wider than the six categories on purpose: without the counts at the bottom
    the report cannot be held against the target figures the operator read out of
    Brevo, and a report that cannot be contradicted is always right.
    """

    model_config = ConfigDict(extra="forbid")
    dry_run: bool
    #: Present on both runs. A receipt, not a lock: it lets the PR and the
    #: closing entry name WHICH file was meant. The server does not couple the
    #: two runs — that would need state the schema does not carry.
    file_sha256: str
    blocklist_sha256: str
    #: Only on the real run; the dry run has nothing to stamp rows with.
    import_batch_id: Optional[str]

    data_rows: int
    skipped_blank_rows: int

    # The six categories of B.3. Their sum equals `data_rows`; a test holds it.
    created: int
    created_blocked: int
    unchanged: int
    unsubscribe_applied: int
    differing_not_changed: int
    rejected: int
    duplicate_in_file: int
    category_total: int

    rejected_rows: list[RowNoteOut]
    differing_rows: list[RowNoteOut]
    duplicate_rows: list[RowNoteOut]
    language_to_check: list[RowNoteOut]
    blocklist_not_in_file: list[str]
    blocklist_warnings: list[str]

    # The figures the target numbers are checked against.
    language_by_value: dict[str, int]
    language_by_source: dict[str, int]
    status_after: dict[str, int]
    consent_at_set: int
    consent_source_without_date: int
    without_first_name: int


# ── Helpers ──────────────────────────────────────────────────────────────────


async def _person_labels(
    person_ids: list[int], session: AsyncSession
) -> dict[int, tuple[str, bool]]:
    """Name and archived flag per linked person, for the list screen."""
    ids = [pid for pid in person_ids if pid is not None]
    if not ids:
        return {}
    rows = (await session.exec(select(Person).where(Person.id.in_(ids)))).all()
    return {
        p.id: (f"{p.first_name} {p.last_name}".strip(), p.is_archived) for p in rows
    }


async def _channel_memberships(
    subscribers: list[NewsletterSubscriber], session: AsyncSession
) -> dict[int, list[SubscriberChannelOut]]:
    """Channel ticks per subscriber, in TWO queries for the whole page (MK-5).

    ⚠️ **Batched on purpose.** The list screen renders up to 200 subscribers, and
    a per-row lookup would be 400 round trips for a page — the shape
    `_person_labels` directly above already avoids for the same screen. Written
    the same way so the two read as one pattern.

    Channels come from `channels_of`, which creates nothing: this runs on GET
    routes whose promise is that they do not write.

    ⚠️ **But the list is the UNION of the rows that exist and the channels that
    are DEFINED, and that union is what makes the test list reachable at all.**
    `ensure_channels` creates a missing channel lazily, on the first write that
    needs it — so on a database that has never been written to since MK-5, the
    `internal-test` row does not exist. Showing only existing rows would then
    render two chips, and the chip is the only control there is: the channel
    nobody can see is the channel nobody can join, and the one feature this
    session added would be unreachable on the very deployment it was built for.
    Found in the browser on 2026-09-09, not in the suite — the test database is
    written to by its own fixtures, so every gate had all three rows already.

    A defined-but-not-yet-created channel therefore appears with its definition's
    name, `subscribed=False`, and no id. That is honest on both counts: nobody is
    on a channel that does not exist, and the PATCH addresses channels by KEY and
    calls `ensure_channels`, so ticking one creates it. A channel a company has
    that is NOT in the definitions keeps appearing too — it sorts last, exactly
    as `channels_of` orders it.

    A MISSING subscription row renders as `subscribed=False`, following
    models/marketing.py: "no row" means "not asked yet", and the honest rendering
    of that is an empty box rather than an absent one.
    """
    if not subscribers:
        return {}
    tenant_ids = {s.tenant_id for s in subscribers}
    by_tenant: dict[int, list[SubscriberChannelOut]] = {}
    existing_ids: dict[int, dict[str, int]] = {}
    for tid in tenant_ids:
        rows_for_tenant = await channels_of(session, tid)
        existing_ids[tid] = {c.key: c.id for c in rows_for_tenant}
        seen = {c.key for c in rows_for_tenant}
        by_tenant[tid] = [
            SubscriberChannelOut(
                key=c.key, name=c.name, subscribed=False, is_public=c.is_public
            )
            for c in rows_for_tenant
        ] + [
            SubscriberChannelOut(key=key, name=name, subscribed=False, is_public=public)
            for key, name, _description, public in CHANNEL_DEFINITIONS
            if key not in seen
        ]

    rows = (
        await session.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id.in_(  # type: ignore[attr-defined]
                    [s.id for s in subscribers]
                )
            )
        )
    ).all()
    subscribed: set[tuple[int, int]] = {
        (r.subscriber_id, r.channel_id) for r in rows if r.status == "subscribed"
    }
    return {
        sub.id: [
            channel.model_copy(
                update={
                    "subscribed": (
                        sub.id,
                        existing_ids.get(sub.tenant_id, {}).get(channel.key, -1),
                    )
                    in subscribed
                }
            )
            for channel in by_tenant.get(sub.tenant_id, [])
        ]
        for sub in subscribers
    }


def _out(
    sub: NewsletterSubscriber,
    labels: dict[int, tuple[str, bool]],
    channels: Optional[dict[int, list[SubscriberChannelOut]]] = None,
) -> SubscriberOut:
    label = labels.get(sub.person_id) if sub.person_id else None
    return SubscriberOut(
        channels=(channels or {}).get(sub.id, []),
        id=sub.id,
        tenant_id=sub.tenant_id,
        email=sub.email,
        first_name=sub.first_name,
        last_name=sub.last_name,
        language=sub.language,
        language_source=sub.language_source,
        status=sub.status,
        status_source=sub.status_source,
        status_at=sub.status_at,
        consent_source=sub.consent_source,
        consent_at=sub.consent_at,
        person_id=sub.person_id,
        person_name=label[0] if label else None,
        person_is_archived=label[1] if label else None,
        import_batch_id=sub.import_batch_id,
        imported_at=sub.imported_at,
        created_at=sub.created_at,
        updated_at=sub.updated_at,
        notes=sub.notes,
    )


async def _load(
    subscriber_id: int, perms: Permissions, session: AsyncSession
) -> NewsletterSubscriber:
    sub = await session.get(NewsletterSubscriber, subscriber_id)
    if not sub:
        raise HTTPException(404, "Not found")
    # 404 rather than 403 for a company the caller may not see. Not invented
    # here: `assert_tenant_allowed` already carries that rule and its reason
    # (avoiding an enumeration oracle).
    assert_tenant_allowed(sub.tenant_id, perms)
    return sub


async def _check_person(
    person_id: Optional[int],
    tenant_id: int,
    perms: Permissions,
    session: AsyncSession,
) -> None:
    """A subscriber may only point at a person of its OWN company.

    `persons` is cross-tenant, the subscribers are not. Without this check a
    tenant B subscriber could carry an tenant A contact, and the list screen would
    show a name from a company the row does not belong to.
    """
    if person_id is None:
        return
    person = await session.get(Person, person_id)
    if not person:
        raise HTTPException(422, "Unknown person")
    assert_tenant_allowed(person.tenant_id, perms)
    if person.tenant_id != tenant_id:
        raise HTTPException(422, "Person belongs to a different company")


# `_apply_status_to_subscriptions` used to live here and is now
# `services.marketing.apply_status_to_subscriptions`. It moved in MK-2 Teil B
# because the unsubscribe link is an UNAUTHENTICATED route and cannot sit behind
# this router's module gate — it would otherwise have had to import a private
# name out of a gated module, or grow a second copy of the one rule that keeps
# the two status axes together. See that module's docstring.


# ── Routes ───────────────────────────────────────────────────────────────────
# Literal paths before dynamic ones (architecture.md rule): /subscribers and
# /channels are registered before /subscribers/{subscriber_id}.


@router.get("/subscribers", response_model=list[SubscriberOut])
async def list_subscribers(
    search: Optional[str] = Query(default=None),
    language: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    channel: Optional[str] = Query(default=None, description="Channel key"),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The subscriber list.

    **An unknown filter value is a 422, never the full list.** That is the
    explicit counter-design to `GET /persons?tag=X`, which drops an unknown tag
    with `if tag_obj:` and no else and hands back everything — a filter that
    silently does not apply is worse than one that refuses, because the caller
    reads the result as filtered.
    """
    if language is not None and language not in LANGUAGES:
        raise HTTPException(422, f"Unknown language: {language}")
    if status is not None and status not in SUBSCRIBER_STATUSES:
        raise HTTPException(422, f"Unknown status: {status}")

    query = select(NewsletterSubscriber).where(
        tenant_scope(NewsletterSubscriber, perms)
    )
    if language:
        query = query.where(NewsletterSubscriber.language == language)
    if status:
        query = query.where(NewsletterSubscriber.status == status)
    if channel:
        # ⚠️ ALL matching channels, not `.first()` (MK-4). A key is unique per
        # COMPANY, not globally — `uq_newsletter_channel_tenant_key` says so —
        # so a caller who holds both companies has two rows behind
        # `?channel=magazine`, and taking the first silently filtered the list
        # down to one company's subscribers while still calling itself a channel
        # filter.
        #
        # The bug is older than this session: both companies have had a
        # `default` channel since MK-1. What changes today is that it can
        # actually be reached — this endpoint's own docstring notes that "with a
        # single channel a channel filter would be an empty choice", and MK-4 is
        # the session that ends that.
        channel_ids = (
            await session.exec(
                select(NewsletterChannel.id).where(
                    NewsletterChannel.key == channel,
                    tenant_scope(NewsletterChannel, perms),
                )
            )
        ).all()
        if not channel_ids:
            raise HTTPException(422, f"Unknown channel: {channel}")
        subscriber_ids = (
            await session.exec(
                select(NewsletterSubscription.subscriber_id).where(
                    NewsletterSubscription.channel_id.in_(channel_ids),  # type: ignore[attr-defined]
                    NewsletterSubscription.status == "subscribed",
                )
            )
        ).all()
        query = query.where(NewsletterSubscriber.id.in_(subscriber_ids or [-1]))
    if search:
        q = f"%{search}%"
        query = query.where(
            or_(
                NewsletterSubscriber.email.ilike(q),
                NewsletterSubscriber.first_name.ilike(q),
                NewsletterSubscriber.last_name.ilike(q),
            )
        )

    rows = (
        await session.exec(query.order_by(NewsletterSubscriber.email))
    ).all()
    labels = await _person_labels([r.person_id for r in rows], session)
    memberships = await _channel_memberships(list(rows), session)
    return [_out(r, labels, memberships) for r in rows]


@router.get("/channels", response_model=list[ChannelOut])
async def list_channels(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The channels of the caller's companies.

    NO SCREEN IN MK-1, on purpose: with a single channel a channel filter would
    be an empty choice. The endpoint exists because Teil B's report and the
    later "private/magazine" split both need it, and a prepared endpoint is
    worth more than a forgotten one. Same for the `channel=` filter above.
    """
    channels = (
        await session.exec(
            select(NewsletterChannel)
            .where(tenant_scope(NewsletterChannel, perms))
            .order_by(NewsletterChannel.key)
        )
    ).all()
    out: list[ChannelOut] = []
    for ch in channels:
        count = len(
            (
                await session.exec(
                    select(NewsletterSubscription.id).where(
                        NewsletterSubscription.channel_id == ch.id,
                        NewsletterSubscription.status == "subscribed",
                    )
                )
            ).all()
        )
        out.append(
            ChannelOut(
                id=ch.id,
                tenant_id=ch.tenant_id,
                key=ch.key,
                name=ch.name,
                description=ch.description,
                is_active=ch.is_active,
                is_public=ch.is_public,
                subscriber_count=count,
            )
        )
    return out


@router.get("/subscribers/{subscriber_id}", response_model=SubscriberOut)
async def get_subscriber(
    subscriber_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Single subscriber.

    Built in Teil A WITHOUT a screen of its own: the list carries every field
    today. It exists because Teil B's report links into it and because the
    contact-card view of MK-2 will. Said out loud here so it is a prepared
    endpoint rather than a forgotten one.
    """
    sub = await _load(subscriber_id, perms, session)
    labels = await _person_labels([sub.person_id], session)
    return _out(sub, labels, await _channel_memberships([sub], session))


@router.post("/subscribers", response_model=SubscriberOut, status_code=201)
async def create_subscriber(
    body: SubscriberIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Add one subscriber by hand.

    The company comes from the SERVER, never from the body: `tenant_id` is NOT
    NULL, and letting a client name the company on a table that holds consent
    is the kind of implied tenant that goes wrong quietly.

    ⚠️ **Which company, since NL-WEB-1: the marketing company first.** the operator,
    2026-10-14: *"immer tenant B, tenant A macht kein marketing"*. That company is
    already an installation value — `marketing_tenant_key` (`brevo_tenant_key` until
    tenant B-WEB-1), the company the mailing
    list belongs to — so this asks it rather than naming one in code (NI-1).
    Only where it is unset does the caller's active company decide, as before.
    The reason it changed: with the active company deciding, a subscriber typed
    in while the header showed the other company was filed under it silently,
    the MK-3 misfiling in miniature.

    `consent_source` is 'manual' on every hand-entered row since NL-WEB-1, with
    or without a date: the source says HOW the consent reached us, and that is
    the same fact whether or not somebody knew the day.
    """
    # ⚠️ The `is not None` half is load-bearing, not defensive. `language` became
    # optional in MK-2 Teil A, and without this precondition `None not in
    # LANGUAGES` is true — so every POST that omits a language, which is the
    # ordinary case, would answer `422 Unknown language: None`. The two changes
    # belong together in one commit.
    if body.language is not None and body.language not in LANGUAGES:
        raise HTTPException(422, f"Unknown language: {body.language}")

    tenant_id = await resolve_marketing_tenant_id(session) or user.default_tenant_id
    if tenant_id is None:
        # Said explicitly rather than left to the NOT NULL constraint: without
        # this the caller gets a 500 from the database, or a 404 from
        # `assert_tenant_allowed` (because `None not in perms.tenant_ids` is
        # true), and neither names the actual problem.
        raise HTTPException(422, "No active company selected")
    assert_tenant_allowed(tenant_id, perms)
    await _check_person(body.person_id, tenant_id, perms, session)
    channels = await ensure_channels(session, tenant_id)
    by_key = {c.key: c for c in channels}
    if body.channel_keys is not None:
        unknown = [k for k in body.channel_keys if k not in by_key]
        if unknown:
            raise HTTPException(422, f"Unknown channel: {', '.join(sorted(set(unknown)))}")

    email = normalize_email(str(body.email))
    # Value and source are decided TOGETHER, and that is the point of the pair.
    # `language_source="manual"` used to be written unconditionally, so a POST
    # without a language produced ('both', 'manual') after the schema change —
    # "decided on both" for somebody who typed nothing. That is the same lie as
    # the old 'en' default, moved to the next field along.
    language = body.language if body.language is not None else "both"
    language_source = "manual" if body.language is not None else "unknown"
    sub = NewsletterSubscriber(
        tenant_id=tenant_id,
        email=email,
        first_name=body.first_name,
        last_name=body.last_name,
        language=language,
        # A hand-entered language is stated, not guessed or imported — but only
        # when one was actually entered. Nothing entered is 'unknown', which
        # reads as "has not chosen yet, receives both".
        language_source=language_source,
        status="active",
        consent_source="manual",
        consent_at=body.consent_at,
        person_id=body.person_id,
        created_by_user_id=user.id,
        notes=body.notes,
    )
    session.add(sub)
    # The duplicate check is the DATABASE constraint, not a SELECT before the
    # INSERT, and that is deliberate on both counts:
    #   * a read-then-write pre-check is a race — two clicks a millisecond apart
    #     both find nothing and both insert;
    #   * a pre-check would also make `UNIQUE(tenant_id, email)` untestable,
    #     because removing it would change nothing observable. A guard nobody
    #     can see fail is a guard nobody knows is still there.
    # Same shape as `DELETE /persons/{id}`, which turns an IntegrityError into a
    # 409 rather than pre-flighting every foreign key.
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "This address is already a subscriber")

    # Every subscriber gets a subscription row on EVERY channel, so that "no
    # row" never has to be read as either "not subscribed" or "not asked yet"
    # (A.3). All channels rather than the default one since MK-4, for the reason
    # `apply_plan` states at length: a hand-entered subscriber and an imported
    # one must not end up in different classes, and `apply_channel_choice`
    # promises that after a save every channel carries a row.
    #
    # ⚠️ **A row on every channel, but SUBSCRIBED only to the public ones**
    # (MK-5). Before the internal test channel existed the two were the same
    # sentence, and reading them as one would now put every new subscriber on our
    # rehearsal list — where the next test send would reach them. The invariant
    # that matters is unchanged (a row exists everywhere, so "no row" still never
    # arises); what is not automatic is BEING ON a list nobody offered them.
    #
    # With `channel_keys` (NL-WEB-1) the person entering them says which lists,
    # the internal test list included — this is the manager's screen, the rule
    # of `SubscriberUpdate.channel_keys`. One writer for both: `apply_channel_choice`
    # also writes the row on every channel.
    if body.channel_keys is not None:
        await apply_channel_choice(
            sub, {by_key[k].id for k in body.channel_keys}, channels, session
        )
    else:
        for channel in channels:
            session.add(
                NewsletterSubscription(
                    subscriber_id=sub.id,
                    channel_id=channel.id,
                    status="subscribed" if channel.is_public else "unsubscribed",
                )
            )
    await session.commit()
    await session.refresh(sub)
    labels = await _person_labels([sub.person_id], session)
    return _out(sub, labels, await _channel_memberships([sub], session))


@router.patch("/subscribers/{subscriber_id}", response_model=SubscriberOut)
async def update_subscriber(
    subscriber_id: int,
    body: SubscriberUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Edit a subscriber. **This is also how somebody is unsubscribed.**

    Unsubscribing is a PATCH on `status`, not a DELETE. The two are genuinely
    different: an unsubscribe is a fact worth keeping (we know we may not write
    to this address), a deletion is the right-to-erasure case where the record
    itself has to go.
    """
    sub = await _load(subscriber_id, perms, session)
    data = body.model_dump(exclude_unset=True)

    # `None` is now a MEANING and not a bad body — see the `language` branch
    # below. Everything else still has to be a known value.
    if (
        "language" in data
        and data["language"] is not None
        and data["language"] not in LANGUAGES
    ):
        raise HTTPException(422, f"Unknown language: {data['language']}")
    if "status" in data and data["status"] not in SUBSCRIBER_STATUSES:
        raise HTTPException(422, f"Unknown status: {data['status']}")
    if "person_id" in data:
        await _check_person(data["person_id"], sub.tenant_id, perms, session)

    if "email" in data and data["email"] is not None:
        # Same normalisation as POST and as the Teil-B import: one function, or
        # the unique constraint protects three different things.
        sub.email = normalize_email(str(data["email"]))
    for field in ("first_name", "last_name", "notes", "person_id", "consent_at"):
        if field in data:
            setattr(sub, field, data[field])
    if "language" in data:
        if data["language"] is None:
            # ⚠️ **THE WAY BACK, built in MK-4.** Until then this branch did not
            # exist and the check above answered `422 Unknown language: None`,
            # with the reasoning that inventing a meaning for `null` would be
            # guessing between "reset me" and "I sent a bad body". What settles
            # it is that the preference page now WRITES ('…','manual') to real
            # people: a mis-click has to be correctable, and this is the only
            # place a human can correct it. `models/marketing.py` and
            # `clear_language_choice` carry the long form.
            #
            # It is deliberately NOT offered on the public page (the operator,
            # 2026-08-19): for the reader "I want both" and "I have not decided"
            # are the same mail, and only the second lets us ask again.
            clear_language_choice(sub)
        else:
            # Always 'manual', including for 'both'. A PATCH is an input either
            # way: "I want both" is a CHOICE, not a withdrawal of one, and it is
            # exactly the choice that distinguishes ('both','manual') from
            # ('both','unknown').
            sub.language = data["language"]
            sub.language_source = "manual"
    if "consent_at" in data and data["consent_at"] is not None and not sub.consent_source:
        sub.consent_source = "manual"

    status_changed = "status" in data and data["status"] != sub.status
    if status_changed:
        sub.status = data["status"]
        sub.status_source = "manual"
        sub.status_at = datetime.utcnow()

    sub.updated_at = datetime.utcnow()
    session.add(sub)
    if status_changed:
        await apply_status_to_subscriptions(sub, session)

    # ⚠️ **AFTER the status, and the order is the rule** (MK-5). Both functions
    # write `subscriptions.status`, and `apply_channel_choice` says in its own
    # docstring that running the status one afterwards would force every row back
    # to 'subscribed' and erase the choice just made. So an explicit list of
    # channels is the LAST word in this request — which is what somebody sending
    # both fields means: "reactivate them, and here is exactly which lists".
    if data.get("channel_keys") is not None:
        # ⚠️ Refused for somebody we may not write to at all, the same rule the
        # public preference page follows and for the same reason: ticking a
        # channel for an unsubscribed person makes the two status axes disagree
        # on screen. It would not actually send anything — `_recipients` demands
        # BOTH axes — so the damage is a lit chip on a row marked "Unsubscribed",
        # which is worse than a refusal because it looks like a decision somebody
        # made.
        #
        # Checked AFTER the status assignment above on purpose: that makes
        # "reactivate them and put them on these lists" a single valid request,
        # which is the sequence a person actually wants.
        if sub.status != "active":
            raise HTTPException(
                422,
                f"This subscriber is '{sub.status}', so no list applies to them. "
                "Set them back to active first, or do both in one go.",
            )
        channels = await ensure_channels(session, sub.tenant_id)
        by_key = {c.key: c for c in channels}
        unknown = [k for k in data["channel_keys"] if k not in by_key]
        if unknown:
            # Named rather than ignored. A key that silently does nothing is how
            # somebody adds an address to the test list, sees a green toast, and
            # finds out at the next rehearsal that it never happened.
            raise HTTPException(422, f"Unknown channel: {', '.join(sorted(set(unknown)))}")
        await apply_channel_choice(
            sub, {by_key[k].id for k in data["channel_keys"]}, channels, session
        )
    try:
        await session.commit()
    except IntegrityError:
        # Renaming onto an address that already exists in this company. Same
        # rule as POST: the constraint decides, not a pre-flight SELECT.
        await session.rollback()
        raise HTTPException(409, "This address is already a subscriber")
    await session.refresh(sub)
    labels = await _person_labels([sub.person_id], session)
    return _out(sub, labels, await _channel_memberships([sub], session))


@router.delete("/subscribers/{subscriber_id}", status_code=204)
async def delete_subscriber(
    subscriber_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Erase a subscriber. **Not the same thing as unsubscribing.**

    This is the right-to-erasure path; the unsubscribe is a PATCH on `status`.

    TWO children are deleted BY HAND first, since MK-2 Teil B — the database
    cascades nowhere in this repo, so `DELETE /persons/{id}` (persons.py:478-490)
    is the pattern for both.

      * `newsletter_subscriptions`, since Teil A.
      * `newsletter_campaign_sends`, new here. **Without it the 204 becomes an
        IntegrityError** the moment this person has ever been sent a newsletter,
        which after the first mailing is every one of them.

    And the ledger is more than a foreign key: its rows carry a SNAPSHOT of the
    address. A snapshot that survived the right-to-erasure path would make the
    erasure incomplete — the address would still be there, in the one table
    nobody thinks to look in.

    ⚠️ **The price, and it is real:** the counts of an old campaign shrink when
    somebody exercises this. A campaign that shows "90 sent" today may show "89"
    next year. That is the correct trade — the alternative is keeping a deleted
    person's address — but it means the ledger answers "who did we send to, of
    the people we still hold" and not "how many mails went out".

    **No trash.** `deleted_rows` holds tasks only, and the `/trash` router hangs
    on the DASHBOARD module; a second archiving module would make that gate the
    wrong answer — everyone with Dashboard rights would be able to read what
    Marketing exists to keep separate.
    """
    sub = await _load(subscriber_id, perms, session)
    # `sa_delete` and not `session.delete()` per row, and the difference is not
    # style: the two models carry no ORM relationship, so the unit of work has
    # nothing to order the two deletes by and is free to emit the parent first.
    # It did, and the test caught it as a ForeignKeyViolationError. A statement
    # executes here and now. Same call shape as `DELETE /persons/{id}`.
    await session.exec(
        sa_delete(NewsletterSubscription).where(
            NewsletterSubscription.subscriber_id == sub.id
        )
    )
    await session.exec(
        sa_delete(NewsletterCampaignSend).where(
            NewsletterCampaignSend.subscriber_id == sub.id
        )
    )
    # NL-WEB-1: the intake rows keep the record that a mail arrived, not the
    # address. Same reasoning as the ledger snapshot above. The source mail
    # itself stays in `mails`, like every other mail that names this person.
    await session.exec(
        sa_update(NewsletterIntake)
        .where(
            or_(
                NewsletterIntake.subscriber_id == sub.id,
                NewsletterIntake.email == sub.email,
            ),
            NewsletterIntake.tenant_id == sub.tenant_id,
        )
        .values(subscriber_id=None, email=None, name=None)
    )
    await session.delete(sub)
    await session.commit()
    return None


# ── Website intake (NL-WEB-1) ────────────────────────────────────────────────


class IntakeOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    mail_id: Optional[int]
    kind: str
    status: str
    outcome: Optional[str]
    email: Optional[str]
    name: Optional[str]
    language: Optional[str]
    #: tenant B-WEB-1: the company site's `Site` field; None for the guest website.
    site: Optional[str] = None
    submitted_at: Optional[datetime]
    subscriber_id: Optional[int]
    error: Optional[str]
    subject: Optional[str]
    created_at: datetime
    #: True while this row is a needs-you case (or, for 'other', still listed):
    #: an unreadable sign-up or an open bounce whose subscriber is still active.
    needs_action: bool


#: How many settled rows the screen shows under the open ones.
INTAKE_RECENT = 30


@router.get("/intake", response_model=list[IntakeOut])
async def list_intake(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What arrived from the website and in the newsletter mailbox.

    Every row that still needs somebody first, then the last INTAKE_RECENT
    settled ones. Reading runs the ingest first — the indemnity list's rule —
    so the screen never trails the mailbox by a tick; it is one indexed select
    when there is nothing new.
    """
    await newsletter_intake.ingest_pending(session)
    rows = (await session.exec(
        select(NewsletterIntake, Mail.subject, NewsletterSubscriber.status)
        .join(Mail, Mail.id == NewsletterIntake.mail_id, isouter=True)  # type: ignore[arg-type]
        .join(
            NewsletterSubscriber,
            NewsletterSubscriber.id == NewsletterIntake.subscriber_id,  # type: ignore[arg-type]
            isouter=True,
        )
        .where(tenant_scope(NewsletterIntake, perms))
        .order_by(NewsletterIntake.id.desc())  # type: ignore[union-attr]
    )).all()

    def needs(row: NewsletterIntake, sub_status: Optional[str]) -> bool:
        if row.kind == "signup":
            return row.status == "unreadable"
        if row.kind == "bounce":
            return row.status == "open" and sub_status in (None, "active")
        return row.status == "open"

    open_rows, settled = [], []
    for row, subject, sub_status in rows:
        out = IntakeOut(
            **row.model_dump(exclude={"dismissed_at", "dismissed_by_user_id"}),
            subject=subject,
            needs_action=needs(row, sub_status),
        )
        (open_rows if out.needs_action else settled).append(out)
    return open_rows + settled[:INTAKE_RECENT]


@router.post("/intake/{intake_id}/dismiss", response_model=IntakeOut)
async def dismiss_intake(
    intake_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Settle a row by hand: an unreadable sign-up somebody dealt with, a bounce
    that needs nothing, a mail that was not for us. Only rows that need action
    can be dismissed; a sign-up that was applied is history, not a case."""
    row = await session.get(NewsletterIntake, intake_id)
    if not row:
        raise HTTPException(404, "Not found")
    assert_tenant_allowed(row.tenant_id, perms)
    if row.status not in ("unreadable", "open"):
        raise HTTPException(422, f"Nothing to dismiss: this row is '{row.status}'")
    row.status = "dismissed"
    row.dismissed_at = datetime.utcnow()
    row.dismissed_by_user_id = user.id
    session.add(row)
    await session.commit()
    await session.refresh(row)
    mail = await session.get(Mail, row.mail_id) if row.mail_id else None
    return IntakeOut(
        **row.model_dump(exclude={"dismissed_at", "dismissed_by_user_id"}),
        subject=mail.subject if mail else None,
        needs_action=False,
    )


# ── Import (Teil B) ──────────────────────────────────────────────────────────

#: Guard rails from B.1. The measured file is 12 KB and 96 rows, so these are
#: three orders of magnitude away from anything real; they exist so a wrong file
#: (a database dump, a spreadsheet export) fails fast instead of being parsed.
MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_DATA_ROWS = 5000


# ⚠️ This literal path is declared AFTER `/subscribers/{subscriber_id}`, which
# breaks the house order (architecture.md, "literal before dynamic"). It works
# because the dynamic route has no POST and Starlette keeps looking after a
# method mismatch — so the hazard is not today's routing but tomorrow's edit: the
# day somebody adds `POST /subscribers/{id}` above this line, `import` becomes an
# id. `test_import_route_is_not_shadowed` is what makes that a red test rather
# than a confusing 422 about a subscriber called "import".
@router.post("/subscribers/import", response_model=ImportReportOut)
async def import_subscribers(
    file: UploadFile = File(..., description="Brevo contact export (semicolon-separated)"),
    blocklist: UploadFile = File(..., description="Brevo blocklist export"),
    dry_run: bool = Query(default=True),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Import the Brevo export. Dry run by DEFAULT.

    `POST /bank/import` is the contract this follows, with one deliberate
    departure: there `dry_run` defaults to False, here to True. An import nobody
    previewed is an import nobody checked, and this one carries consent rather
    than account movements.

    **The blocklist is REQUIRED** (the operator’s decision, 2026-08-16), and that is the
    load-bearing rule of this endpoint. The Brevo contact export has NO blocked
    column at all — the four blocked addresses sit unmarked among the other 92.
    Importing the contact file alone would create three dead addresses and one
    unsubscribe as `active`: writing to people who asked to be left alone, which
    is the whole harm this module exists to prevent. Making the second file
    optional would mean the safe path is the one you have to remember.

    **The dry run cannot write, structurally.** It is not a write-then-roll-back:
    `build_plan()` takes no session and returns a description, and only the real
    run applies it. There is no second code path that could drift from the first,
    which is also what makes TOR B-1 hold.

    The company comes from the caller and the channel from
    `ensure_default_channel`, neither from a form field: `tenant_id` is NOT NULL,
    and an implied company on a table that holds consent is the thing that goes
    wrong quietly.
    """
    tenant_id = user.default_tenant_id
    if tenant_id is None:
        raise HTTPException(422, "No active company selected")
    assert_tenant_allowed(tenant_id, perms)

    raw = await file.read()
    raw_blocklist = await blocklist.read()
    if not raw:
        raise HTTPException(422, "The contact file is empty")
    if not raw_blocklist:
        raise HTTPException(422, "The blocklist file is empty")
    if len(raw) > MAX_UPLOAD_BYTES or len(raw_blocklist) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File too large (limit 2 MB)")

    # The uploaded bytes are never stored — the byte stream is processed and
    # dropped. The hash is the receipt that says WHICH file this report is about.
    file_sha256 = hashlib.sha256(raw).hexdigest()
    blocklist_sha256 = hashlib.sha256(raw_blocklist).hexdigest()

    try:
        parsed = parse_contacts(raw)
        blocked, blocklist_warnings = parse_blocklist(raw_blocklist)
    except ValueError as exc:
        # A missing address column is a 422 and writes NOTHING. It arrives here
        # before any session work has happened at all.
        raise HTTPException(422, str(exc))

    if len(parsed.rows) > MAX_DATA_ROWS:
        raise HTTPException(422, f"Too many rows ({len(parsed.rows)}, limit {MAX_DATA_ROWS})")

    existing_rows = (
        await session.exec(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.tenant_id == tenant_id
            )
        )
    ).all()
    existing = {row.email: row for row in existing_rows}

    plan = build_plan(parsed, blocked, existing, normalize_email)

    batch_id: Optional[str] = None
    if not dry_run:
        batch_id = uuid.uuid4().hex
        await apply_plan(plan, tenant_id, batch_id, user.id, session)

    return await _report(
        plan=plan,
        parsed=parsed,
        dry_run=dry_run,
        batch_id=batch_id,
        file_sha256=file_sha256,
        blocklist_sha256=blocklist_sha256,
        blocklist_warnings=blocklist_warnings,
        tenant_id=tenant_id,
        session=session,
    )


async def _report(
    *,
    plan,
    parsed,
    dry_run: bool,
    batch_id: Optional[str],
    file_sha256: str,
    blocklist_sha256: str,
    blocklist_warnings: list[str],
    tenant_id: int,
    session: AsyncSession,
) -> ImportReportOut:
    """The report, including the figures the target numbers are checked against.

    The three groups at the bottom are what B.4 needs: the six categories supply
    none of them, and without them "96 rows, 96 created" would be a statement
    nobody can contradict.

    On a DRY RUN the state figures describe what the database WOULD look like:
    they are computed from the current rows plus the plan, never by writing.
    """
    def note(items) -> list[RowNoteOut]:
        return [
            RowNoteOut(line_number=i.line_number, email=i.email, detail=i.detail)
            for i in items
        ]

    rows = (
        await session.exec(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.tenant_id == tenant_id
            )
        )
    ).all()

    language_by_value: dict[str, int] = {}
    language_by_source: dict[str, int] = {}
    status_after: dict[str, int] = {}
    consent_at_set = 0
    consent_source_without_date = 0
    without_first_name = 0

    def count(row_language, row_source, row_status, row_consent_at, row_consent_source, row_first_name):
        nonlocal consent_at_set, consent_source_without_date, without_first_name
        language_by_value[row_language] = language_by_value.get(row_language, 0) + 1
        language_by_source[row_source] = language_by_source.get(row_source, 0) + 1
        status_after[row_status] = status_after.get(row_status, 0) + 1
        if row_consent_at is not None:
            consent_at_set += 1
        elif row_consent_source:
            # A source without a date claims a consent whose moment nobody has.
            # That belongs in the report rather than silently in the field.
            consent_source_without_date += 1
        if not row_first_name:
            without_first_name += 1

    planned_changes = {c.subscriber_id: c for c in plan.status_changes}
    for row in rows:
        status = row.status
        if dry_run and row.id in planned_changes:
            status = planned_changes[row.id].status
        count(
            row.language, row.language_source, status,
            row.consent_at, row.consent_source, row.first_name,
        )
    if dry_run:
        for planned in plan.creates:
            count(
                planned.row.language, planned.row.language_source, planned.status,
                planned.row.consent_at,
                "brevo_added_time" if planned.row.consent_at else "brevo_import",
                planned.row.first_name,
            )

    return ImportReportOut(
        dry_run=dry_run,
        file_sha256=file_sha256,
        blocklist_sha256=blocklist_sha256,
        import_batch_id=batch_id,
        data_rows=len(parsed.rows),
        skipped_blank_rows=parsed.skipped_blank,
        created=plan.created,
        created_blocked=plan.created_blocked,
        unchanged=plan.unchanged,
        unsubscribe_applied=plan.unsubscribe_applied,
        differing_not_changed=plan.differing_not_changed,
        rejected=plan.rejected,
        duplicate_in_file=plan.duplicate_in_file,
        category_total=plan.category_total(),
        rejected_rows=note(plan.rejected_rows),
        differing_rows=note(plan.differing_rows),
        duplicate_rows=note(plan.duplicate_rows),
        language_to_check=note(plan.language_to_check),
        blocklist_not_in_file=plan.blocklist_not_in_file,
        blocklist_warnings=blocklist_warnings,
        language_by_value=language_by_value,
        language_by_source=language_by_source,
        status_after=status_after,
        consent_at_set=consent_at_set,
        consent_source_without_date=consent_source_without_date,
        without_first_name=without_first_name,
    )
