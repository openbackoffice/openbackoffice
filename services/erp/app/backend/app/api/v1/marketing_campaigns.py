"""Newsletter campaigns — compose, preview, test, send (Session MK-2, Teil B).

A SECOND router on the `/marketing` prefix, behind the same module gate as
api/v1/marketing.py. Split by size rather than by security, the way
`self_onboarding` sits beside `self_service`: the subscriber CRUD and the
sending path are two different jobs, and keeping the campaign routes together is
what makes their ORDER visible in one screen (see below).

⚠️ ROUTE ORDER: `GET /campaigns/sending-accounts` is declared BEFORE
`GET /campaigns/{campaign_id}`. It is the only literal single-segment sibling of
the dynamic route, and under it `sending-accounts` becomes the id — answered
with a confusing 422 about a campaign of that name.
`test_b17_sending_accounts_route_is_not_shadowed` EXERCISES the resolution
rather than reading the source, following `test_import_route_is_not_shadowed`.

`/campaigns/{id}/test` and `/campaigns/{id}/send` cannot be shadowed by
`GET`/`PATCH /campaigns/{id}` at all — Starlette matches the full path regex,
and `^/marketing/campaigns/([^/]+)$` never matches `/campaigns/5/test`. No test
is written for that, deliberately: one that cannot go red proves nothing.

WHY THE SEND IS A JOB AND NOT A REQUEST
---------------------------------------
92 recipients at ten seconds apart, plus a TLS handshake and login per mail:
16-25 minutes. The frontend's HTTP timeout is 30 SECONDS
(frontend/src/lib/api.ts:36). So `POST /send` freezes the recipient list, writes
the ledger and answers immediately; an APScheduler job does the sending.

A job rather than `asyncio.create_task`, and the reason is restart: this box
shuts down at 23:00 and the evening chain starts at 17:30, so a process ending
mid-run is the ordinary case. A job picks the work up again by itself; a task is
simply gone.
"""
import logging
import smtplib
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, EmailStr
from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.api.v1.deps import (
    Permissions,
    assert_tenant_allowed,
    current_user,
    tenant_scope,
    user_permissions,
)
from app.core.config import settings
from app.core.database import get_session
from app.models.marketing import (
    NewsletterCampaign,
    NewsletterCampaignLink,
    NewsletterCampaignSend,
    NewsletterLinkClick,
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.models.tenant import Tenant
from app.models.user import User
from app.services import newsletter
from app.services.mail_accounts import MailAccount, visible_accounts
from app.services.marketing import (
    ensure_channel,
    ensure_default_channel,
    load_channel_for_tenant,
)
from app.services.placeholders import unknown_used
from app.services import instance_arming

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/marketing", tags=["marketing-campaigns"])


# ── Schemas ──────────────────────────────────────────────────────────────────


class CampaignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: TWO subjects since MK-5 (the operator, 2026-09-09: *"betreff muss auch in beiden
    #: sprachen möglich sein"*). Which one a recipient sees follows the same rule
    #: as the bodies — `newsletter.subject_for` — and a `both` recipient gets
    #: them joined, exactly as they did when this was one hand-joined field.
    subject_en: str
    #: Optional at CREATION, refused at SEND when German is actually reached
    #: (`_assert_subjects_cover`). The same shape `body_de` already has, and for
    #: the same reason: BLOG-4 creates campaigns with an English half only, so an
    #: empty German field is the normal STARTING state rather than a mistake.
    subject_de: str = ""
    body_en: str = ""
    body_de: str = ""


class CampaignUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject_en: Optional[str] = None
    subject_de: Optional[str] = None
    body_en: Optional[str] = None
    body_de: Optional[str] = None
    #: MK-3 6.1. Which mailbox this draft will go out through. Until now the
    #: composer held the choice in local state and only `POST /send` wrote it —
    #: so closing the dialog and reopening it lost the selection.
    sent_from_account_key: Optional[str] = None
    #: MK-3 6.3. Move a DRAFT to another company. Not the same thing as the
    #: rule "the company is never client-chosen" that `CampaignIn` enforces:
    #: creation derives the company from the caller so it cannot be smuggled in,
    #: while this is an explicit, deliberate move of a draft that went to the
    #: wrong place — with the channel and the mailbox dragged along, and the
    #: same company rule applied to the destination.
    tenant_id: Optional[int] = None
    #: MK-4. WHICH list this goes to. `POST /campaigns` still derives the
    #: channel from `ensure_default_channel` — "what to do when nobody chose" —
    #: and this is where somebody chooses. Draft-only like everything else here,
    #: and checked against the campaign's company by `load_channel_for_tenant`:
    #: a channel belongs to a company, and a campaign pointing across would
    #: gather its recipients from two of them.
    channel_id: Optional[int] = None


class CampaignOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    tenant_id: int
    #: Denormalised so the composer can NAME the company. Added after the operator hit
    #: the consequence of it being absent on production (2026-08-17): a campaign
    #: created under the wrong company looks identical to a correct one, right
    #: up to a 422 at the moment of sending. A campaign belongs to a company —
    #: its subscribers, its mailbox and its consent all hang off that one field,
    #: so it has to be visible rather than inferred from a recipient count of 0.
    tenant_display_name: str
    channel_id: int
    #: Denormalised for the same reason `tenant_display_name` is (MK-4). With
    #: two channels the id alone no longer says which list a campaign goes to,
    #: and a magazine draft that looks identical to a personal one is the same
    #: failure as the unnamed company: invisible until the recipient count is
    #: the only clue, and by then it is a number nobody can check.
    channel_key: str
    channel_name: str
    subject_en: str
    subject_de: str
    body_en: str
    body_de: str
    status: str
    started_at: Optional[datetime]
    finished_at: Optional[datetime]
    sent_from_account_key: Optional[str]
    created_at: datetime
    updated_at: datetime
    #: How many subscribers this campaign WOULD reach right now (both axes, see
    #: `_recipients`). Only meaningful while it is a draft; afterwards the
    #: ledger is the truth and `/progress` counts it.
    recipient_estimate: int


class CampaignDetailOut(CampaignOut):
    #: Rendered by the SERVER through the same function the send uses, and shown
    #: in a sandboxed iframe. Never rebuilt in the frontend — that is the
    #: mistake services/email.py:136-141 already paid for once.
    preview_html: str
    #: Which account the preview was rendered for; the footer names it.
    preview_account_key: Optional[str]


class SendingAccountOut(BaseModel):
    """A mailbox this campaign could go out through."""

    model_config = ConfigDict(extra="forbid")
    key: str
    address: str
    display_name: str
    #: True for a mailbox kept out of the Mail module — which is to say, one
    #: that exists to send campaigns. Exposed so the composer can say something
    #: when a dedicated newsletter mailbox is available and a day-to-day one is
    #: selected anyway.
    hidden_in_mail_module: bool


class SendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_key: str


class TestSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_key: str
    #: ⚠️ House rule (CLAUDE.md, FB8): in development, test and acceptance this
    #: is the operator’s real address. Never an invented one — ten hard bounces on the
    #: system mailbox is what that habit already cost.
    to_email: EmailStr


class TestSendOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sent_to: str
    #: Named back so the person checking the mail can tell whether it really
    #: came from the newsletter mailbox rather than the invoice one.
    from_address: str
    from_display_name: str


class ProgressOut(BaseModel):
    """Deliberately SLIM — no `preview_html`.

    The screen polls this every 10 seconds while a run is going. Answering it
    out of `GET /campaigns/{id}` would re-render the mail template 96 times per
    run for nothing.
    """

    model_config = ConfigDict(extra="forbid")
    status: str
    total: int
    pending: int
    sending: int
    sent: int
    failed: int


class RecipientOut(BaseModel):
    """One addressee the campaign would reach if it went out now (MK-3 6.5).

    Deliberately NOT `CampaignSendOut`: that one is the LEDGER — what was
    actually attempted, with a status and an error. This is a forecast, and
    giving the two the same shape would invite reading one as the other.
    """

    model_config = ConfigDict(extra="forbid")
    id: int
    email: str
    first_name: Optional[str]
    last_name: Optional[str]
    language: str


class CampaignSendOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    email: str
    language_at_send: str
    status: str
    sent_at: Optional[datetime]
    error: Optional[str]


# ── Helpers ──────────────────────────────────────────────────────────────────


async def _load(
    campaign_id: int, perms: Permissions, session: AsyncSession
) -> NewsletterCampaign:
    campaign = await session.get(NewsletterCampaign, campaign_id)
    if not campaign:
        raise HTTPException(404, "Not found")
    # 404 rather than 403 for a company the caller may not see — the rule
    # `assert_tenant_allowed` already carries, and its reason (no enumeration
    # oracle).
    assert_tenant_allowed(campaign.tenant_id, perms)
    return campaign


async def _sendable_accounts(
    tenant_id: int, user: User, perms: Permissions, session: AsyncSession
) -> list[MailAccount]:
    """The mailboxes this user may send this campaign through.

    Company mailboxes of the campaign's company that can actually send.
    Personal ones are excluded for the reason
    `get_company_account_for_tenant` gives: a mailing must never go out of
    somebody's private address just because it sits on the same company.

    ⚠️ `smtp_configured` is the WHOLE check. It already folds
    `credentials_readable` into itself (mail_accounts.py:88-92), so writing the
    or-clause out again would create two conditions that look like they mean
    different things — and one day would.

    ⚠️ **THE ORDER IS PART OF THE ANSWER, and getting it wrong sent a mail from
    the wrong address** (the operator, 2026-08-18). This list used to come back in
    `mail_accounts.id` order, and the composer seeds its picker from the first
    entry when a draft has no mailbox yet. For tenant B that is
    `someone@example.com` (id 2) rather than `someone@example.com` (id 4) — so
    the default sender of a newsletter was the address the invoices go out on,
    and the choice was then frozen onto the draft by `PATCH` without anybody
    having chosen anything.

    A mailbox flagged `hidden_in_mail_module` is kept out of everyday mail
    BECAUSE it exists to send campaigns — that is the whole argument of the
    column (models/mail_account.py). So for this list it is the intended one and
    sorts first. Ties keep the id order, so nothing else moves.

    This is a default, not a rule: every mailbox of the company stays selectable,
    because a company without a dedicated newsletter mailbox still has to be able
    to send one.
    """
    accounts = [
        a
        for a in await visible_accounts(session, user, perms)
        if a.tenant_id == tenant_id and not a.is_personal and a.smtp_configured
    ]
    return sorted(accounts, key=lambda a: not a.hidden_in_mail_module)


async def _tenant_label(tenant_id: int, session: AsyncSession) -> str:
    """The company's display name, for messages a person reads."""
    tenant = await session.get(Tenant, tenant_id)
    return tenant.display_name if tenant else f"company {tenant_id}"


async def _resolve_account(
    account_key: str,
    tenant_id: int,
    user: User,
    perms: Permissions,
    session: AsyncSession,
) -> MailAccount:
    """The chosen mailbox, or a 422 BEFORE anything is written.

    ⚠️ Never `get_company_account_for_tenant`: that returns the first account by
    id, so an outage on `info@tenant B` would silently hand the newsletter the
    invoice mailbox — and the reverse would be just as wrong. The key is
    explicit, chosen by a human from `/campaigns/sending-accounts`.

    A 422 here rather than a failure in the job: a job that cannot find a
    mailbox would otherwise mark 92 ledger rows 'failed', which is a statement
    about delivery that nobody made.
    """
    account = next(
        (
            a
            for a in await _sendable_accounts(tenant_id, user, perms, session)
            if a.key == account_key
        ),
        None,
    )
    if account is None:
        # Name the COMPANY, never an API path. The old wording ("pick one from
        # GET /marketing/campaigns/sending-accounts") reached a person on
        # production and told them nothing they could act on — the actual
        # situation was a campaign belonging to a different company than the one
        # they had switched to.
        label = await _tenant_label(tenant_id, session)
        raise HTTPException(
            422,
            f"This campaign belongs to {label}, and that mailbox is not one of "
            f"{label}'s. A newsletter goes out through its own company's mailbox.",
        )
    return account


async def _recipients(
    tenant_id: int, channel_id: int, session: AsyncSession
) -> list[NewsletterSubscriber]:
    """Who a campaign on this (company, channel) goes to. **BOTH status axes.**

    ⚠️ Takes the two ids rather than a campaign since MK-3, so the SAME function
    answers three questions that must never disagree: the estimate on the
    composer, the frozen list at `POST /send`, and whether a company may have a
    campaign at all (`_assert_company_can_campaign`). A second implementation of
    "who counts" is a second answer, and the day they differ the screen promises
    a number the send does not keep.

    `subscribers.status` is the global state ("do not write to them at all"),
    `subscriptions.status` is per channel — models/marketing.py:39-44 holds them
    apart deliberately, and `apply_status_to_subscriptions` exists because they
    must move together.

    Filtering on only the first is the expensive mistake of this session: on
    2026-08-16 the real list was 96 subscribers = 92 active + 3 bounced + 1
    unsubscribed. Writing to three hard-bounced addresses costs sender
    reputation on the mailbox the invoices also go out on.
    `test_b15_recipients_need_both_axes` is what makes that a red test.
    """
    subscribed_ids = (
        await session.exec(
            select(NewsletterSubscription.subscriber_id).where(
                NewsletterSubscription.channel_id == channel_id,
                NewsletterSubscription.status == "subscribed",
            )
        )
    ).all()
    if not subscribed_ids:
        return []
    return list(
        (
            await session.exec(
                select(NewsletterSubscriber)
                .where(
                    NewsletterSubscriber.tenant_id == tenant_id,
                    NewsletterSubscriber.status == "active",
                    NewsletterSubscriber.id.in_(subscribed_ids),  # type: ignore[attr-defined]
                )
                .order_by(NewsletterSubscriber.id)
            )
        ).all()
    )


async def _assert_company_can_campaign(
    tenant_id: int, user: User, perms: Permissions, session: AsyncSession
) -> None:
    """A company needs a list AND a mailbox before it can have a campaign.

    **Generic on purpose, not "tenant B hard-coded"** (the operator, 2026-08-17). The
    hard-coded form would be right today and, on the day tenant A gets a
    list, a migration plus a hunt for every place that assumed it.

    The occasion is measured rather than imagined: on 2026-08-17 the operator created
    a campaign under tenant A, switched to tenant B, was offered
    `someone@example.com` and got a 422. The campaign would have reached
    nobody in any case — tenant A has no subscribers at all.

    ⚠️ **BOTH conditions, and the second one is deliberate rather than
    incidental.** A company with a list but no sending mailbox produces a
    campaign that cannot leave the building: `POST /send` refuses it at
    `_resolve_account`. Refusing at creation costs a person one step; refusing
    at the end costs them a written newsletter and the search for why.

    The message names the COMPANY and says what to do about it, following the
    correction `_resolve_account` already records: a message naming an API path
    reached a real person on production and told them nothing they could act on.
    """
    label = await _tenant_label(tenant_id, session)
    channel = await ensure_default_channel(session, tenant_id)
    if not await _recipients(tenant_id, channel.id, session):
        raise HTTPException(
            422,
            f"{label} has no subscribers. Switch the active company first, then "
            "create the campaign: a campaign belongs to one company and reaches "
            "only that company's list.",
        )
    if not await _sendable_accounts(tenant_id, user, perms, session):
        raise HTTPException(
            422,
            f"{label} has no mailbox that can send. Set one up in Company "
            "Settings, Integrations, before writing a campaign that would have "
            "no way out.",
        )


async def _counts(campaign_id: int, session: AsyncSession) -> dict[str, int]:
    """Ledger figures, COUNTED. There is no denormalised column to read: two
    places holding one number is two truths, and the second one drifts."""
    rows = (
        await session.exec(
            select(NewsletterCampaignSend.status).where(
                NewsletterCampaignSend.campaign_id == campaign_id
            )
        )
    ).all()
    counts = {"pending": 0, "sending": 0, "sent": 0, "failed": 0}
    for status in rows:
        counts[status] = counts.get(status, 0) + 1
    counts["total"] = len(rows)
    return counts


def _refuse_bulk_send_in_development() -> None:
    """No bulk send from a development container. **Measured, not precautionary.**

    On 2026-08-17 the dev database held the SAME 96 real subscribers as
    production (the import was replayed there), and the dev container carries
    REAL SMTP credentials for `someone@example.com` — the mailbox the invoices
    go out on. Its scheduler runs. So one click on "Send to 92" in the dev
    frontend would have put a newsletter in 92 real inboxes, from the invoice
    address, irreversibly.

    This is the mirror image of the hazard CLAUDE.md's standing rule was written
    for after ten hard bounces: that rule stops a test action reaching an
    INVENTED address, and this one stops a test action reaching 92 REAL ones.

    **The test send stays open**, deliberately: it goes to exactly one address a
    person typed, which is the safe way to look at a newsletter and the reason
    Block 8 exists. What is closed is the only path that writes to a list.

    The price, stated rather than hidden: the full run can no longer be
    exercised by clicking in dev. It is covered by the suite (T-B3, T-B5, T-B11,
    T-B12 all drive real runs) and by staging, which has its own database.
    """
    if settings.environment == "development":
        raise HTTPException(
            409,
            "Bulk sending is disabled in development: this database holds the "
            "real subscriber list and this container has real SMTP credentials. "
            "Use the test send, or do it on staging.",
        )


def _validate_placeholders(
    subject_en: str, subject_de: str, body_en: str, body_de: str
) -> None:
    """Unknown placeholders are a 422 AT SAVE TIME, never a discovery at send
    time. Same shape as the invitation template's check
    (api/v1/settings.py:376-391): a typo must not reach 92 recipients.

    ⚠️ **All FOUR fields since MK-5.** The German subject is as capable of
    carrying `{{firstname}}` as any other, and a field left out of this check is
    a field where a typo survives to the send — which for a subject line means it
    survives into the one part of the mail every recipient reads.
    """
    unknown = unknown_used(
        (subject_en, subject_de, body_en, body_de), newsletter.KNOWN_PLACEHOLDERS
    )
    if unknown:
        raise HTTPException(
            422,
            f"Unknown placeholders: {', '.join(unknown)}. "
            f"Available: {', '.join('{{' + p + '}}' for p in newsletter.KNOWN_PLACEHOLDERS)}",
        )


def _assert_bodies_cover(
    campaign: NewsletterCampaign, recipients: list[NewsletterSubscriber]
) -> None:
    """Every language this run will actually render must have a body (BLOG-4).

    ⚠️ **This gap was real and it could reach a reader.** `CampaignIn` defaults
    both bodies to `""`, `PATCH` accepts an empty one, and nothing between here
    and the SMTP handoff looked: `render_html` shows the English half when the
    recipient is `en` or `both` and the German half when they are `de` or
    `both`, with a visible divider and the word "Deutsch" between them. An empty
    `body_de` therefore does not send "the English version" — it sends the
    masthead, the subject as a heading, a horizontal rule, the label "Deutsch",
    and nothing underneath.

    Nobody had hit it because a person writing a campaign by hand writes both
    boxes. BLOG-4 changes that arithmetic: a campaign generated from material
    starts with `body_de = ""` by decision (the operator, 2026-08-29: *"Nur EN
    generieren, DE schreibst du"*), so the empty half is now the STARTING state
    of every generated campaign rather than an unusual one.

    ⚠️ **`both` counts for both**, which is the part worth stating because it is
    where "English-only newsletter" quietly fails: such a recipient renders the
    German block too, so an English-only body is not a smaller mail for them,
    it is a broken one.

    Checked at `POST /send` against the FROZEN recipient list rather than at
    save time, because that is the moment the question has an answer: which
    languages this actually reaches depends on who is subscribed right now, and
    a company whose whole list reads English has no missing German body.

    ⚠️ Deliberately NOT applied to `POST /test`. A test send goes to one address
    the sender typed, renders as `both`, and showing the gap is the useful
    answer there — that is how somebody SEES that the German half is empty
    before the real run refuses it.
    """
    def count(*languages: str) -> int:
        return sum(1 for r in recipients if r.language in languages)

    missing: list[str] = []
    for label, body, reached in (
        ("English", campaign.body_en, count("en", "both")),
        ("German", campaign.body_de, count("de", "both")),
    ):
        if reached and not body.strip():
            missing.append(
                f"{label} ({reached} recipient{'s' if reached != 1 else ''})"
            )
    if missing:
        raise HTTPException(
            422,
            "This campaign has no text in a language it would go out in: "
            + ", ".join(missing)
            + ". Those recipients would receive an empty mail. "
            "Write the missing version, or narrow the list.",
        )


def _assert_subjects_cover(
    campaign: NewsletterCampaign, recipients: list[NewsletterSubscriber]
) -> None:
    """The subject twin of `_assert_bodies_cover` (MK-5).

    ⚠️ **A SEPARATE function rather than four rows in the existing one, and the
    difference is the message.** A missing body and a missing subject are
    different failures with different repairs, and reporting them in one
    sentence ("no text in a language it would go out in: German") would name the
    body when the body is fine. Two functions, two sentences, each naming what is
    actually empty.

    ⚠️ **It is deliberately WEAKER than the body check, and that is the whole
    design of `subject_for`.** A missing German subject does not produce a
    broken mail — the renderer falls back to the English one, so the recipient
    gets a subject line in the wrong language rather than none. So this refuses
    only the case where BOTH halves are empty, which is the one that actually
    puts "(no subject)" in somebody's inbox.

    The alternative — refusing whenever the reached language has no subject of
    its own — was rejected on a measured case: campaign 10 exists on production
    with `subject_de = ''` after the rename, and the whole point of `retry-failed`
    is that an old campaign can be sent again. A guard that turns yesterday's
    valid campaign into an unsendable one is a guard that punishes the migration.

    Same timing as its twin: at `POST /send`, against the FROZEN list, and
    deliberately NOT on `POST /test` — a test send should SHOW the gap.
    """
    if not recipients:
        return
    if (campaign.subject_en or "").strip() or (campaign.subject_de or "").strip():
        return
    raise HTTPException(
        422,
        "This campaign has no subject in either language. Every recipient would "
        "get a mail with an empty subject line. Write at least one.",
    )


async def _out(
    campaign: NewsletterCampaign, session: AsyncSession
) -> CampaignOut:
    channel = await session.get(NewsletterChannel, campaign.channel_id)
    return CampaignOut(
        id=campaign.id,
        tenant_id=campaign.tenant_id,
        tenant_display_name=await _tenant_label(campaign.tenant_id, session),
        channel_id=campaign.channel_id,
        # A campaign cannot exist without a channel — `channel_id` is NOT NULL
        # and every writer resolves it through `ensure_channel`. The fallback is
        # here so a broken row renders as a visibly odd name instead of a 500 on
        # the list screen, which is where somebody would be looking for it.
        channel_key=channel.key if channel else "?",
        channel_name=channel.name if channel else "Unknown channel",
        subject_en=campaign.subject_en,
        subject_de=campaign.subject_de,
        body_en=campaign.body_en,
        body_de=campaign.body_de,
        status=campaign.status,
        started_at=campaign.started_at,
        finished_at=campaign.finished_at,
        sent_from_account_key=campaign.sent_from_account_key,
        created_at=campaign.created_at,
        updated_at=campaign.updated_at,
        recipient_estimate=len(
            await _recipients(campaign.tenant_id, campaign.channel_id, session)
        ),
    )


# ── Routes ───────────────────────────────────────────────────────────────────


@router.get("/campaigns", response_model=list[CampaignOut])
async def list_campaigns(
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    campaigns = (
        await session.exec(
            select(NewsletterCampaign)
            .where(tenant_scope(NewsletterCampaign, perms))
            .order_by(NewsletterCampaign.id.desc())  # type: ignore[attr-defined]
        )
    ).all()
    return [await _out(c, session) for c in campaigns]


# ⚠️ LITERAL BEFORE DYNAMIC. This must stay above `GET /campaigns/{campaign_id}`.
@router.get("/campaigns/sending-accounts", response_model=list[SendingAccountOut])
async def list_sending_accounts(
    campaign: Optional[int] = Query(
        default=None,
        description="Scope the list to this campaign's company. The composer "
        "always passes it; without it the answer is the active company's.",
    ),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The mailboxes a campaign could go out through.

    ⚠️ **The `campaign` parameter is what keeps this list HONEST, and it exists
    because its absence produced a real failure on production (2026-08-17).**

    This used to answer for `user.default_tenant_id` — the ACTIVE company —
    while `POST /send` and `POST /test` resolve against `campaign.tenant_id`,
    the company the campaign belongs to. Those are the same thing right up until
    somebody switches company with a campaign already open, and then the
    dropdown offers a mailbox the send path refuses with a 422. the operator hit
    exactly that: a campaign created under tenant A, the company switched to
    tenant B, `someone@example.com` offered and then rejected.

    A list that offers what the next call rejects is worse than a short list.
    The rule now: **whatever this returns for a campaign, `POST /send` accepts.**
    `test_the_sender_list_and_the_send_path_agree` is the gate.

    ⚠️ Its own endpoint rather than reusing `GET /mail/accounts`, which hangs on
    the MAIL module (router.py:216). A user holding `marketing` but not `mail`
    gets a 403 there — and would then have a composer with an empty sender list
    and no way to find out why.
    """
    if campaign is not None:
        # The campaign's company, not the active one. `_load` also carries the
        # 404-instead-of-403 rule for a company the caller may not see.
        tenant_id = (await _load(campaign, perms, session)).tenant_id
    else:
        tenant_id = user.default_tenant_id
        if tenant_id is None:
            raise HTTPException(422, "No active company selected")
        assert_tenant_allowed(tenant_id, perms)
    return [
        SendingAccountOut(
            key=a.key,
            address=a.address,
            display_name=a.display_name,
            hidden_in_mail_module=a.hidden_in_mail_module,
        )
        for a in await _sendable_accounts(tenant_id, user, perms, session)
    ]


@router.post("/campaigns", response_model=CampaignOut, status_code=201)
async def create_campaign(
    body: CampaignIn,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Start a draft.

    The company comes from the caller (`default_tenant_id`) and the channel from
    `ensure_default_channel`, neither from the body — the same rule the
    subscriber POST states, and for the same reason: an implied company on a
    table that decides who gets written to is the thing that goes wrong quietly.

    ⚠️ Refuses outright for a company with no list or no sending mailbox; see
    `_assert_company_can_campaign` for the measured occasion. The check runs
    AFTER the placeholder validation, so a typo is still reported as a typo
    rather than hidden behind a company complaint.
    """
    tenant_id = user.default_tenant_id
    if tenant_id is None:
        raise HTTPException(422, "No active company selected")
    assert_tenant_allowed(tenant_id, perms)
    _validate_placeholders(
        body.subject_en, body.subject_de, body.body_en, body.body_de
    )
    await _assert_company_can_campaign(tenant_id, user, perms, session)

    channel = await ensure_default_channel(session, tenant_id)
    campaign = NewsletterCampaign(
        tenant_id=tenant_id,
        channel_id=channel.id,
        subject_en=body.subject_en,
        subject_de=body.subject_de,
        body_en=body.body_en,
        body_de=body.body_de,
        status="draft",
        created_by_user_id=user.id,
    )
    session.add(campaign)
    await session.commit()
    await session.refresh(campaign)
    return await _out(campaign, session)


@router.get("/campaigns/{campaign_id}", response_model=CampaignDetailOut)
async def get_campaign(
    campaign_id: int,
    account: Optional[str] = Query(
        default=None,
        description="Render the preview for this mailbox; defaults to the one "
        "already chosen, else the first that can send.",
    ),
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """One campaign, with the preview rendered SERVER-SIDE.

    The preview goes through `newsletter.render_html`, which is the same
    function `build_message` uses — so the language switch, the shell and the
    footer cannot disagree with what actually goes out. The frontend shows it in
    an iframe with `sandbox=""`, not `dangerouslySetInnerHTML`: the mail carries
    its own `<style>` block, and those rules would otherwise leak into the whole
    app (the InvitationEmailSection.tsx:191-200 pattern).

    The sender name is part of the footer, so the preview names WHICH mailbox it
    was rendered for. Without that the preview and the sent mail would differ in
    the one line that says who wrote to you.
    """
    campaign = await _load(campaign_id, perms, session)
    accounts = await _sendable_accounts(campaign.tenant_id, user, perms, session)
    chosen = next(
        (a for a in accounts if a.key == (account or campaign.sent_from_account_key)),
        None,
    ) or (accounts[0] if accounts else None)

    base = await _out(campaign, session)
    return CampaignDetailOut(
        **base.model_dump(),
        # No mailbox configured yet is not an error here — the composer still
        # has to render, and `POST /send` is what refuses. The footer names the
        # COMPANY either way (MK-3), so it does not depend on a mailbox at all;
        # only the "or simply reply" route does, and it is omitted without one.
        preview_html=newsletter.preview_html(
            campaign,
            await newsletter.company_for(session, campaign.tenant_id),
            newsletter.reply_route(chosen) if chosen else None,
        ),
        preview_account_key=chosen.key if chosen else None,
    )


@router.patch("/campaigns/{campaign_id}", response_model=CampaignOut)
async def update_campaign(
    campaign_id: int,
    body: CampaignUpdate,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Edit a draft. **Only a draft** — 409 otherwise.

    Once a run has started, ledger rows carry `language_at_send` snapshots that
    point at these bodies. Editing them afterwards would rewrite what a recipient
    was told they received.

    Four things beyond the bodies, all draft-only:

    **`channel_id`** (MK-4) is WHICH list this goes to, and it is the reason
    `load_channel_for_tenant` exists at all — before this, no endpoint let a
    channel be chosen, so the "both ends of a subscription share a company"
    invariant held by construction. Changing it moves the recipient set
    wholesale, which is the intended effect and is why the composer shows the
    estimate next to the picker.


    **`sent_from_account_key`** is now chosen here rather than discovered at
    `POST /send`. It runs through `_resolve_account`, the SAME check the send
    does — not a second, laxer one. A draft carrying a mailbox the send would
    reject is the failure of PR #140 rebuilt one level down.

    **`tenant_id`** moves a draft to another company, and it drags two things
    with it because leaving either behind is a real fault:

      * the CHANNEL is re-resolved for the destination. A channel belongs to a
        company, so a draft still pointing at the old one would have a
        recipient set spread across two companies.
      * `sent_from_account_key` is CLEARED. The old company's mailbox must not
        survive the move — `POST /send` would refuse it, and until then the
        composer would show a sender that cannot send.

    The destination also has to pass `_assert_company_can_campaign`. Without
    that this route would be the way around the rule `POST /campaigns` enforces:
    create under a company that qualifies, then move the draft somewhere that
    does not.
    """
    campaign = await _load(campaign_id, perms, session)
    if campaign.status not in ("draft", "automation"):
        raise HTTPException(
            409,
            f"This campaign is '{campaign.status}' and can no longer be edited. "
            "Its ledger records what was actually sent.",
        )
    data = body.model_dump(exclude_unset=True)
    # tenant B-WEB-1: the welcome mail (status 'automation') is edited like a
    # draft, but it answers sign-ups of ONE list of ONE company: moving it would
    # make it greet people on a list they never joined.
    if campaign.status == "automation" and (
        ("tenant_id" in data and data["tenant_id"] != campaign.tenant_id)
        or ("channel_id" in data and data["channel_id"] != campaign.channel_id)
    ):
        raise HTTPException(409, "The welcome mail stays with its own company and list.")
    _validate_placeholders(
        data.get("subject_en", campaign.subject_en),
        data.get("subject_de", campaign.subject_de),
        data.get("body_en", campaign.body_en),
        data.get("body_de", campaign.body_de),
    )

    # The company move goes FIRST: a mailbox named in the same request belongs
    # to the destination, so resolving it against the old company would reject a
    # correct pairing (and accept a wrong one).
    if data.get("tenant_id") is not None and data["tenant_id"] != campaign.tenant_id:
        destination = data["tenant_id"]
        assert_tenant_allowed(destination, perms)
        await _assert_company_can_campaign(destination, user, perms, session)
        # ⚠️ THE KEY TRAVELS, NOT THE DEFAULT (MK-4). This used to read
        # `ensure_default_channel(session, destination)`, which was right while
        # `default` was the only channel there was. With two, the obvious line
        # is the wrong one and it fails silently in the harmful direction: a
        # magazine draft moved between companies would come out pointing at the
        # personal list, and the only visible symptom is a recipient count that
        # went UP.
        current = await session.get(NewsletterChannel, campaign.channel_id)
        campaign.tenant_id = destination
        campaign.channel_id = (
            await ensure_channel(session, destination, current.key)
            if current
            else await ensure_default_channel(session, destination)
        ).id
        campaign.sent_from_account_key = None

    if data.get("channel_id") is not None:
        # After the company move on purpose: a channel named in the same request
        # belongs to the DESTINATION, so resolving it against the old company
        # would reject a correct pairing — the same ordering argument the
        # mailbox below is written for.
        campaign.channel_id = (
            await load_channel_for_tenant(
                session, data["channel_id"], campaign.tenant_id
            )
        ).id

    if data.get("sent_from_account_key") is not None:
        account = await _resolve_account(
            data["sent_from_account_key"], campaign.tenant_id, user, perms, session
        )
        campaign.sent_from_account_key = account.key

    for field in ("subject_en", "subject_de", "body_en", "body_de"):
        if field in data and data[field] is not None:
            setattr(campaign, field, data[field])
    campaign.updated_at = datetime.utcnow()
    session.add(campaign)
    await session.commit()
    await session.refresh(campaign)
    return await _out(campaign, session)


@router.delete("/campaigns/{campaign_id}", status_code=204)
async def delete_campaign(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Delete a draft. **Only a draft** — 409 otherwise.

    A campaign that went out is the only record of what 92 people received; the
    newsletter writes no `Mail` rows, so there is no second copy anywhere.

    ⚠️ Honest about the statement below: a draft NEVER has ledger rows — they
    are created by `POST /send`, and 'draft' is the state before the first send
    and never again. **So `sa_delete` here never actually deletes anything
    today.** It stands as the bolt for the day deleting after a send becomes
    allowed, and it is NOT a tested path. Written down so nobody reads it as
    covered.

    The statement form rather than per-row `session.delete()` is the same
    correction api/v1/marketing.py:607-611 records: the two models carry no ORM
    relationship, so the unit of work is free to emit the parent delete first,
    and it did — caught as a ForeignKeyViolationError.
    """
    campaign = await _load(campaign_id, perms, session)
    if campaign.status != "draft":
        raise HTTPException(
            409,
            f"This campaign is '{campaign.status}'. A campaign that has been "
            "sent is the only record of who received it.",
        )
    await session.exec(
        sa_delete(NewsletterCampaignSend).where(
            NewsletterCampaignSend.campaign_id == campaign.id
        )
    )
    await session.delete(campaign)
    await session.commit()
    return None


@router.post("/campaigns/{campaign_id}/clone", response_model=CampaignOut, status_code=201)
async def clone_campaign(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Copy a campaign into a fresh draft. **Works on a SENT one too** — that is
    the whole point ("last month's newsletter as a starting point").

    Carried over: `tenant_id`, `channel_id`, both subjects, both bodies.

    Reset, and each one for its own reason:

      * `status='draft'` — a clone is a new piece of writing.
      * `started_at` / `finished_at` — NULL. It has no run behind it.
      * `sent_from_account_key` — NULL. Nothing has gone out of any mailbox.
      * **no ledger rows at all.** A clone has never written to anybody, and a
        copied ledger would claim it had.

    ⚠️ Neither subject gets an automatic "Copy of". Since MK-5 the two languages
    are separate fields, so a prefix would have to be written twice and in two
    languages — and an English "Copy of" in front of a German subject is exactly
    the kind of detail that makes it into 92 inboxes. The clone opens for
    editing; whoever wants it renamed renames it.

    ⚠️ Field-by-field rather than `model_copy`: a copy would carry `id`,
    `status`, both timestamps and the account key with it, and the ledger would
    then be attached to a campaign that never ran. Named because T-C8 exists to
    catch precisely that shortcut.

    The company rule applies here as well. A clone is a new campaign, and the
    rule that a company needs a list and a mailbox does not become optional
    because the text came from somewhere else. In practice the source campaign's
    company almost always still qualifies — but "almost always" is the state a
    check is for.
    """
    source = await _load(campaign_id, perms, session)
    await _assert_company_can_campaign(source.tenant_id, user, perms, session)
    clone = NewsletterCampaign(
        tenant_id=source.tenant_id,
        channel_id=source.channel_id,
        subject_en=source.subject_en,
        subject_de=source.subject_de,
        body_en=source.body_en,
        body_de=source.body_de,
        status="draft",
        created_by_user_id=user.id,
    )
    session.add(clone)
    await session.commit()
    await session.refresh(clone)
    logger.info(
        "Newsletter campaign %s cloned from %s by user %s",
        clone.id, source.id, user.id,
    )
    return await _out(clone, session)


@router.get("/campaigns/{campaign_id}/recipients", response_model=list[RecipientOut])
async def campaign_recipients(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Who this campaign WOULD reach right now. Read-only (the operator, 2026-08-17).

    Show, do not touch: no de-selecting and no saved selection. A per-campaign
    exception list would be a second definition of "who gets written to" beside
    the two status axes, and the two would part company.

    ⚠️ **This is the DRAFT question, not the ledger question.** It answers the
    same `_recipients` the estimate and `POST /send` use, so it is a live
    reading that changes when somebody unsubscribes. Once a run has started,
    `GET /sends` is the truth — that one records what was actually attempted,
    with the address as it stood at the time. Reading this one for a sent
    campaign would quietly answer a different question than the one asked.
    """
    campaign = await _load(campaign_id, perms, session)
    return [
        RecipientOut(
            id=s.id,
            email=s.email,
            first_name=s.first_name,
            last_name=s.last_name,
            language=s.language,
        )
        for s in await _recipients(campaign.tenant_id, campaign.channel_id, session)
    ]


@router.get("/campaigns/{campaign_id}/progress", response_model=ProgressOut)
async def campaign_progress(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The counters, and nothing else. Polled every 10 s while sending."""
    campaign = await _load(campaign_id, perms, session)
    counts = await _counts(campaign.id, session)
    return ProgressOut(status=campaign.status, **counts)


@router.get("/campaigns/{campaign_id}/sends", response_model=list[CampaignSendOut])
async def campaign_sends(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The ledger. Loaded once, never polled — it is the only place that says
    who got what, and it does not change fast enough to watch."""
    campaign = await _load(campaign_id, perms, session)
    rows = (
        await session.exec(
            select(NewsletterCampaignSend)
            .where(NewsletterCampaignSend.campaign_id == campaign.id)
            .order_by(NewsletterCampaignSend.id)
        )
    ).all()
    return [
        CampaignSendOut(
            id=r.id,
            email=r.email,
            language_at_send=r.language_at_send,
            status=r.status,
            sent_at=r.sent_at,
            error=r.error,
        )
        for r in rows
    ]


@router.post(
    "/campaigns/{campaign_id}/test", response_model=TestSendOut,
    dependencies=[Depends(instance_arming.require_request("mail"))],
)
async def test_send(
    campaign_id: int,
    body: TestSendRequest,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Send exactly ONE mail, synchronously, to a chosen address.

    Through the SAME `build_message` the real run uses — not a second rendering
    that could drift. Recipient scalars are `language_at_send='both'` (the
    inspection is worth nothing if it shows one language), an empty first name,
    and `unsubscribe_token=None`, which makes the shell render the test link.

    **It writes NO ledger row.** The ledger means "this campaign went to this
    subscriber"; a test mail to an arbitrary address is not that. The
    alternative — a ledger row with a status of its own — was rejected because
    it dilutes what the ledger means, and the reason is recorded here so nobody
    reopens it in six weeks without knowing it was closed.

    It also leaves the campaign's status alone and works on a draft, which is
    its whole purpose.

    ⚠️ The account key comes in the BODY, exactly like `POST /send` — not "the
    same account the campaign used", because a draft's
    `sent_from_account_key` is NULL. The answer names the resolved address so
    the person reading the mail can confirm it came from the newsletter mailbox
    and not the invoice one.
    """
    campaign = await _load(campaign_id, perms, session)
    account = await _resolve_account(
        body.account_key, campaign.tenant_id, user, perms, session
    )
    recipient = newsletter.Recipient(
        email=str(body.to_email), first_name="", language_at_send="both"
    )
    msg, _ = newsletter.build_message(
        campaign,
        recipient,
        account,
        None,
        await newsletter.company_for(session, campaign.tenant_id),
    )
    try:
        await newsletter.deliver(account, msg)
    except (smtplib.SMTPException, OSError) as exc:
        # ⚠️ Exactly these two, never a bare `except Exception`. `AssertionError`
        # is what the autouse test fixture raises to stop the suite opening a
        # real SMTP connection; catching everything here would turn it into a
        # tidy 502 and leave T-B16 green while guarding nothing. Narrow, so it
        # passes straight through.
        logger.warning("Newsletter test send failed: %s", exc)
        raise HTTPException(502, f"The mail server refused it: {exc}")
    return TestSendOut(
        sent_to=str(body.to_email),
        from_address=account.address,
        from_display_name=account.display_name,
    )


@router.post("/campaigns/{campaign_id}/send", response_model=ProgressOut)
async def start_send(
    campaign_id: int,
    body: SendRequest,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Freeze the recipient list, write the ledger, hand over to the job.

    ⚠️ **Only in 'draft' — 409 otherwise.** The button is a button: a double
    click and a page reload are the normal case, not the exception. Without this
    check the second call writes 92 more ledger rows, or dies on an
    IntegrityError with a 500. `UNIQUE(campaign_id, subscriber_id)` is the
    SECOND line here, not the first, and T-B3 exercises both.

    `unsubscribe_token_hash` stays NULL on every row. The token is minted in
    phase 2, in the same step that builds the mail — minted here it would be
    unrecoverable by the time it is needed, and the mails would carry no link.
    """
    campaign = await _load(campaign_id, perms, session)
    if campaign.status != "draft":
        raise HTTPException(
            409,
            f"This campaign is already '{campaign.status}'. Use retry-failed to "
            "re-send the failures of a finished run.",
        )
    _refuse_bulk_send_in_development()
    account = await _resolve_account(
        body.account_key, campaign.tenant_id, user, perms, session
    )
    recipients = await _recipients(campaign.tenant_id, campaign.channel_id, session)
    if not recipients:
        # Said here rather than letting the job settle it as 'failed': a
        # campaign with nobody to write to is a mistake in the making, not a
        # delivery failure, and 'failed' would be a claim about a send that
        # never happened.
        raise HTTPException(
            422,
            "Nobody would receive this: the company has no active subscriber "
            "subscribed to this channel.",
        )
    # After the recipient list, because the question "which languages does this
    # run render" has no answer before it. Before the ledger, because a refusal
    # must leave no rows behind.
    _assert_bodies_cover(campaign, recipients)
    _assert_subjects_cover(campaign, recipients)

    now = datetime.utcnow()
    for sub in recipients:
        session.add(
            NewsletterCampaignSend(
                campaign_id=campaign.id,
                subscriber_id=sub.id,
                email=sub.email,
                language_at_send=sub.language,
                status="pending",
            )
        )
    campaign.status = "sending"
    campaign.started_at = now
    campaign.finished_at = None
    campaign.sent_from_account_key = account.key
    campaign.updated_at = now
    session.add(campaign)
    await session.commit()

    logger.info(
        "Newsletter campaign %s queued for %s recipients via %s",
        campaign.id, len(recipients), account.key,
    )
    counts = await _counts(campaign.id, session)
    return ProgressOut(status=campaign.status, **counts)


@router.post("/campaigns/{campaign_id}/cancel", response_model=ProgressOut)
async def cancel_send(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """The emergency stop. Only while 'sending'.

    A run takes 16-25 minutes and a typo in the subject is noticed at minute
    three. Twenty minutes with no way to stop would be the real fault of this
    session.

    'pending' rows become 'failed' with a plain reason. `'sending'` and `'sent'`
    are left alone: they are out of the door or in doubt, and rewriting either
    would be a claim nobody can support.

    ⚠️ A row that is INSIDE the SMTP handoff when this lands gets finished
    normally — the job is blocked in `_deliver`, and its step 4 then writes
    'sent' AFTER `finished_at`, into an already-cancelled campaign. That is
    correct: the mail is out, and a ledger that hid it would be a lie. `/sends`
    shows it and the screen says it was still in flight. Left as it is on
    purpose, so nobody "fixes" it.

    The job re-reads the campaign status before EVERY recipient (step 0), not
    once on entry — otherwise a cancel at minute three would run on for another
    seventeen.
    """
    campaign = await _load(campaign_id, perms, session)
    if campaign.status != "sending":
        raise HTTPException(
            409, f"This campaign is '{campaign.status}', there is nothing to stop."
        )
    now = datetime.utcnow()
    rows = (
        await session.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign.id,
                NewsletterCampaignSend.status == "pending",
            )
        )
    ).all()
    for row in rows:
        row.status = "failed"
        row.error = "cancelled by user"
        row.updated_at = now
        session.add(row)
    campaign.status = "cancelled"
    campaign.finished_at = now
    campaign.updated_at = now
    session.add(campaign)
    await session.commit()

    logger.info("Newsletter campaign %s cancelled, %s pending rows stopped",
                campaign.id, len(rows))
    counts = await _counts(campaign.id, session)
    return ProgressOut(status=campaign.status, **counts)


@router.post("/campaigns/{campaign_id}/retry-failed", response_model=ProgressOut)
async def retry_failed(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """Re-queue the failures of a finished run.

    Resets ONLY 'failed' rows, and clears their `unsubscribe_token_hash` so the
    second attempt mints a fresh one (the first plaintext is gone — it was never
    stored).

    Never 'sending' (that is the doubtful case a human decides about) and never
    'sent' (that would be a duplicate to a real person). No NEW ledger rows are
    created, so `UNIQUE(campaign_id, subscriber_id)` stays intact.

    ⚠️ **409 while a run is in progress, even a run of a DIFFERENT campaign.**
    The lock is module-global, and that is right — there is one sending channel.
    But without this sentence somebody will look for the problem on the wrong
    campaign. It is also load-bearing: without it, `cancel` sets rows to
    'failed', `retry-failed` sets them back to 'pending' and the campaign back
    to 'sending', and the still-running tick sees 'sending' at its step-0 check
    and carries on with its FROZEN list. The cancel would have been no cancel.
    """
    campaign = await _load(campaign_id, perms, session)
    if campaign.status not in ("sent", "cancelled", "failed"):
        raise HTTPException(
            409,
            f"This campaign is '{campaign.status}'. Retrying is for a run that "
            "has finished.",
        )
    if newsletter.send_lock.locked():
        raise HTTPException(
            409,
            "A newsletter run is in progress — possibly for a different "
            "campaign, since there is only one sending channel. Try again when "
            "it has finished.",
        )
    rows = (
        await session.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign.id,
                NewsletterCampaignSend.status == "failed",
            )
        )
    ).all()
    if not rows:
        raise HTTPException(422, "This campaign has no failed recipients.")

    now = datetime.utcnow()
    for row in rows:
        row.status = "pending"
        row.error = None
        row.unsubscribe_token_hash = None
        row.updated_at = now
        session.add(row)
    campaign.status = "sending"
    campaign.finished_at = None
    campaign.updated_at = now
    session.add(campaign)
    await session.commit()

    logger.info("Newsletter campaign %s re-queued %s failed rows", campaign.id, len(rows))
    counts = await _counts(campaign.id, session)
    return ProgressOut(status=campaign.status, **counts)


class LinkClicksOut(BaseModel):
    """One destination, with both numbers beside each other."""

    model_config = ConfigDict(extra="forbid")
    url: str
    fetches: int
    people: int
    human_fetches: int
    human_people: int


class CampaignClicksOut(BaseModel):
    """⚠️ **Four numbers, never one**, and the shape is the argument.

    A single "clicks" figure would be read as "people who were interested", and
    it is not: `newsletter_public.py` documents that gateways and preview
    services fetch every URL in a mail. So the API hands back what was measured
    (`fetches`, `people`) AND what survived `newsletter.classify_fetches`
    (`human_*`), and leaves the two visible next to each other.

    **A wide gap between them is itself the finding.** It says this list is being
    read through scanners, which is worth knowing before anybody draws a
    conclusion from the smaller number — and it is exactly the information a
    single filtered figure would throw away.

    `recipients` is here so the numbers have a denominator on the screen rather
    than in somebody's head.
    """

    model_config = ConfigDict(extra="forbid")
    fetches: int
    people: int
    human_fetches: int
    human_people: int
    recipients: int
    links: list[LinkClicksOut]


@router.get("/campaigns/{campaign_id}/clicks", response_model=CampaignClicksOut)
async def campaign_clicks(
    campaign_id: int,
    user: User = Depends(current_user),
    perms: Permissions = Depends(user_permissions),
    session: AsyncSession = Depends(get_session),
):
    """What the tracked links were fetched, and how much of it looks human.

    The send time comes along in the same query because the age rule needs it:
    a fetch is judged against the mail it belongs to, not against the campaign,
    since the send loop throttles and the last recipient can be minutes behind
    the first.
    """
    campaign = await _load(campaign_id, perms, session)

    rows = (
        await session.exec(
            select(
                NewsletterLinkClick.send_id,
                NewsletterLinkClick.link_id,
                NewsletterLinkClick.fetched_at,
                NewsletterLinkClick.user_agent,
                NewsletterCampaignLink.url,
                NewsletterCampaignSend.sent_at,
            )
            .join(
                NewsletterCampaignLink,
                NewsletterCampaignLink.id == NewsletterLinkClick.link_id,  # type: ignore[arg-type]
            )
            .join(
                NewsletterCampaignSend,
                NewsletterCampaignSend.id == NewsletterLinkClick.send_id,  # type: ignore[arg-type]
            )
            .where(NewsletterCampaignLink.campaign_id == campaign.id)
        )
    ).all()

    recipients = len(
        (
            await session.exec(
                select(NewsletterCampaignSend.id).where(
                    NewsletterCampaignSend.campaign_id == campaign.id,
                    NewsletterCampaignSend.status == "sent",
                )
            )
        ).all()
    )

    everything = [
        newsletter.Fetch(
            send_id=send_id,
            link_id=link_id,
            fetched_at=fetched_at,
            user_agent=user_agent,
            sent_at=sent_at,
        )
        for send_id, link_id, fetched_at, user_agent, _url, sent_at in rows
    ]
    url_by_link = {link_id: url for _s, link_id, _f, _a, url, _sa in rows}

    # ⚠️ Per link, the classification runs over that link's OWN fetches only,
    # which is wrong for the burst rule -- a burst is defined across links. So
    # the per-link figures are derived from ONE classification of the whole set,
    # not from a second pass. Classifying per link would report every scanner as
    # human, because a scanner touching four links touches each of them once.
    verdicts = newsletter.classify_fetches(everything)
    per_link: dict[int, list[tuple[newsletter.Fetch, bool]]] = {}
    for fetch, automated in zip(everything, verdicts):
        per_link.setdefault(fetch.link_id, []).append((fetch, automated))

    links = [
        LinkClicksOut(
            url=url_by_link.get(link_id, ""),
            fetches=len(pairs),
            people=len({f.send_id for f, _ in pairs}),
            human_fetches=sum(1 for _, automated in pairs if not automated),
            human_people=len({f.send_id for f, automated in pairs if not automated}),
        )
        for link_id, pairs in sorted(
            per_link.items(), key=lambda kv: -len(kv[1])
        )
    ]

    summary = newsletter.click_summary(everything)
    return CampaignClicksOut(recipients=recipients, links=links, **summary)
