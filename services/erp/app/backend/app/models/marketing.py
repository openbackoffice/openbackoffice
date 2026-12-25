"""Newsletter subscribers, their channels and their consent (Session MK-1).

The ERP becomes the place of truth for WHO may be written to and on what basis
(the operator’s decision "Variante B", 2026-08-15). Brevo stays the wire for now;
nothing is decoupled in this session, and nothing here can send.

Three tables rather than columns on `persons`, and each choice has a reason:

  * **A subscriber is its own entity**, linked to a `Person` only optionally.
    The precedent against flooding the CRM is `exclude_tag` in persons.py, which
    exists only because seasonal guests made the contact list unusable. A
    mailing list is the same shape of problem: 96 addresses, most of which
    nobody wants as a contact card.

  * **The channel is a ROW, not a column.** The "private/magazine" split is
    postponed, not rejected (decision 5). As a row, the second channel is an
    INSERT; as a column it would be a migration plus every query that has to
    learn about it.

  * **`newsletter_subscriptions` carries no `tenant_id`.** It hangs on the
    tenant of its subscriber, the same indirect way `kb_links` hangs on its
    target — documented as an exception in DataModels.md.

    ⚠️ CORRECTED IN MK-2 TEIL A. This paragraph used to claim the edge was
    "checked in the handler (`channel.tenant_id == subscriber.tenant_id`, else
    422)". **That check does not exist**, neither literally nor in substance.
    What actually holds the invariant is CONSTRUCTION: at both places a
    subscription is created (marketing.py, POST and `_apply_plan`) the subscriber
    and the channel come from the same local `tenant_id`, taken from
    `user.default_tenant_id`. A mixed edge cannot arise because there is no way
    to pick a channel at all.

    **The check has to be written the day an endpoint lets a channel be chosen**
    — with the second channel ("private/magazine"), which is postponed and not
    rejected. `_check_person` is the pattern to copy: it is the same shape of
    guard on the person edge, and it exists because that edge IS selectable.
    Building the channel check today would give it no caller.

**Two status axes, and neither is redundant.** `subscribers.status` is the
global state of a person ("do not write to them at all"), `subscriptions.status`
is per channel. No subscription row means "not subscribed", never "not asked
yet" — which is why the import writes a row for EVERY subscriber, blocked ones
included with status 'unsubscribed'. The state "no row" does not arise in this
session at all.

Constraints are declared here AND in the migration on purpose: the test DB
builds its schema from `SQLModel.metadata.create_all()`, not through Alembic
(same reason as user_permission.py:15-18). A constraint that lives only in the
migration is not enforced in any test.
"""
from datetime import datetime
from typing import Optional

from sqlalchemy import Column, ForeignKey, Index, Integer, Text, UniqueConstraint
from sqlmodel import Field, SQLModel


class NewsletterChannel(SQLModel, table=True):
    """One mailing channel per company. Today there are three.

    It has no screen in MK-1 (decision 5) and is reached through
    `ensure_default_channel()` in the service, which is a get-or-create so that
    tests and every future environment have one without running the migration.
    """

    __tablename__ = "newsletter_channels"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_newsletter_channel_tenant_key"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    key: str
    name: str
    description: Optional[str] = None
    is_active: bool = Field(default=True)
    #: Whether a STRANGER is offered this channel on the public preference page
    #: (MK-5). False for the internal test list.
    #:
    #: ⚠️ **This is not `is_active` with a nicer name, and collapsing the two
    #: would be the mistake.** `is_active` is about the channel itself — a
    #: retired list nobody sends to any more. This is about who gets ASKED. The
    #: test channel is thoroughly active; it is simply nobody's business but
    #: ours, and offering 98 subscribers a tick box called "Internal test" would
    #: be both confusing and a way for them to opt into our rehearsals.
    #:
    #: ⚠️ It gates the ASKING, deliberately not the sending. A campaign can be
    #: addressed to a non-public channel — that is the entire point of the test
    #: list — and the unsubscribe link in such a mail works exactly as it does
    #: everywhere else. What a non-public channel loses is only its row on
    #: `GET /newsletter/preferences/{token}`.
    is_public: bool = Field(default=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class NewsletterSubscriber(SQLModel, table=True):
    """Someone who may be written to, and the record of why we think so.

    `UNIQUE(tenant_id, email)` is the duplicate protection `persons` does not
    have. It works because every write path normalises through the single
    `normalize_email()` in the service: an import that normalised differently
    from the manual write path would be no protection at all.
    """

    __tablename__ = "newsletter_subscribers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "email", name="uq_newsletter_subscriber_email"),
        Index("ix_newsletter_subscribers_tenant_status", "tenant_id", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    #: Normalised on every write: trimmed and lower-cased.
    email: str
    first_name: Optional[str] = None
    last_name: Optional[str] = None

    #: 'de' | 'en' | 'both'. Language is a field on the SUBSCRIBER, not on the
    #: subscription (decision 3): the real segmentation Brevo shows is language,
    #: and it is a property of the person rather than of a channel. Whoever
    #: wants to split it per channel later moves a column, not a row.
    #:
    #: **'both' is the NORMAL state, not the exception** (the operator’s decision,
    #: 2026-08-16, MK-2 Teil A): a newsletter goes out bilingually in one mail,
    #: and only somebody who states a preference gets a single language. 'de' and
    #: 'en' therefore mean a CHOICE was made; 'both' means either nobody has
    #: chosen yet or somebody chose both, and `language_source` is what tells
    #: those two apart (see there).
    #:
    #: ⚠️ Honest about this default: NO write path in the repo uses it. Both
    #: producers pass `language=` explicitly — `_apply_plan` from the import plan
    #: and `create_subscriber` from the request. It is kept correct so the
    #: definition does not state the opposite of what holds, not because it is
    #: what produces the value.
    language: str = Field(default="both")
    #: 'imported' | 'detected' | 'unknown' | 'manual'.
    #: WHY this exists: Brevo carries TWO language fields, one maintained
    #: (`SPRACHE`) and one guessed (`DETECTED LANGUAGE`). Without the source it
    #: is later impossible to tell which rows need checking by a human.
    #: The default is 'manual' rather than nothing because POST and PATCH write
    #: it; a column without a default would send those endpoints into a 500.
    #:
    #: **Since MK-2 Teil A this column has a SECOND job**, and it is the one that
    #: gets read more often: together with `language='both'` it separates
    #: 'unknown' ("never asked, receives both") from 'manual' ("chose both").
    #: Both receive the same mail; only the second is a person nobody has to ask.
    #: That is why POST no longer writes 'manual' unconditionally — a POST
    #: without a language is not a statement.
    #:
    #: There is deliberately no way back from ('both','manual') to
    #: ('both','unknown'): whoever has chosen counts as asked. The preference
    #: centre will need that transition and has to build it.
    language_source: str = Field(default="manual")

    #: 'active' | 'unsubscribed' | 'bounced'.
    status: str = Field(default="active")
    #: 'brevo_blocklist' | 'manual'. The same rule as language_source on the
    #: second axis: a status without its source cannot be re-examined later.
    #:
    #: ⚠️ CORRECTED IN TEIL B, and the correction is worth keeping. Teil A said
    #: here that `bounced` would have no producer in MK-1, "because Brevo does
    #: not distinguish an unsubscribe from a bounce". That was wrong twice over:
    #: Brevo distinguishes FIVE reasons, and the contact export simply carries
    #: none of them — there is no `GEBLOCKLISTET` column at all. The reasons live
    #: in a SECOND file, the blocklist export, which the import requires. So
    #: `bounced` does have a producer: REASON=hardbounce writes it,
    #: REASON=unsubscribed writes 'unsubscribed', both with
    #: status_source='brevo_blocklist'.
    #: The lesson, since it cost a wrong sentence in a merged docstring: a field
    #: the export does not carry is not the same thing as a distinction the
    #: source system does not make.
    #:
    #: **'form' HAS a producer since MK-2 Teil B**, and it is the unsubscribe
    #: link in a newsletter: `POST /marketing/unsubscribe/{token}` writes
    #: ('unsubscribed', 'form'). It means "the person did this themselves", as
    #: against 'manual' (somebody entered it in the ERP) and 'brevo_blocklist'
    #: (it came out of the import). Teil A predicted the preference centre would
    #: bring it; the sending path got there first, which is the right order —
    #: a mail that cannot be unsubscribed from must not go out at all.
    status_source: Optional[str] = None
    status_at: Optional[datetime] = None

    #: 'brevo_import' | 'brevo_added_time' | 'manual' | 'website_signup'.
    #:
    #: **'website_signup' (NL-WEB-1, 2026-10-14)** is the guest website's
    #: sign-up form, read from mail by `services/newsletter_intake.py`, with the
    #: form's Submitted stamp as `consent_at`. Deliberately its own value and not
    #: the 'website_form' below: that one still names the old Brevo form, and the
    #: three imported rows carrying it must stay distinguishable from these.
    #: 'manual' is written on EVERY hand-entered row since the same session,
    #: with or without a date.
    #:
    #: ⚠️ **'website_form' STILL has no producer after MK-2 Teil B.** That
    #: session built the sending path, not the sign-up form, so the value stays
    #: what it was in MK-1: a name for something nothing writes. Said out loud
    #: because the tempting mistake is now the opposite one — "MK-2 shipped, so
    #: the MK-2 note must be done". It is not. The producer is the sign-up form
    #: on the website (name, e-mail, language), which is still unbuilt.
    #:
    #: `brevo_added_time` is its own value rather than 'brevo_import' because
    #: the DATE it carries is a sign-up date, not a confirmation date (the operator’s
    #: decision, 2026-08-16). The Brevo form was name plus e-mail with no double
    #: opt-in, so `ADDED_TIME` is the closest thing to a consent moment that
    #: exists — but it is not the same fact as a confirmed opt-in, and a later
    #: session must be able to tell the two apart without guessing.
    consent_source: Optional[str] = None
    consent_at: Optional[datetime] = None

    #: Optional and one-directional (decision 4). NO `ondelete`: the properties
    #: family has none either (a1f4b9e02d73), and a single special rule on one
    #: edge would be exactly that, a special rule. `DELETE /persons/{id}` clears
    #: this by hand instead, the way it already clears five other tables.
    person_id: Optional[int] = Field(
        default=None, foreign_key="persons.id", index=True
    )

    #: uuid4 hex per upload, the `bank_transactions_raw` pattern for traceability.
    import_batch_id: Optional[str] = Field(default=None, index=True)
    imported_at: Optional[datetime] = None
    #: Deliberately NOT a foreign key, following `deleted_rows`: a deleted user
    #: must not take the provenance of a row with them. Written by both the
    #: import and POST.
    created_by_user_id: Optional[int] = None

    notes: Optional[str] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class NewsletterSubscription(SQLModel, table=True):
    """The edge subscriber x channel.

    No `tenant_id` on purpose, see the module docstring. The handler checks that
    both ends belong to the same company.
    """

    __tablename__ = "newsletter_subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "subscriber_id", "channel_id", name="uq_newsletter_subscription"
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    subscriber_id: int = Field(foreign_key="newsletter_subscribers.id", index=True)
    channel_id: int = Field(foreign_key="newsletter_channels.id", index=True)
    #: 'subscribed' | 'unsubscribed'
    status: str = Field(default="subscribed")
    subscribed_at: datetime = Field(default_factory=datetime.utcnow)
    unsubscribed_at: Optional[datetime] = None


class NewsletterCampaign(SQLModel, table=True):
    """One mailing: a subject, two bodies, and what became of it (MK-2 Teil B).

    **No `recipient_count`, no `sent_count`, no `failed_count` here.** Every
    figure the screen shows is COUNTED from `newsletter_campaign_sends`. Two
    places holding the same number are two truths, and the second one is always
    the one that is wrong — it drifts the first time a run dies between the send
    and the increment, which is exactly the moment somebody needs the number.

    **The subject is TWO fields since MK-5, and that reverses a decision rather
    than extending one.** Until 2026-09-09 it was one field written bilingually
    ("Taking Stock — Autumn / Herbst"), on the argument that a `both` recipient
    gets a mail with both bodies and therefore wants a subject that says so.
    That argument was sound when it was made and MK-4 undid its premise: the
    preference page offers `de` or `en` and NOT `both`, so every person who
    answers it stops being a `both` recipient. Measured on production on
    2026-09-09, eight people had already answered, and for each of them half of
    the doubled subject line is noise in the one place a mail gets three seconds
    of attention.

    So the rule the old design could not answer now has an answer, and it is the
    same one `body_en`/`body_de` already follow: **the recipient's own language
    decides.** A `both` recipient — still 83 of 98 — gets both, joined by
    `SUBJECT_JOINER`, which is exactly what they have been getting all along.
    Nothing changes for anybody who has not chosen.

    ⚠️ `subject_de` may be empty and `subject_en` in practice may not, because
    `_assert_bodies_cover` refuses a send whose reached languages have no text.
    The renderer falls back to the other language rather than sending a mail
    with no subject at all — a blank subject is worse than the wrong language.
    """

    __tablename__ = "newsletter_campaigns"

    id: Optional[int] = Field(default=None, primary_key=True)
    #: NOT NULL like the whole marketing family — strictly tenant-bound, the
    #: consent given to tenant B is not consent given to tenant A.
    tenant_id: int = Field(foreign_key="tenants.id", index=True)
    channel_id: int = Field(foreign_key="newsletter_channels.id", index=True)

    #: ⚠️ **This column is the RENAMED `subject`, not a new one** (MK-5). The
    #: migration renames rather than adding-and-dropping, so campaign 10's real
    #: subject line survives verbatim instead of being copied into two fields and
    #: then rendered twice.
    subject_en: str
    #: Empty on every campaign that existed before MK-5, and that is correct
    #: rather than missing data: those campaigns had ONE subject, and it is the
    #: one now standing in `subject_en`. Inventing a German half by copying it
    #: would make the joiner print the same sentence twice.
    subject_de: str = Field(default="")
    #: Text, not String: a newsletter body is rich-text HTML from the composer
    #: and runs to kilobytes. `nullable=False` is spelled out because
    #: `Column(Text)` on its own is NULLABLE and would silently widen the
    #: column — the same trap communication_log.py:30-33 records.
    body_en: str = Field(sa_column=Column(Text, nullable=False))
    body_de: str = Field(sa_column=Column(Text, nullable=False))

    #: 'draft' | 'sending' | 'sent' | 'cancelled' | 'failed'.
    #:
    #: A plain `str` with this comment rather than a Postgres enum, for the
    #: reason change_log.py:41-43 gives: "an enum in Postgres needs a migration
    #: to gain a member".
    #:
    #: **Five, and the two that look optional are not.** `'cancelled'` is the
    #: emergency stop: a run takes 16-25 minutes, and a typo in the subject is
    #: noticed at minute three. `'failed'` is a run that delivered NOTHING —
    #: because "no pending row left" would otherwise call a campaign with zero
    #: deliveries 'sent'. That is the state a wrong SMTP password produces.
    #:
    #: ⚠️ There is deliberately no way back to `'draft'`. It is the state BEFORE
    #: the first send and never again: a draft with ledger rows would be a dead
    #: end (retry-failed is barred there, PATCH would edit a body that
    #: `language_at_send` snapshots already point at, and a second POST /send
    #: would collide with the unique constraint). The repair path out of
    #: `'failed'` is `retry-failed`.
    status: str = Field(default="draft")
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    #: tenant B-WEB-1. Set only on a standing campaign (status 'automation'): which
    #: event it answers. Today only 'welcome', the mail a new sign-up on the
    #: company site gets (replaces the Brevo welcome workflow). One per company
    #: and key, enforced by a partial unique index in the migration.
    automation: Optional[str] = Field(default=None, index=True)

    #: Which mailbox this goes (or went) out through. A `mail_accounts.key` —
    #: deliberately no foreign key, because it is a record of WHICH mailbox was
    #: used, and deleting the mailbox must not rewrite history or block the
    #: delete.
    #:
    #: ⚠️ **CHOSEN while a draft, then frozen at `POST /send`** (MK-3). Until
    #: then this said "resolved and frozen at POST /send, never at job time",
    #: which was true when only the send wrote it: the composer held the choice
    #: in local state, so closing the dialog and reopening it lost it. `PATCH`
    #: now writes it too, through the same `_resolve_account` check the send
    #: uses — a draft must never carry a mailbox the send would refuse.
    #:
    #: The second half is unchanged and still the important half: it is resolved
    #: BEFORE the job runs, never at job time. What the job reads is a decision
    #: a person made, not one it makes for itself.
    #:
    #: Cleared when a draft moves to another company, and never copied onto a
    #: clone — in both cases it would name a mailbox that does not belong to the
    #: campaign in front of you.
    sent_from_account_key: Optional[str] = None

    #: Deliberately NOT a foreign key, the `deleted_rows` pattern the subscriber
    #: above follows too: a deleted user must not take the provenance with them.
    created_by_user_id: Optional[int] = None

    #: The `content_items` row this campaign was written from (BLOG-4). NULL for
    #: every campaign somebody typed in the marketing composer, which is all of
    #: them until now.
    #:
    #: ⚠️ **The reference points THIS way for a reason, and the alternative was
    #: actually considered.** The obvious move was a `ContentPublication` row
    #: with `channel='newsletter'`, matching how a WordPress push records itself
    #: — but `models/content.py` says what `CHANNELS` is: *"one per surface the
    #: catalogue can reach"*, and that same tuple feeds `_check_channels`, which
    #: is what the composer offers as PLANNED channels and what
    #: `list_due_drafts` hands the bot. Widening it would have let somebody plan
    #: an item for "newsletter" and the bot would then be asked to post to a
    #: channel it has never heard of. One constant, two jobs, and only one of
    #: them wanted the new member.
    #:
    #: So the campaign remembers where it came from instead, which is also the
    #: honest direction: the campaign is the thing that was created FROM
    #: something. `POST /content/items/{id}/campaign` reads it to answer "this
    #: has already been made into a campaign" rather than quietly writing a
    #: second one.
    #:
    #: No foreign key and no cascade: deleting the material must not delete a
    #: mailing that went to 92 people, and it must not fail either.
    content_item_id: Optional[int] = Field(default=None, index=True)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class NewsletterCampaignSend(SQLModel, table=True):
    """The ledger: one row per (campaign, subscriber). What was actually sent.

    This table is the ONLY record of who received which mailing — the newsletter
    goes out one level below `send_mail()` and therefore writes no `Mail` row
    (see services/newsletter.py for why). Everything about its shape follows from
    that: the address and the language are SNAPSHOTS, because the answer to "what
    did this person get in March" must not change when they edit their
    preferences in April.

    `UNIQUE(campaign_id, subscriber_id)` doubles as the double-send guard, the
    same job it does for `uq_guest_send_booking_touchpoint`
    (guest_message.py:72). It is the second line of defence, not the first —
    `POST /send` refuses outside `'draft'`, and the constraint is what holds if
    that check is ever lost.

    Constraints and indexes are declared HERE as well as in the migration: the
    test database builds its schema from `SQLModel.metadata.create_all()`, so
    anything living only in the migration is enforced in no test at all.
    """

    __tablename__ = "newsletter_campaign_sends"
    __table_args__ = (
        UniqueConstraint(
            "campaign_id", "subscriber_id", name="uq_newsletter_campaign_send"
        ),
        Index(
            "ix_newsletter_campaign_sends_campaign_status",
            "campaign_id",
            "status",
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    campaign_id: int = Field(foreign_key="newsletter_campaigns.id", index=True)
    subscriber_id: int = Field(foreign_key="newsletter_subscribers.id", index=True)

    #: Snapshot of the address at the moment the run was started.
    email: str
    #: Snapshot of 'both' | 'de' | 'en'. It decides which body went out, and it
    #: is stored rather than read back off the subscriber because the subscriber
    #: may since have chosen differently.
    language_at_send: str

    #: 'pending' | 'sending' | 'sent' | 'failed'.
    #:
    #: `'sending'` is committed BEFORE the SMTP handoff and is what makes a
    #: crash survivable: if the process dies between the handoff and the result,
    #: the row stays on `'sending'` and is never picked up again. A doubtful row
    #: a human looks at beats a silent duplicate to a real person.
    status: str = Field(default="pending")
    sent_at: Optional[datetime] = None
    #: The RFC 5322 Message-ID we generated. **No `mail_id`** — the newsletter
    #: bypasses `send_mail()` and creates no Mail row, on purpose (92 recipients
    #: would be 92 shared-inbox rows and 92 CRM links).
    message_id: Optional[str] = None
    error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))

    #: sha256 of the unsubscribe token for this one (campaign, subscriber).
    #:
    #: ⚠️ **NULLABLE, and that is load-bearing rather than lax.** The plaintext
    #: exists for the duration of one function call: it is minted, written into
    #: the mail, and never stored. So it has to be created in the SAME step that
    #: builds the mail — phase 2 of the send loop — and not at `POST /send`,
    #: which may be five minutes and a process restart earlier. A `'pending'`
    #: row has no mail yet and therefore no link for a NOT NULL to guarantee
    #: anything about. Postgres allows any number of NULLs under a unique index,
    #: so the guard against a repeated token is intact.
    unsubscribe_token_hash: Optional[str] = Field(default=None, index=True, unique=True)

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class NewsletterCampaignLink(SQLModel, table=True):
    """One distinct destination URL of one campaign, with an id of its own.

    ⚠️ **This table exists to make an open redirect IMPOSSIBLE, not to save
    space.** The obvious tracking link carries its target in the query string
    (`/click?u=https://…`), and that turns the ERP into a redirector anybody can
    point anywhere — the classic phishing amplifier, on a domain the recipients
    were told to trust. Here the click route accepts only an INTEGER, looks the
    destination up, and can therefore never send anyone somewhere the campaign
    did not already contain.

    Rows are written when a campaign is sent, from the links its own bodies
    carry. `UNIQUE(campaign_id, url)` means the same URL appearing in the German
    and the English body is ONE link with one count, which is what a reader of
    the number expects: "how many people went to the booking page", not "how
    many people went to the booking page in their language".
    """

    __tablename__ = "newsletter_campaign_links"
    __table_args__ = (
        UniqueConstraint("campaign_id", "url", name="uq_newsletter_campaign_link"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    #: ⚠️ ON DELETE CASCADE, and it is not tidiness. `DELETE /campaigns/{id}`
    #: exists (marketing_campaigns.py:912). Without the cascade, deleting a
    #: campaign that had ever been clicked would fail on this constraint and
    #: answer 500 -- found by a TEARDOWN error in the suite, not by review.
    campaign_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("newsletter_campaigns.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    url: str = Field(sa_column=Column(Text, nullable=False))
    created_at: datetime = Field(default_factory=datetime.utcnow)


class NewsletterLinkClick(SQLModel, table=True):
    """One FETCH of a tracking link. Deliberately not called a click.

    ⚠️ **A row here is not proof that a human clicked**, and the name is the
    first line of defence against reading it that way. `newsletter_public.py`
    states the mechanism for the unsubscribe route and it applies unchanged
    here: Outlook Safe Links, corporate mail gateways and preview services fetch
    every URL in a mail without anybody having clicked anything. A click route
    WRITES, so those fetches land in this table.

    the operator chose the honest treatment over the convenient one (2026-09-10): show
    two numbers, all fetches and the subset that looks human.

    ⚠️ **The verdict is NOT a column, on purpose.** Only the raw facts are
    stored — when, from what user agent, on which link, for which ledger row —
    and `classify_fetches()` forms the judgement at read time. Two reasons:
    a stored verdict freezes whichever thresholds were current on the day it was
    written, so tuning them later would silently re-interpret old campaigns; and
    the burst rule (one recipient fetching several DIFFERENT links within
    seconds, which no human does) cannot be evaluated when the first fetch of
    that burst arrives, only once the others have.

    `send_id` rather than a subscriber column: the ledger row already carries
    exactly one (campaign, subscriber) pair, so a second reference would be a
    second thing that can disagree with the first.
    """

    __tablename__ = "newsletter_link_clicks"
    __table_args__ = (
        Index("ix_newsletter_link_clicks_link", "link_id"),
        Index("ix_newsletter_link_clicks_send", "send_id"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    #: Both cascade, for the same reason and by two different routes: deleting a
    #: campaign takes its links AND its ledger rows, and a fetch belongs to both.
    link_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("newsletter_campaign_links.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    send_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("newsletter_campaign_sends.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    fetched_at: datetime = Field(default_factory=datetime.utcnow)
    #: Truncated: a user agent is attacker-controlled free text, and this column
    #: is read back into a report. 400 characters is far past every real one.
    user_agent: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
