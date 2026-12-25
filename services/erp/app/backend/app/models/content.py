"""The content catalogue — what was published, and what is reusable (SO-1).

Session SO-0 (2026-08-20) measured the ground this stands on. Blog and social
have run for months inside `the bot-telegram-bot.py`, and the measurement said
two things that decide this model:

  * **What is missing is not the posting.** Over 117 days the adapters answered
    200/201 almost without exception. What is missing is everything around them:
    a record of what went out, material that can be found again, and a surface a
    second person can reach. That is what these four tables are.

  * **Eight published posts had already vanished** without anything noticing —
    verified per ID, with a control against the "permission problem" misreading.
    A catalogue that only ever inserts would therefore drift away from reality
    on its own. Hence `content_publications.status` carries `'deleted'` and
    `checked_at`: the pull job records that a post is gone rather than silently
    keeping a row that says otherwise.

FOUR TABLES, AND WHY NOT FEWER
------------------------------
  * **`content_items` is the composed thing** — one social round, one blog post,
    or one piece of raw material. Not one row per channel: a round that went to
    Facebook, Instagram and X is ONE thing the operator made, and a history that
    listed it three times would answer "what went out" with the wrong number.

  * **`content_publications` is one row per channel it actually reached.** The
    channel is a ROW, not a column, for the same reason MK-1 made mailing
    channels rows (`models/marketing.py`): a fourth channel is then an INSERT
    rather than a migration plus every query learning about it. It also carries
    the per-channel TEXT, because the bot genuinely composes different wording
    for X (280 chars) than for Meta, and a catalogue that stored only one text
    would misrepresent what a reader actually saw.

  * **`content_assets` is the bucket** — the operator’s word, from the SO-0 scope sync:
    *"post-speicher / gallerie / bucket (sachen von früher wiederverwenden)"*.
    An asset is its own entity rather than a column on the item, because reuse
    is the entire point: the same photo may appear in a round, a blog post and
    again next year.

  * **`content_item_assets`** carries the order. Instagram carousels and X
    galleries are ordered, and "the first image" is the one that becomes the
    preview.

WHY `content_*` AND NOT `social_*`
----------------------------------
The catalogue holds WordPress posts too (the operator’s answer in the SO-1 scope sync:
all four backfill sources). A table called `social_posts` holding a blog article
is a name that misleads every later reader. The precedent is one file over, in
`core/permissions.py:63-66`: the module key is `marketing` and not `newsletter`
"because the module is meant to grow past the mailing list". Same reasoning,
same choice — name it for what it holds, not for its first surface.

TENANT
------
tenant B only. the operator’s answer in the SO-0 scope sync was "Nein, Social bleibt
tenant B", which removes a whole axis: there is no second brand to keep apart, so
no cross-tenant view has to be designed.

⚠️ **The tables still carry a real `tenant_id` and every query still filters.**
A column that always holds the same value is cheaper than an exception to the
most important rule in this project (CLAUDE.md §4). The restriction lives in
CONSTRUCTION — the importer and every write path take `tenant_id` from
`user.default_tenant_id` — not in a missing column. The day tenant A does get
channels, this model needs no migration.

RIGHTS
------
The module key is `marketing` (the operator’s decision, SO-1 scope sync). ⚠️ **That is
a deliberate coupling with a price, and it is written down here so nobody has to
rediscover it:** `marketing` is one key for the subscriber list AND this
catalogue, and the rights model has two levels, not sub-scopes. Granting someone
the catalogue therefore also grants read access to the newsletter subscribers
and their consent state. The alternative — a twelfth key `social` — was offered
and declined. `PRESET_EXCLUDED` stays as it is: the broad presets still hand out
neither, so the grant remains one deliberate checkbox per person.

THE OTHER HALF: WHAT IS MEANT TO GO OUT (SO-2 Teil A, 2026-08-21)
-----------------------------------------------------------------
SO-1 recorded what went out. SO-2 Teil A adds the state before that, and it does
so INSIDE these tables rather than beside them: `content_items.scheduled_at`
plus `scheduled_by_user_id`, and `planned` in `PUBLICATION_STATUSES`.

The measurement behind it is SO-0's: the bot keeps every draft in process
memory against ~1.5 restarts a day and a 24-hour TTL, so **a draft survives
under 16 hours on average.** What is missing is not composing — it is a place
for a half-finished thought to be tomorrow.

**Why no separate `content_drafts` table.** This one already carries
`status='draft'` as its default and `source='manual'` as a value, `source_key`
is nullable, and `uq_content_item_source` does not block nulls. A draft is the
same thing as an entry, earlier. A second table would have to COPY a row at the
moment of publishing, and from then on there would be two truths about one post.

⚠️ **After that migration every existing row has `scheduled_at IS NULL` and no
publication carries `planned`.** There is no backfill and there should not be:
everything in this catalogue today is the past.

THE STAGE BEFORE THAT: THE INBOX (BLOG-1, 2026-08-27)
-----------------------------------------------------
SO-2 gave the catalogue a way OUT. BLOG-1 gives the raw material a way IN — the
`kind='idea'` rows the bot collects under `~/knowledge/blog-inbox/`. Nine of them
had been sitting in this table unsortable, uneditable and undiscardable, because
every write path was closed to them.

⚠️ **The lock that closed them was `_assert_writable` in `api/v1/content.py`,
and its stated reason does not hold for ideas.** It says an edit "would be
overwritten on the next collection run". Measured in `content_import._write`:
for `kind='idea'` the importer is INSERT-ONLY — `if existing_item is not None:
continue`. It has never rewritten an existing idea and cannot. So the guard was
protecting these rows from nothing while keeping the one screen they exist for
from working. BLOG-1 opens it for ideas ONLY, and the guard still stands
unchanged for everything the importer really does own.

**the operator’s cut (scope sync 2026-08-27):** the ERP row is his working copy and the
`/idea` folder on the box is never touched — it stays the record of what was
captured. Hence ONE text field rather than a separate notes column: corrections,
anecdotes and background are written into `body`, and the original caption
survives in `meta.md` on the box.

Four operations, and three of them are the same mechanism:

  * **edit** — `body`, `title` and `occurred_at` on an idea. `occurred_at` IS
    the ordering (the operator’s choice over a separate rank column): the inbox is a
    timeline and a correction corrects the timeline, rather than adding a second
    sort key that is only sometimes filled.
  * **merge** duplicates → one idea absorbs the others.
  * **collect** several ideas → a new `kind='blog'` draft.
  * **discard** / restore.

Merge and collect differ only in their TARGET, so they are one route
(`POST /content/items/combine`) with one set of tests.

CONSTRAINTS ARE DECLARED TWICE
------------------------------
Here AND in the migration, on purpose: the test database builds its schema from
`SQLModel.metadata.create_all()` rather than through Alembic (same reason as
`user_permission.py:15-18` and `models/marketing.py`). A constraint that lives
only in the migration is enforced in no test at all.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, Column, Index, Text, UniqueConstraint, text
from sqlmodel import Field, SQLModel

#: What a catalogue entry IS. Deliberately not a free string: the reader of a
#: list needs to know whether a row is something that went out or something
#: still lying around, and that distinction drives the whole surface.
#:
#:   social     — one composed round, published to one or more social channels
#:   blog       — one WordPress article, published or still a draft
#:   idea       — raw material collected via the bot's `/idea`, never published
#:                as such; it FEEDS a blog draft. Nine of these existed at SO-1.
#:   newsletter — material pulled together to be mailed rather than posted
#:                (BLOG-4). The same shape as `blog` right up to the moment it
#:                leaves: `combine` builds it the same way, the composer edits it
#:                the same way, and then `POST /items/{id}/campaign` copies it
#:                into `newsletter_campaigns` instead of pushing it to Divi.
#:
#:   reply      — one of our tweets that answers somebody else's (XE-1). Only
#:                the importer writes it, from what X says the tweet IS, never
#:                from what we meant it to be: X refuses programmatic replies,
#:                so every reply here was posted by a person, and the pull is
#:                the first moment the ERP knows it exists.
#:
#: ⚠️ **`newsletter` is a KIND here and a CAMPAIGN there, and the two rows are
#: not the same row.** This one is the workbench: the material, the pictures it
#: came from, the draft the operator edits. The campaign is what marketing sends, with
#: its own company, channel, ledger and consent rules. Making the content item
#: "become" a campaign would have meant one table answering to two modules'
#: permission checks.
#:   interview  — an article written from a recorded interview (INTERVIEW-1).
#:                The same long form as `blog`, and deliberately its own kind:
#:                it leaves through WordPress OR as a magazine export, it carries
#:                a quote check and an approval by the interviewee, and none of
#:                that may be skipped by changing the type selector to "Blog".
#:                Its companion row is `content_interviews`.
ITEM_KINDS: tuple[str, ...] = ("social", "blog", "idea", "newsletter", "reply", "interview")

#: The state of the composed thing, not of any single channel — those have their
#: own status one table over. `partial` is not a nicety: SO-0 measured a round on
#: 2026-06-23 where Facebook timed out while Instagram and X went through, and a
#: catalogue that called that either "published" or "failed" would be lying in
#: one direction or the other.
#:
#: ⚠️ `used` and `discarded` joined in BLOG-1 and they describe MATERIAL, not a
#: composed post — see `INBOX_HANDLED_STATUSES` below for what they mean and
#: `INBOX_KIND` for the one kind they may appear on.
ITEM_STATUSES: tuple[str, ...] = (
    "draft",
    "published",
    "partial",
    "failed",
    "used",
    "discarded",
)

#: The one kind the inbox holds. Raw material from the bot's `/idea` folder is
#: the only thing that gets triaged — everything else in this table either went
#: out or is on its way.
INBOX_KIND = "idea"

#: An idea that has left the inbox. Both mean "do not show me this again", and
#: they are two values rather than one because the difference is the whole
#: answer to "what happened to that photo?": it became an article, or it was
#: judged not worth one.
#:
#:   used      — pulled into a blog draft (or absorbed as a merge duplicate).
#:               `merged_into_item_id` says into WHAT.
#:   discarded — thrown away. `merged_into_item_id` is NULL.
#:
#: ⚠️ **They are states, not deletions, and that is measured rather than
#: cautious.** `services/content_import.read_idea_items` re-reads the `/idea`
#: folder on EVERY collection run, and `_write` recognises an idea by
#: `(tenant_id, kind, source_key)`. A hard-deleted row is not found, so the very
#: next run creates it again — a delete that undoes itself within the hour is
#: worse than no delete at all. Keeping the row (with its `source_key`) is what
#: holds the folder out.
INBOX_HANDLED_STATUSES: tuple[str, ...] = ("used", "discarded")

#: Where the row came from. `import` means the SO-1 backfill reconstructed it
#: from the channel itself, which is the honest label for a row nobody typed:
#: it carries what the API still knows and NOT what the bot knew at the time
#: (the brief, the discarded variants, why it was posted).
#:
#: `meeting` (INTERVIEW-1) is an article created from a recording with "Create
#: article from interview". `source_key` is the recording's `public_id`, so the
#: existing `uq_content_item_source` makes the bridge idempotent: one recording,
#: one article. It is written by a person like `manual` and is just as editable.
ITEM_SOURCES: tuple[str, ...] = ("bot", "manual", "import", "meeting")

#: The sources a person writes, as opposed to the ones an importer owns.
#: `_assert_writable` and the drafts view ask this, not `== "manual"`.
WRITABLE_SOURCES: tuple[str, ...] = ("manual", "meeting")

#: One per surface the catalogue can reach. `website` (the company site; `wordpress`
#: until tenant B-WEB-1) sits in the same list as
#: the social channels on purpose — from the catalogue's point of view a blog
#: article is a publication with an id and a permalink, exactly like a tweet.
#:
#: ⚠️ `magazine` (INTERVIEW-1) is a channel the catalogue RECORDS but nothing
#: can be planned for: the magazine is a Grav site the ERP never writes to. Its
#: one row is written by "Mark as published" with the permalink the operator pastes
#: after uploading the export by hand. Hence two lists: a planned `magazine` row
#: would reach the bot's due list (`list_due_drafts`) as a channel it has no
#: adapter for.
PLANNABLE_CHANNELS: tuple[str, ...] = ("facebook", "instagram", "x", "website")
CHANNELS: tuple[str, ...] = PLANNABLE_CHANNELS + ("magazine",)

#: ⚠️ `deleted` is the whole reason this column is not a boolean. SO-0 found
#: eight published posts that had been removed afterwards, and nothing in any
#: system had noticed. The pull job sets this when a previously seen id stops
#: resolving; `checked_at` says when that was last true, so "we have not looked
#: recently" and "it is still there" stay distinguishable.
#:
#: ⚠️ `draft` joined the list in SO-1-B because it was MISSING and the gap did
#: real damage: SO-1 mapped everything that was not published onto `failed`, so
#: the first production import filed the operator’s unpublished WordPress article as a
#: failed publication. An article nobody has published yet is not a failure, and
#: the difference matters precisely where the catalogue is supposed to help —
#: "did that go out?" must not answer "it broke".
#:
#: ⚠️ `planned` arrived in SO-2 Teil A and says exactly one thing: "this draft
#: is meant for this channel". `external_id`, `permalink` and `published_at`
#: are NULL for such a row, because nothing has happened yet.
#:
#: **It is deliberately NOT called `draft`**, even though that is the word a
#: person would reach for. `draft` already means the WordPress draft state the
#: importer reads back, and two meanings on one value is a trap this table is
#: one step away from anyway. A query asking "what is waiting to go out" would
#: otherwise sweep up every unpublished blog article the operator ever started.
PUBLICATION_STATUSES: tuple[str, ...] = ("published", "draft", "failed", "deleted", "planned")

#: The states that mean a channel was actually REACHED — or attempted, or lost.
#: Everything except `planned`, and written out as a list rather than as that
#: negation on purpose.
#:
#: It exists because `GET /content/items?channel=…` filters through a subquery
#: on this table which, until SO-2 Teil A, had no condition on status at all.
#: The moment `planned` existed, a draft merely *intended* for Facebook started
#: answering the question "what went out on Facebook".
#:
#: ⚠️ **Do not narrow this to `("published",)`.** An item whose only Facebook
#: row is `failed`, `deleted` or a WordPress `draft` would then vanish from the
#: channel filter — a regression on real data that nobody asked for, and
#: `deleted` in particular is load-bearing history (SO-0 found eight posts that
#: had been removed). The list is deckungsgleich with "everything but
#: `planned`" today, and **that is the point**: the next new state has to be
#: added here by somebody who thought about it, instead of slipping through a
#: negation unnoticed.
PUBLICATION_REALIZED_STATUSES: tuple[str, ...] = (
    "published",
    "draft",
    "failed",
    "deleted",
)

#: Videos were not in the original cut. the operator added them in the SO-1 scope sync
#: ("1. und auch videos erlauben, wenn möglich"), and Instagram already holds
#: two from 2025-12 that the backfill will pull in.
ASSET_KINDS: tuple[str, ...] = ("image", "video")

#: How long a hashtag may be. Instagram's own limit is 30 characters and X has
#: no documented one; 100 leaves room without inviting a sentence.
TAG_MAX_LENGTH = 100


class ContentItem(SQLModel, table=True):
    """One composed thing: a social round, a blog article, or raw material."""

    __tablename__ = "content_items"
    __table_args__ = (
        #: Idempotency for every importer. `source_key` is the natural key of the
        #: source system — the `/idea` folder name, the WordPress post id, or the
        #: synthetic round key the social importer derives from shared image
        #: hashes. NULL for anything a human creates in the ERP, and Postgres
        #: treats NULLs as distinct, so the constraint does not block those.
        UniqueConstraint("tenant_id", "kind", "source_key", name="uq_content_item_source"),
        #: The catalogue is read as a timeline far more often than any other way.
        Index("ix_content_item_tenant_occurred", "tenant_id", "occurred_at"),
        #: The DRAFT timeline sorts by plan time. Partial, because the column is
        #: NULL for everything that has ever been in this table and will stay
        #: that way for the overwhelming majority of rows.
        Index(
            "ix_content_item_scheduled",
            "tenant_id",
            "scheduled_at",
            postgresql_where=text("scheduled_at IS NOT NULL"),
        ),
        #: The inbox asks two questions — what is still pending, and what has
        #: been handled — and both go through `(tenant_id, status)` ordered by
        #: `occurred_at`. Partial on `idea`, because the other ~40 rows in this
        #: table never ask it and would only be carried along.
        Index(
            "ix_content_item_inbox",
            "tenant_id",
            "status",
            "occurred_at",
            postgresql_where=text("kind = 'idea'"),
        ),
        #: In the model as well as the migration: the test schema is built
        #: from the models, so a rule only in the migration is never tested.
        CheckConstraint("source_lang IN ('en', 'de')", name="ck_content_items_source_lang"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    kind: str = Field(max_length=16)
    status: str = Field(default="draft", max_length=16)
    source: str = Field(default="import", max_length=16)
    source_key: Optional[str] = Field(default=None, max_length=255)

    #: Blog articles have one, social rounds do not. Nullable rather than an
    #: empty string so "this kind has no title" and "the title is blank" stay
    #: different things.
    title: Optional[str] = Field(default=None, max_length=500)

    #: The base text. For a social round this is the caption the round was built
    #: around; what each channel actually showed lives on its publication row,
    #: because those differ and both are true.
    body: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))

    #: tenant B-WEB-1: what the company site needs beyond the composer's English
    #: article (tenant B-site docs/content-contract.md: both languages are
    #: required, the excerpt is WRITTEN, not cut). Filled by "Translate" in the
    #: website panel and corrected by hand there (the operator, scope sync 2026-11-09:
    #: "Im ERP, editierbar"), kept for the next publish so a correction is never
    #: lost to a re-translation. `site_slug` is the post's address; it is fixed
    #: once the post is live (the contract: never change a published slug).
    site_slug: Optional[str] = Field(default=None, max_length=80)
    title_de: Optional[str] = Field(default=None, max_length=500)
    body_de: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))
    excerpt_en: Optional[str] = Field(default=None, max_length=600)
    excerpt_de: Optional[str] = Field(default=None, max_length=600)

    #: BLOG-STREAMLINE (scope sync 2026-11-19). Which side of a blog article is
    #: the ORIGINAL: 'en' (title/body) or 'de' (title_de/body_de). The other
    #: side is the translation. Since the site lives on GitHub there is no
    #: "English first" constraint any more; the operator writes in either language.
    source_lang: str = Field(
        default="en", max_length=2,
        sa_column_kwargs={"server_default": "en"},
    )
    #: The author's own notes, anecdotes and pulled-in ideas, kept APART from
    #: the article text. "Write" drafts the article from them, "Rewrite" from
    #: them plus the current article; neither touches the notes, so the part
    #: nobody can recreate never sits in the field a draft replaces.
    notes: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))

    #: When this thing happened, in the sense a human means it: published_at for
    #: anything that went out, the capture date for raw material. ONE sortable
    #: column, because a timeline that has to coalesce two nullable dates at
    #: query time is a timeline that will eventually sort wrong.
    occurred_at: datetime = Field(index=True)

    #: When this is meant to go out (SO-2 Teil A). NULL = not scheduled, which
    #: is the ordinary state of a draft rather than an exception.
    #:
    #: ⚠️ **This is naive UTC**, like every datetime in this schema. The column
    #: cannot enforce that — `TIMESTAMP WITHOUT TIME ZONE` accepts whatever it
    #: is handed — so the enforcement lives in the schemas in
    #: `api/v1/content.py`, which strip an incoming offset instead of trusting
    #: it. Without that, a plan for 09:00 SAST is stored as 09:00 and goes out
    #: two hours late, and nothing says so until Teil C exists to send it.
    #:
    #: ⚠️ **`occurred_at` is NOT this**, and the two must not be conflated. That
    #: column means "when it happened" and the timeline sorts on it; a draft
    #: carries its creation time there, because the column is NOT NULL and a
    #: sort key that sometimes means "the future" sorts wrong. Any query that
    #: means "scheduled" asks `scheduled_at IS NOT NULL` — never
    #: `status == 'draft'`, which is the default and catches imported rows.
    scheduled_at: Optional[datetime] = Field(default=None)

    #: Who scheduled it. **Deliberately no foreign key**, the same shape
    #: `deleted_rows` uses: a deleted user must not take the provenance of a
    #: plan with them, and a nulled-out column would answer "nobody scheduled
    #: this" — which is a different and false statement.
    #:
    #: Written on every path that sets or changes `scheduled_at`, and cleared
    #: together with it. A column only two of three writers fill is worse than
    #: one nobody fills, because it looks trustworthy.
    scheduled_by_user_id: Optional[int] = Field(default=None)

    #: Where an idea's content went when it left the inbox (BLOG-1). Set
    #: together with `status='used'`, NULL for `discarded` and for everything
    #: that was never in the inbox.
    #:
    #: **Deliberately no foreign key**, the same shape as
    #: `scheduled_by_user_id`: the target is a row a person may later delete,
    #: and a cascade that took the source idea with it would put the idea back
    #: in front of the importer, which would then recreate it — the exact loop
    #: `INBOX_HANDLED_STATUSES` exists to prevent.
    #:
    #: ⚠️ **SO-2 Teil D refused a provenance column for clones** — *"eine
    #: Herkunftsspalte, die keine Oberfläche liest, ist eine Migration ohne
    #: Leser"* — and that reasoning is why this one has to justify itself. It
    #: does: the inbox's "Show handled" filter renders it as a link to the
    #: article, which is the only way to answer "where did that end up?" once
    #: the tile is gone. A column with a reader is a different object from a
    #: column that merely looks trustworthy.
    merged_into_item_id: Optional[int] = Field(default=None)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class ContentPublication(SQLModel, table=True):
    """One channel an item actually reached, with what that channel showed."""

    __tablename__ = "content_publications"
    __table_args__ = (
        #: The importer's idempotency, and the pull job's lookup key. An external
        #: id is unique within its channel and stays stable, including after the
        #: post is deleted — which is exactly when it is needed.
        UniqueConstraint("channel", "external_id", name="uq_content_publication_external"),
        Index("ix_content_publication_item", "item_id"),
        #: One item has AT MOST ONE planned row per channel (SO-2 Teil A).
        #:
        #: ⚠️ The constraint above does not cover this and cannot: it stands on
        #: `external_id`, a planned row has none, and Postgres holds NULLs to be
        #: distinct — so arbitrarily many identical planned rows fit side by
        #: side. That is a hole rather than a feature, and its cost is paid in
        #: Teil C, where it becomes the same post published twice.
        #:
        #: Partial rather than plain, and the WHERE clause is the whole point:
        #: `(item_id, channel)` unconditionally would forbid a planned row and a
        #: later published row on the same channel, which is precisely the
        #: transition this model is built for.
        #:
        #: The route upserts as well (`api/v1/content.py`). Two mechanisms on
        #: purpose: the index catches the path nobody has thought of yet, the
        #: route's test says why the rule exists.
        Index(
            "uq_content_publication_planned",
            "item_id",
            "channel",
            unique=True,
            postgresql_where=text("status = 'planned'"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: int = Field(foreign_key="content_items.id", index=True)

    channel: str = Field(max_length=16)
    status: str = Field(default="published", max_length=16)

    #: NULL only for a publication that failed before the channel assigned one.
    external_id: Optional[str] = Field(default=None, max_length=128)
    permalink: Optional[str] = Field(default=None, max_length=1000)

    #: What this channel showed. Differs per channel by design — X caps at 280
    #: characters and the bot composes for it separately.
    text: str = Field(default="", sa_column=Column(Text, nullable=False, server_default=""))

    published_at: Optional[datetime] = Field(default=None)

    #: When the pull job last confirmed this publication still exists. NULL means
    #: nobody has looked since it was written.
    checked_at: Optional[datetime] = Field(default=None)

    #: Free text from the channel when something went wrong, kept verbatim. SO-0
    #: measured two shapes worth recognising later: a Facebook `ReadTimeout` and
    #: an X `402 CreditsDepleted`.
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    created_at: datetime = Field(default_factory=datetime.utcnow)


class ContentAsset(SQLModel, table=True):
    """One image or video, stored once and reusable everywhere.

    ⚠️ **These files are mounted publicly**, and that is a deliberate
    classification, not an oversight. `services/uploads.py` states the criterion:
    avatars and product photos are served unauthenticated because a face someone
    chose to show and a bottle of beer are not secrets, while anything carrying
    PII goes behind an authenticated route. Every asset here has *already* been
    published to Instagram, Facebook, X or a public WordPress media library — it
    is public by definition, and 32 of them were literally reachable at
    `tenant-b.example/wp-content/uploads/` before this table existed.
    """

    __tablename__ = "content_assets"
    __table_args__ = (
        #: Deduplication, and the reason reuse works at all: the same photo
        #: pushed to Instagram and to Facebook arrives twice and must become ONE
        #: catalogue entry. It is also the signal the social importer groups
        #: rounds by — two publications sharing an image are the same round.
        UniqueConstraint("tenant_id", "sha256", name="uq_content_asset_sha"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    kind: str = Field(default="image", max_length=8)

    #: A bare filename, never a path — the read side re-applies `Path(...).name`
    #: before joining. The reasoning is copied wholesale from
    #: `services/screenshots.py`: two independent barriers, because a value that
    #: travels through the database must not be able to become `../../etc/passwd`.
    ref: str = Field(max_length=255)
    sha256: str = Field(max_length=64, index=True)

    #: 64-bit difference hash as 16 hex characters — the MOTIF rather than the
    #: bytes. Added in SO-1-B, and the reason is a measurement that contradicted
    #: the original design:
    #:
    #: `sha256` was meant to do the grouping ("two publications sharing an image
    #: are the same round"). That holds for the UPLOAD side — the bot sends
    #: identical bytes to all three channels — and is false for the READ-BACK
    #: side, which is the only side this catalogue ever sees. Each CDN serves its
    #: own derivative: the round of 2026-08-13 came back as 720×960 from
    #: Facebook, 960×1280 from Instagram and 900×1200 from X. Three different
    #: hashes, by construction, for one photo. The first production import
    #: therefore produced 42 entries where ~13 rounds exist, and stored 133 files
    #: for ~48 distinct photos.
    #:
    #: ⚠️ **The threshold is measured, not chosen.** Hamming distances across all
    #: 8 778 pairs of those 133 real images fall in two clumps with an empty gap:
    #: 0–8 (85 pairs, the same photo re-encoded), NOTHING at 9, 10 or 11, then
    #: 12 upwards (different photos). `PHASH_MAX_DISTANCE = 8` sits in that gap.
    #: `test_the_phash_threshold_sits_in_the_measured_gap` freezes it.
    #:
    #: Stored as hex text rather than BIGINT because a 64-bit hash overflows a
    #: signed BIGINT, and a sign flip in a distance comparison is the kind of bug
    #: that only shows up for half the images.
    phash: Optional[str] = Field(default=None, max_length=16, index=True)

    mime: str = Field(max_length=64)
    byte_size: int = Field(default=0)
    width: Optional[int] = Field(default=None)
    height: Optional[int] = Field(default=None)
    #: Videos only. Seconds, rounded — nobody searches a catalogue by frame.
    duration_s: Optional[int] = Field(default=None)

    #: Alt text is imported where the source had it: the bot's `/idea` items
    #: carry one per image in `images.json`, generated by a vision call at
    #: capture time. WordPress carries one too. Neither Meta nor X returns it.
    alt_text: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    ocr_excerpt: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    #: Where the bytes came from, kept so a later cleanup can tell an imported
    #: copy from something uploaded here. ⚠️ The WordPress URLs in particular are
    #: NOT safe to treat as permanent: 32 of them are referenced by live
    #: Instagram posts (Instagram requires public image URLs), which is exactly
    #: why this table holds a copy rather than the address.
    origin: str = Field(default="upload", max_length=16)
    origin_url: Optional[str] = Field(default=None, max_length=1000)

    #: This file's id in the WordPress media library, once a push has put it
    #: there (BLOG-3, migration `a4e2b91c7d38`). NULL means "never sent", which
    #: is the state of nearly every row — the SO-1 backfill pulled these off
    #: Meta and X.
    #:
    #: ⚠️ **Without this the second push re-uploads everything.** WordPress does
    #: not deduplicate; it appends `-1` to the filename. Measured against the
    #: first real article (item 106, 14 pictures) that is a full set of orphans
    #: per round of polishing, and it would also make "the second push updates
    #: the same draft" untrue — the galleries would point at new ids every time.
    #:
    #: One column and not a mapping table because there is exactly ONE site:
    #: `content_wp_url` is a global setting. The day a second one exists, this
    #: becomes a row in a join table; see the migration for why not before.
    wp_media_id: Optional[int] = Field(default=None)

    created_at: datetime = Field(default_factory=datetime.utcnow)


class ContentTag(SQLModel, table=True):
    """The approved hashtags, as a table somebody can edit (SO-2 Teil D).

    WHY A TABLE AND NOT A CONSTANT
    ------------------------------
    Because there would then be FOUR copies of the same list, and three of them
    already exist: `SOCIAL_HASHTAG_WHITELIST` in the bot, the cleaner beside it
    that enforces the list, and the sentence in the composer telling people the
    list does not apply to what they write. A fourth as a frontend constant
    would be the one nobody could change without a deploy — and the request
    that started this ("man soll noch weitere hinzufügen können") is precisely
    a request to change it without a deploy.

    ⚠️ **THE PRICE IS TWO LISTS, AND IT IS PAID DELIBERATELY.** The bot keeps
    `SOCIAL_HASHTAG_WHITELIST` — its own composing path still runs through
    `_social_clean_caption`, and this session does not touch the Telegram way.
    So from now until SO-2 Teil B there are two approved-tag lists that can
    disagree: this one, which the composer offers, and the bot's, which the
    bot's own drafts are filtered against. They start identical (the migration
    seeds from it) and will drift the moment anyone edits this one.

    What makes that survivable rather than a trap is where each one bites: this
    table only ever SUGGESTS (nothing filters a post written in the ERP, see
    `lib/hashtags.ts`), while the bot's list only ever filters posts the bot
    composed. Neither can silently overrule the other. **Teil B is where the
    bot's copy should die** — its LLM path would read this table instead — and
    that is written into the Teil B notes rather than left to be rediscovered.

    ⚠️ **This is not a template mechanism and must not become one.** Teil B
    brings the voice specification as a row in the database; that is a
    different shape (one long text per tenant, versioned, fed into a prompt)
    and squeezing it in beside a controlled vocabulary would give this project
    its third double-build. A tag is a word with a group. That is all.

    NO BACKFILL FOR A SECOND COMPANY
    --------------------------------
    The migration seeds tenant B only, because the list IS tenant B's: `#tenant B`,
    `#ecoresort`, `#luxuryecostay`. tenant A starting with an empty list is
    the correct empty state, not a gap — a holding company that one day gets
    channels needs its own words, not the resort's.
    """

    __tablename__ = "content_tags"
    __table_args__ = (
        #: One tag per company, compared case-insensitively. `#GardenRoute` and
        #: `#gardenroute` are one tag to every channel that reads them, so
        #: `tag_key` is what carries the identity and `tag` only the spelling.
        UniqueConstraint("tenant_id", "tag_key", name="uq_content_tag_key"),
        #: The composer reads the whole list grouped, every time it opens.
        Index("ix_content_tag_tenant_group", "tenant_id", "group_label", "position"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    #: What gets typed into a post, WITHOUT the leading `#`. The hash is
    #: punctuation the channels require, not part of the word, and storing it
    #: would mean stripping it at every comparison.
    tag: str = Field(max_length=TAG_MAX_LENGTH)

    #: `tag` lowercased. Stored rather than computed so the unique constraint
    #: can stand on it — a functional index would live only in the migration,
    #: and the test database is built from this file (see the note at the top).
    tag_key: str = Field(max_length=TAG_MAX_LENGTH, index=True)

    #: "Location", "Setting", "Activity" — the bot's own grouping, kept because
    #: 26 undifferentiated chips are a wall and five labelled runs are a list.
    #: A free string rather than an enum: the groups are editorial, and a new
    #: one should not need a migration.
    group_label: str = Field(default="", max_length=50)

    #: Order within the group. The seed writes the order the bot's list had,
    #: which is roughly most-used first.
    position: int = Field(default=0)

    created_at: datetime = Field(default_factory=datetime.utcnow)


class ContentItemAsset(SQLModel, table=True):
    """Which assets belong to which item, in which order."""

    __tablename__ = "content_item_assets"
    __table_args__ = (
        UniqueConstraint("item_id", "asset_id", name="uq_content_item_asset"),
        Index("ix_content_item_asset_item", "item_id", "position"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    item_id: int = Field(foreign_key="content_items.id", index=True)
    asset_id: int = Field(foreign_key="content_assets.id", index=True)

    #: Carousels and galleries are ordered, and position 0 is the preview.
    position: int = Field(default=0)


#: How long a voice specification may be. ~8,000 characters is roughly 2,000
#: tokens, which leaves the style corpus and the material room inside a 12,000
#: token budget. It is a guard against a paste of an entire book, not an
#: editorial opinion about length.
VOICE_SPEC_MAX_LENGTH = 8_000

#: The publications a voice specification can be for (INTERVIEW-1). Both are
#: tenant B's: the WordPress blog on tenant-b.example and the Grav magazine on
#: guest-site.example.
VOICE_TARGETS: tuple[str, ...] = ("blog", "magazine")


class ContentVoiceSpec(SQLModel, table=True):
    """How this company sounds, as an editable row rather than as code (BLOG-2).

    WHY THIS TABLE EXISTS AT ALL
    ----------------------------
    Until now the calibration lived in `the bot-telegram-bot.py`
    (`_blog_build_prompt`), where it had been tuned over months and where only a
    deploy to the box could change it. SO-2 Teil A named the price of moving the
    composer into the ERP: *"Die Stimm-Spezifikation existiert ab jetzt
    zweimal"*, and said Teil B pays it off by making the spec a row — so the
    bot's copy can die rather than drift.

    ⚠️ **The code therefore holds no default text, on purpose.** A company
    without a row cannot generate, and the button says so. A hardcoded fallback
    would rebuild in one commit exactly the second copy this table exists to
    remove — and it would be the copy nobody edits, because the screen would
    never look broken.

    APPEND-ONLY, AND WHY THAT IS THE CHEAP OPTION
    ---------------------------------------------
    Every save writes a NEW row; the current spec is the highest `version` for
    the company. Nothing is ever updated in place and nothing is deleted, so
    "restore the previous one" is just another append.

    That is less code than a mutable row plus a history table, not more, and it
    matches what the thing actually is: months of calibration where an edit that
    quietly makes the output worse is the realistic failure. The precedent is
    `invoice_revisions` — the same argument, one module over.

    NO SEED FOR A SECOND COMPANY
    ----------------------------
    The migration seeds tenant B only, for the same reason `content_tags` does:
    the voice IS tenant B's. tenant A starting empty is the correct empty
    state, not a gap — a holding company that one day writes articles needs its
    own voice, not the resort's.
    """

    __tablename__ = "content_voice_specs"
    __table_args__ = (
        #: One row per version per company. The constraint is what makes
        #: "highest version wins" safe: without it two concurrent saves both
        #: read version 3 and both write version 4, and the loser's text is
        #: gone with nothing to notice it.
        #:
        #: ⚠️ Per TARGET since INTERVIEW-1: the blog and the magazine number
        #: their versions independently, so "magazine version 1" exists beside
        #: "blog version 7" instead of both fighting over version 8.
        UniqueConstraint(
            "tenant_id", "target", "version", name="uq_content_voice_spec_target_version"
        ),
        #: The read is always "the newest for this company and target".
        Index("ix_content_voice_spec_tenant_target_version", "tenant_id", "target", "version"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)

    #: Which publication this voice is for (INTERVIEW-1). the operator, scope sync
    #: 2026-10-17: the magazine is tenant B's too, *with its own voice* — the blog
    #: is a first-person diary of building a resort, the magazine is a guide in
    #: the second person. One company, two registers, so a discriminator rather
    #: than a second company. Every row from before INTERVIEW-1 is `blog`, and
    #: append-only holds per target exactly as it did per company.
    target: str = Field(default="blog", max_length=16, sa_column_kwargs={"server_default": "blog"})

    #: 1-based and dense per company. Dense rather than a timestamp because a
    #: person refers to "version 3", and because the uniqueness above needs a
    #: value two writers would collide on rather than one they would not.
    version: int = Field(default=1)

    #: The specification itself: who is writing, in what register, with which
    #: rules. Handed to the model as the system prompt, ahead of the invariant
    #: output rules that `services/content_ai.py` owns.
    body: str = Field(sa_column=Column(Text, nullable=False))

    #: What changed, in the author's words. Optional and short — the value of a
    #: version list is being able to tell the versions apart, and a date alone
    #: does not.
    note: str = Field(default="", max_length=200)

    #: **Deliberately no foreign key**, the same shape as
    #: `ContentItem.scheduled_by_user_id`: a deleted user must not take the
    #: provenance of a version with them, and a nulled column would claim
    #: "nobody wrote this".
    created_by_user_id: Optional[int] = Field(default=None)

    created_at: datetime = Field(default_factory=datetime.utcnow)
