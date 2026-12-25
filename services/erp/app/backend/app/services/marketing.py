"""Shared rules of the marketing module (Session MK-1).

Four functions live here rather than in the router, and all for the same
reason: a rule that two write paths need has to have one implementation. The
Teil-B import must use exactly what the manual write path uses — an import that
normalised addresses differently from POST would defeat `UNIQUE(tenant_id,
email)` entirely, and a channel that only the migration creates would be missing
in every test.

`apply_status_to_subscriptions` joined them in MK-2 Teil B and is the sharpest
case yet. It was `_apply_status_to_subscriptions`, private to api/v1/marketing.py
— which sits behind `require_module("marketing")`. The unsubscribe link is
UNAUTHENTICATED and cannot live in that router, so it would have had to import a
private name out of a gated module, or grow a second implementation. The second
one is how the two status axes drift apart, which is the single thing this
function exists to prevent.
"""
from datetime import datetime
from typing import Optional

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.marketing import (
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.models.tenant import Tenant


async def resolve_marketing_tenant_id(session: AsyncSession) -> Optional[int]:
    """The company that does the marketing, by NAME rather than by id
    (instance value `marketing_tenant_key`; the bot: tenant B). None when unset or
    when the name matches no company.

    Moved here from `brevo_pull.resolve_tenant_id` when Brevo left
    (tenant B-WEB-1); the reason it resolves a name is unchanged: MK-3 filed 96
    subscribers under the wrong company because dev and production carry
    different ids for the same one. `Tenant.name` is stable, `display_name`
    is a label.
    """
    from app.services import instance_values

    key = await instance_values.get(session, instance_values.MARKETING_TENANT_KEY)
    if not key:
        return None
    tenant = (await session.exec(select(Tenant).where(Tenant.name == key))).first()
    return tenant.id if tenant is not None else None

#: The channel every campaign lands on unless somebody chooses otherwise.
#:
#: ⚠️ **THE KEY IS NOT RENAMED, and that is a decision rather than an
#: oversight** (MK-4). `'default'` stands in 98 subscription rows, in this
#: module, in the campaign router and in every marketing test. A sprechender
#: key would read better and would cost a data migration plus every call site;
#: what a human actually sees is `channels.name`, and THAT is what changed —
#: from "Newsletter" to "Friends & Family" (the operator, 2026-08-19). The old name
#: was the reason the split was invisible: "Newsletter" reads as the umbrella
#: over both channels rather than as one of two.
DEFAULT_CHANNEL_KEY = "default"
DEFAULT_CHANNEL_NAME = "Friends & Family"

#: The second channel (MK-4). MK-1 decision 5 postponed this split and said why
#: it would be cheap when it came: **the channel is a ROW, not a column**, so
#: this is an INSERT and not a schema change. That prediction held — no table
#: here gained a field for it.
MAGAZINE_CHANNEL_KEY = "magazine"
MAGAZINE_CHANNEL_NAME = "Magazine"

#: The internal rehearsal list (MK-5). the operator’s own addresses, and nobody else's.
#:
#: ⚠️ **It exists because a TEST SEND cannot rehearse the half of the mail that
#: matters most.** `newsletter.TEST_UNSUBSCRIBE_TOKEN` is a literal, so the
#: unsubscribe and preference links in a test mail lead to a page that says "this
#: was a test" rather than to the real thing — correct, because a draft has no
#: ledger row and therefore no real token, but it means the links MK-4 built are
#: exactly what a test cannot show. the operator, 2026-09-09: *"da links in den
#: test-emails nicht funktionieren"*. A real send to a real, tiny list can show
#: them, and a campaign already goes to exactly one channel.
#:
#: ⚠️ **Not public** (see `is_public` on the model): the 98 subscribers must
#: never be offered a tick box for our rehearsals.
TEST_CHANNEL_KEY = "internal-test"
TEST_CHANNEL_NAME = "Internal test"

#: (key, name, description, is_public) for every channel a company gets.
#: `ensure_channels()` writes whatever is missing, which is what the test
#: database and every future environment rely on: they never run migrations.
#:
#: ⚠️ A company gets ALL of them, including one with no subscribers. tenant A
#: has no list at all today, and a company that is later missing a channel every
#: other company has is a special case nobody expects to find.
#:
#: ⚠️ **The tuple grew a fourth member in MK-5**, so every consumer that unpacks
#: it had to be visited. That is the intended cost: a `dict` keyed by name would
#: have let a stale unpacking survive as a silent `KeyError`-free wrong answer,
#: whereas a widened tuple breaks loudly at every site that has not been read.
CHANNEL_DEFINITIONS: tuple[tuple[str, str, str, bool], ...] = (
    (
        DEFAULT_CHANNEL_KEY,
        DEFAULT_CHANNEL_NAME,
        "What is going on with us: the personal newsletter, for friends, "
        "family and people we know.",
        True,
    ),
    (
        MAGAZINE_CHANNEL_KEY,
        MAGAZINE_CHANNEL_NAME,
        "Longer written pieces about the region, the farm and travelling "
        "here. Written to be found by strangers as much as read by friends.",
        True,
    ),
    (
        TEST_CHANNEL_KEY,
        TEST_CHANNEL_NAME,
        "Our own addresses, for rehearsing a mailing end to end before it goes "
        "to anybody else. Never offered to subscribers.",
        False,
    ),
)

#: Value sets. Kept here so the router, the import and the tests agree; an
#: unknown value on a filter is a 422 rather than a silently full list, the
#: explicit counter-design to `GET /persons?tag=X` (persons.py:335).
#:
#: **'both' is the normal state, 'de'/'en' mean a choice was made** (the operator’s
#: decision 2026-08-16, MK-2 Teil A): the newsletter goes out bilingually in one
#: mail, and only a stated preference narrows it to one language. Whether a
#: 'both' row was never asked or actively chose both is read off
#: `language_source` — 'unknown' against 'manual' — which is that column's
#: second job since MK-2 Teil A.
#:
#: ⚠️ This tuple and `map_language()` in marketing_import.py are TWINS. Changing
#: one without the other is a silent fault: the import compares stored value
#: against parsed value on every run, so a mismatch turns every untouched row
#: into a reported difference. `test_a4_second_import_reports_no_difference` is
#: the guard.
LANGUAGES = ("de", "en", "both")

#: What the PUBLIC preference page accepts. A STRICT SUBSET of `LANGUAGES`, and
#: the difference is the whole point (the operator, 2026-08-19 review round): whoever
#: is asked has to decide, so 'both' is not on offer there.
#:
#: ⚠️ **'both' stays a legal value of the COLUMN, and must.** It is what 91 of
#: 98 rows carry, and together with `language_source='unknown'` it means "never
#: asked, receives the bilingual mail". Removing it from `LANGUAGES` would
#: invalidate most of the table; removing it from the CHOICE only stops anybody
#: newly asserting it.
#:
#: ⚠️ And 'both' is not "two mails" — a point worth stating here because it was
#: the reason given for this change and it is not what the code does. One mail
#: carries both bodies with a divider (`newsletter_email.html.jinja`,
#: `show_en`/`show_de`). Nobody has ever received the newsletter twice. What
#: this restriction actually buys is that the survey ends with a decision on
#: file for everyone who answers, instead of a shrug that reads the same as
#: silence.
PREFERENCE_LANGUAGES = ("de", "en")
LANGUAGE_SOURCES = ("imported", "detected", "unknown", "manual")
#: All three have a producer since Teil B: the blocklist export carries a REASON,
#: and `hardbounce` writes 'bounced' while `unsubscribed` writes 'unsubscribed'.
#: (Teil A claimed 'bounced' would stay unwritten because Brevo does not tell the
#: two apart. Brevo does; the CONTACT export just carries neither. See the
#: corrected note on `NewsletterSubscriber.status_source`.)
SUBSCRIBER_STATUSES = ("active", "unsubscribed", "bounced")
#: 'form' arrived with MK-2 Teil B and its producer is the unsubscribe link:
#: `POST /marketing/unsubscribe/{token}` writes it. It separates "the person did
#: this themselves" from 'manual' (somebody typed it into the ERP) and
#: 'brevo_blocklist' (it came out of the import).
#:
#: ⚠️ TWINS with the `status_source` comment in models/marketing.py. Teil A's
#: version of this line predicted the preference centre would bring the value;
#: the sending path got there first.
STATUS_SOURCES = ("brevo_blocklist", "manual", "form")
#: ✅ **'website_form' HAS a producer since MK-4-B**, and it is worth recording
#: that the value was not even in this tuple until then: MK-1 and MK-2 Teil B
#: both described it in the comment above as "a name for something nothing
#: writes", which read as if it were a member waiting for its writer. It was not
#: a member at all. Both facts are now true at once — it is in the set, and
#: `brevo_pull` writes it.
#:
#: **What produces it:** a contact that carries Brevo's `SPRACHE` attribute.
#: The sign-up form on tenant-b.example is the only thing that sets that attribute,
#: measured 2026-08-19 — the 96 rows imported from the 2026-08-16 export carry
#: it only where a human filled it in, and Brevo's own form endpoint drops the
#: field entirely.
#:
#: ⚠️ The price, stated rather than discovered later: somebody who adds a
#: contact BY HAND in Brevo and fills `SPRACHE` will be counted as
#: 'website_form'. A cut-off date would have been the alternative and it is the
#: weaker one — it separates by the day WE changed something instead of by how
#: the consent came about.
#:
#: `brevo_added_time` is separate from `brevo_import` on purpose: it means the
#: date came from ADDED_TIME, which is a sign-up and not a confirmation.
CONSENT_SOURCES = (
    "brevo_import", "brevo_added_time", "manual", "website_form",
    # NL-WEB-1: the guest website's sign-up form, read from mail. Not
    # 'website_form', which names the old Brevo form (services/newsletter_intake.py).
    "website_signup",
)
SUBSCRIPTION_STATUSES = ("subscribed", "unsubscribed")

#: The campaign lifecycle and the per-recipient ledger (MK-2 Teil B).
#:
#: ⚠️ **These two are DOCUMENTATION, not input validation.** There is no client
#: write path for either: every transition is made server-side, by `POST /send`,
#: by the job, by `cancel` and by `retry-failed`. Do not invent an endpoint that
#: accepts a status just so there is something to validate — the guard that
#: matters is `test_b14_every_status_value_has_a_producer_that_is_called`, which
#: CALLS the producers instead of restating the tuple. A test that asserts a
#: literal against itself is a tautology; the a1 language test
#: (test_marketing.py:374) is the pattern and says so.
CAMPAIGN_STATUSES = ("draft", "sending", "sent", "cancelled", "failed", "automation")
#: tenant B-WEB-1. A campaign that is never "sent" as a whole: a standing mail
#: (today only the welcome mail, `newsletter_campaigns.automation='welcome'`)
#: whose ledger rows arrive one at a time, queued by whatever event the
#: automation answers to (`newsletter_welcome.queue`). The send job runs its
#: pending rows like a 'sending' campaign's and never settles it. Editable
#: like a draft; cannot be sent, cancelled or deleted from the composer.
AUTOMATION_STATUS = "automation"
CAMPAIGN_SEND_STATUSES = ("pending", "sending", "sent", "failed")


def normalize_email(raw: str) -> str:
    """The ONE normalisation, used by POST, PATCH and the Teil-B import.

    Trim and lower-case, nothing else. No dot-stripping, no plus-tag removal:
    those are provider-specific conventions, and treating `a+news@gmail.com` as
    `a@gmail.com` would silently merge two people who asked to be kept apart.
    """
    return raw.strip().lower()


async def ensure_channel(
    session: AsyncSession, tenant_id: int, key: str
) -> NewsletterChannel:
    """Get-or-create ONE channel of this company, by key.

    The migration creates them too, and that duplication is deliberate: the test
    database never runs migrations, it builds its schema from
    `SQLModel.metadata.create_all()` (same reason constraints are declared on
    the models). A channel that existed only in the migration would be missing
    in every test, and every import test would run straight into the NULL
    foreign key it is meant to prevent. The migration serves the real database,
    this serves tests and every future environment.

    ⚠️ **Get-or-create never RENAMES.** A row that already exists is returned
    untouched, so the display-name change of MK-4 reaches production through the
    migration and not through here. That is the right way round: `name` is a
    field a human may edit in a later screen, and a function that rewrote it on
    every call would undo that edit silently.
    """
    existing: Optional[NewsletterChannel] = (
        await session.exec(
            select(NewsletterChannel).where(
                NewsletterChannel.tenant_id == tenant_id,
                NewsletterChannel.key == key,
            )
        )
    ).first()
    if existing:
        return existing

    name, description, is_public = next(
        ((n, d, p) for k, n, d, p in CHANNEL_DEFINITIONS if k == key),
        # A key that is not in the definitions is public, which is the safe
        # answer for the visible half and the unsafe one for nothing: an unknown
        # channel showing up on the preference page is a cosmetic surprise,
        # whereas silently hiding one would lose somebody's choice.
        (key, "", True),
    )
    channel = NewsletterChannel(
        tenant_id=tenant_id,
        key=key,
        name=name,
        description=description,
        is_public=is_public,
    )
    session.add(channel)
    await session.flush()
    return channel


async def ensure_channels(
    session: AsyncSession, tenant_id: int
) -> list[NewsletterChannel]:
    """Every channel of this company, creating what is missing. Order of
    `CHANNEL_DEFINITIONS`, so the personal one comes before the magazine on the
    public page rather than in whatever order the ids happen to fall."""
    return [
        await ensure_channel(session, tenant_id, key)
        for key, _, _, _ in CHANNEL_DEFINITIONS
    ]


async def channels_of(
    session: AsyncSession, tenant_id: int
) -> list[NewsletterChannel]:
    """Every channel this company HAS. Creates nothing.

    ⚠️ The read-only twin of `ensure_channels`, and it exists for one caller:
    `GET /marketing/preferences/{token}`, whose whole promise is that it changes
    nothing. `ensure_channels` flushes an INSERT for a missing channel — which
    on that route is rolled back when the request ends without a commit, so it
    is not a bug today. It is a promise kept by accident rather than by
    construction, and the accident stops holding the moment anything else in
    that request commits.

    Ordered by `CHANNEL_DEFINITIONS` rather than by id, so the personal channel
    comes before the magazine on the public page; anything unknown sorts last
    rather than disappearing.
    """
    order = {key: index for index, (key, _, _, _) in enumerate(CHANNEL_DEFINITIONS)}
    rows = (
        await session.exec(
            select(NewsletterChannel).where(NewsletterChannel.tenant_id == tenant_id)
        )
    ).all()
    return sorted(rows, key=lambda c: (order.get(c.key, len(order)), c.id or 0))


async def ensure_default_channel(
    session: AsyncSession, tenant_id: int
) -> NewsletterChannel:
    """The channel to use when NOBODY CHOSE one.

    ⚠️ Kept as its own function in MK-4 rather than folded into `ensure_channel`
    with a parameter, because it answers a different question. Its callers —
    `POST /campaigns` and the "can this company have a campaign at all" check —
    are not asking for the channel named `'default'`, they are asking what to do
    in the absence of a choice. The day that answer becomes "ask the user", this
    function gets deleted; a parameter would have hidden which call sites those
    are.
    """
    return await ensure_channel(session, tenant_id, DEFAULT_CHANNEL_KEY)


async def load_channel_for_tenant(
    session: AsyncSession, channel_id: int, tenant_id: int
) -> NewsletterChannel:
    """A channel of THIS company, or 422. **The guard MK-2 Teil A predicted.**

    `models/marketing.py` has said since MK-2 Teil A, in as many words: *"The
    check has to be written the day an endpoint lets a channel be chosen."*
    MK-4 is that day — the public preference page and `PATCH /campaigns` both
    take a channel id from outside.

    Until now the invariant "a subscription's two ends belong to the same
    company" held by CONSTRUCTION: at every place a subscription was created,
    subscriber and channel came from the same local `tenant_id`. A mixed edge
    could not arise because nothing could pick a channel. That is no longer true.

    `_check_person` in api/v1/marketing.py is the pattern, deliberately — it is
    the same shape of guard on the person edge, and it exists for the same
    reason, that the edge IS selectable. What is NOT copied is its
    `assert_tenant_allowed`: the loudest caller here is the public page, which
    has no user to hold permissions.

    ⚠️ Why this is not theoretical: in MK-3, 96 subscribers hung off the wrong
    company for two sessions without a single number looking wrong. On a
    selectable channel edge the same mistake is somebody receiving mail from a
    company they never gave anything to.
    """
    from fastapi import HTTPException

    channel = await session.get(NewsletterChannel, channel_id)
    if channel is None:
        raise HTTPException(422, "Unknown channel")
    if channel.tenant_id != tenant_id:
        raise HTTPException(422, "Channel belongs to a different company")
    return channel


async def apply_status_to_subscriptions(
    sub: NewsletterSubscriber, session: AsyncSession
) -> None:
    """Keep the two status axes from drifting apart. Caller commits.

    `subscribers.status` is the global state, `subscriptions.status` the state
    per channel. Letting a write move only the first would leave the second
    saying "subscribed" for somebody who asked to be left alone, and nobody
    would notice, because the import gates only test the import.

    Both directions are handled. Reactivating is a HUMAN act and stays possible;
    what may never happen is an IMPORT moving 'unsubscribed' back to 'active'
    (Teil B, category 3) — that direction does not exist there.

    Three callers since MK-2 Teil B: `PATCH /marketing/subscribers/{id}`, the
    import's `_apply_plan`, and the unsubscribe link. The third is why this
    moved out of the router; see the module docstring.

    ⚠️ **ASYMMETRIC since MK-5, and only in the 'active' direction.** Going
    quiet still reaches every channel — "leave me alone" has to mean all of them
    or it means nothing. Coming BACK only restores the public ones: a status
    change is a statement about whether we may write at all, and it must not be
    able to hand out a membership nobody granted. Without this, reactivating any
    subscriber would put them on the internal test list, and the next rehearsal
    would go to them.

    The cost, stated because it is real: somebody who WAS on the test list, went
    unsubscribed and came back is no longer on it. That is the safe direction of
    the two, and the list has five addresses that a human maintains.
    """
    rows = (
        await session.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id == sub.id
            )
        )
    ).all()
    # One query for the channels these rows point at, rather than a `get` per
    # row: there are three channels per company and this runs inside the import
    # loop, once per changed subscriber.
    public_ids = {
        c.id
        for c in (
            await session.exec(
                select(NewsletterChannel).where(NewsletterChannel.is_public.is_(True))  # type: ignore[attr-defined]
            )
        ).all()
    }
    now = datetime.utcnow()
    for row in rows:
        if sub.status == "active" and row.channel_id in public_ids:
            row.status = "subscribed"
            row.unsubscribed_at = None
        elif sub.status == "active":
            # A non-public channel: left exactly as it is. NOT forced to
            # 'unsubscribed' either — that would silently drop a test-list
            # membership every time somebody's status was touched.
            continue
        else:
            row.status = "unsubscribed"
            row.unsubscribed_at = row.unsubscribed_at or now
        session.add(row)


async def apply_channel_choice(
    sub: NewsletterSubscriber,
    chosen_ids: set[int],
    channels: list[NewsletterChannel],
    session: AsyncSession,
) -> None:
    """Write a per-channel choice across ALL channels of the company. Caller
    commits.

    `channels` is every channel of the subscriber's company, not only the chosen
    ones, and that is the whole shape of this function: a choice is a statement
    about each channel, including the ones that were left unticked.

    **A deselected channel becomes 'unsubscribed'; its row is never deleted**,
    and a channel with no row yet GETS one. models/marketing.py:39-44 is
    explicit that a missing row means "not asked yet" and never "does not want
    it" — so deleting on deselect, or leaving a gap, would record the one thing
    the person did not say. After this runs, every channel of the company
    carries a row for this subscriber, which is exactly the claim "they were
    asked about all of them".

    ⚠️ **`apply_status_to_subscriptions` must NOT be called after this.** It
    forces every row to match the global axis, so for an active subscriber it
    would set all channels back to 'subscribed' and erase the choice that was
    just made. The two functions answer different questions and the caller picks
    one: this one for "which channels", that one for "may we write to them at
    all". The public route therefore refuses to run this for a subscriber whose
    global status is not 'active' — see there.
    """
    existing = {
        row.channel_id: row
        for row in (
            await session.exec(
                select(NewsletterSubscription).where(
                    NewsletterSubscription.subscriber_id == sub.id
                )
            )
        ).all()
    }
    now = datetime.utcnow()
    for channel in channels:
        wanted = channel.id in chosen_ids
        row = existing.get(channel.id)
        if row is None:
            row = NewsletterSubscription(
                subscriber_id=sub.id,
                channel_id=channel.id,
                status="subscribed" if wanted else "unsubscribed",
                unsubscribed_at=None if wanted else now,
            )
        else:
            row.status = "subscribed" if wanted else "unsubscribed"
            # Keep the FIRST unsubscribe date rather than restamping it: the
            # question this column answers is "since when", and a re-tick
            # followed by an un-tick would otherwise read as a fresh decision.
            row.unsubscribed_at = None if wanted else (row.unsubscribed_at or now)
        session.add(row)


def clear_language_choice(sub: NewsletterSubscriber) -> None:
    """Back from a stated language to "never asked". Caller commits.

    ⚠️ **This is the transition models/marketing.py has said was missing since
    MK-2 Teil A** — *"There is deliberately no way back from ('both','manual') to
    ('both','unknown'): whoever has chosen counts as asked. The preference centre
    will need that transition and has to build it."*

    It exists because a wrong entry must be correctable, not because anybody is
    meant to use it often. **It is deliberately NOT offered on the public page**
    (the operator, 2026-08-19): "I want both" and "I have not decided" are the same
    experience for a reader — both get the bilingual mail — and differ only in
    whether we may ask them again. Offering it there would let the survey
    partly un-measure itself, one reader at a time.

    The only caller is `PATCH /marketing/subscribers/{id}` with an explicit
    `{"language": null}`, which used to answer `422 Unknown language: None`.
    """
    sub.language = "both"
    sub.language_source = "unknown"
    sub.updated_at = datetime.utcnow()


async def apply_plan(
    plan,
    tenant_id: int,
    batch_id: str,
    created_by_user_id: Optional[int],
    session: AsyncSession,
) -> None:
    """Write an `ImportPlan`. ONE transaction: every accepted row lands, or none.

    A run that dies at row 50 of 96 would otherwise leave 49 rows that the next
    run skips as "already there", and the difference between the two states is
    invisible from the outside.

    **Moved here from `api/v1/marketing.py` in MK-4-B, and for the reason this
    module's docstring already gives:** it is now the write path of TWO callers,
    the CSV upload and the Brevo pull. Leaving it in the router would have forced
    the pull to either import a private name out of a gated router — which also
    closes a circle, because that router imports the pull for its manual trigger
    — or to grow a second implementation. A second implementation is exactly how
    the guarantee "an import never moves 'unsubscribed' back to 'active'" would
    become true of one path and false of the other, with its own test still
    green.

    **`created_by_user_id` rather than a `User`**, because the second caller has
    no user: a scheduled job is nobody. The column was always nullable and
    deliberately not a foreign key (models/marketing.py:198-200), so "written by
    the job" is expressible as NULL without inventing a system account.

    **The language values are checked here, and a bad one is a 500, not a 422.**
    `marketing_import.py` deliberately imports nothing from `app.*` — that is
    what keeps `build_plan()` pure and makes the dry run structurally unable to
    write — so the module that PRODUCES a language does not know the module that
    defines the permitted ones. The status code says whose fault it is: nothing
    the caller sent can reach this, so an unknown value here is a break between
    parser and value set, i.e. a programming error that has to be loud rather
    than a request that has to be refused.

    ⚠️ `consent_source` is checked the same way SINCE MK-4-B, and that check is
    new rather than moved. Until then `CONSENT_SOURCES` was documentation that
    nothing read, which is the state in which a tuple and its writers drift
    apart without a single test going red — the fault `LANGUAGES` already has a
    guard for.
    """
    from fastapi import HTTPException

    unknown = sorted(
        {p.row.language for p in plan.creates if p.row.language not in LANGUAGES}
    )
    if unknown:
        raise HTTPException(
            500, f"Import produced an unknown language: {', '.join(unknown)}"
        )
    unknown_consent = sorted(
        {
            p.row.consent_source
            for p in plan.creates
            if p.row.consent_source and p.row.consent_source not in CONSENT_SOURCES
        }
    )
    if unknown_consent:
        raise HTTPException(
            500,
            f"Import produced an unknown consent source: {', '.join(unknown_consent)}",
        )

    now = datetime.utcnow()
    # ⚠️ ALL channels since MK-4, not just the default one. the operator decided
    # (2026-08-19) that the existing subscribers go onto both channels: they
    # subscribed to "the newsletter", and it is the newsletter that split, so
    # nobody ends up with less than they asked for. **The same argument applies
    # to everyone arriving AFTER the migration** — the sign-up form on
    # tenant-b.example offers no channel choice either — and applying it only to the
    # backfill would leave two classes of subscriber within an hour of the
    # deploy, for a reason nobody could see from the data. It would also make
    # `apply_channel_choice`'s claim ("after this, every channel carries a row")
    # false for exactly the newest rows.
    channels = await ensure_channels(session, tenant_id)
    try:
        for planned in plan.creates:
            sub = NewsletterSubscriber(
                tenant_id=tenant_id,
                email=normalize_email(planned.row.email),
                first_name=planned.row.first_name,
                language=planned.row.language,
                language_source=planned.row.language_source,
                status=planned.status,
                status_source=planned.status_source,
                status_at=planned.status_at,
                # ADDED_TIME carries its own source so a sign-up is later
                # distinguishable from a confirmed opt-in. A row that states its
                # own source overrides that — today only the Brevo pull does,
                # with 'website_form'.
                consent_source=(
                    planned.row.consent_source
                    or ("brevo_added_time" if planned.row.consent_at else "brevo_import")
                ),
                consent_at=planned.row.consent_at,
                import_batch_id=batch_id,
                imported_at=now,
                created_by_user_id=created_by_user_id,
            )
            session.add(sub)
            await session.flush()
            for channel in channels:
                session.add(
                    NewsletterSubscription(
                        subscriber_id=sub.id,
                        channel_id=channel.id,
                        # Every subscriber gets a row on every channel, blocked
                        # ones as unsubscribed (A.3). "No row" must never have
                        # to be read as either "not subscribed" or "not asked
                        # yet".
                        #
                        # ⚠️ **`channel.is_public` is the second condition since
                        # MK-5**, and it is the one that keeps an import off the
                        # internal test list. Without it a Brevo file of 96
                        # addresses would put all 96 on our rehearsal list, and
                        # the next test send would go to every one of them —
                        # which is the exact opposite of what a test list is for.
                        status=(
                            "subscribed"
                            if planned.status == "active" and channel.is_public
                            else "unsubscribed"
                        ),
                        unsubscribed_at=(
                            None
                            if planned.status == "active" and channel.is_public
                            else now
                        ),
                    )
                )

        for change in plan.status_changes:
            sub = await session.get(NewsletterSubscriber, change.subscriber_id)
            if sub is None:
                continue
            sub.status = change.status
            sub.status_source = "brevo_blocklist"
            sub.status_at = change.status_at or now
            sub.updated_at = now
            session.add(sub)
            await apply_status_to_subscriptions(sub, session)

        await session.commit()
    except Exception:
        await session.rollback()
        raise
