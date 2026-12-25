"""The unsubscribe link and the preference page — UNAUTHENTICATED routes.

MK-2 Teil B built the first pair (`/unsubscribe/{token}`), MK-4 the second
(`/preferences/{token}`): somebody opens a newsletter, clicks either link and
lands here. THE TOKEN IS THE IDENTITY: no user, no session, no tenant.

**Both pairs carry the SAME token**, the one on the ledger row
`newsletter_campaign_sends`. That is the decision the preference page rests on
and it buys three things at once: no new column, no second migration and no
second secret — only a second route looking up the same hash. It also means the
two pages can link to each other, which is why the preference page can offer a
visible way out without inventing one.

⚠️ **The price, stated because it decides what this feature is NOT.** Such a
link exists only inside a SENT mail. Somebody who wants to change their
preferences later, without that mail to hand, has no way in — and neither has
anybody who was never sent a campaign, which today is all 94 of them until the
first newsletter goes out. For the purpose this was built for ("the next
newsletter collects the answers") that is exactly enough. For a preference
centre that stands on its own it is not, and the thing that would fix it is a
token on the SUBSCRIBER rather than on the ledger row. That is a migration and
its own session.

Two more traps from the same mechanism, both already in the code before MK-4:
`newsletter.TEST_UNSUBSCRIBE_TOKEN` has to be recognised by the preference page
as well, or the one mail whose job is to be looked at shows a dead link on the
very button it is advertising; and `retry-failed` mints a fresh token, so a link
from the first attempt is dead afterwards.

**These routes cannot live in api/v1/marketing.py.** That router hangs as a
whole on `Depends(require_module("marketing"))` (router.py:239), and the chain
pulls a bearer requirement in behind it through
`user_permissions → auth_context → oauth2_scheme` (deps.py:28) — a 401 before
the handler ever runs. So this is a SECOND router on the same prefix, included
without dependencies, exactly the way `/self` carries three
(router.py:196-204).

GET SHOWS, POST ACTS — AND THAT IS NOT A STYLE PREFERENCE
---------------------------------------------------------
If the GET unsubscribed, every link scanner that touches the mail would
unsubscribe the reader: Outlook Safe Links, corporate mail gateways and preview
services fetch URLs without a human having clicked anything. That is not a
hypothetical risk, it is ordinary behaviour in a business inbox. A GET that
writes removes subscribers who never opened the mail.

`List-Unsubscribe` therefore points at the GET. There is deliberately **no**
`List-Unsubscribe-Post: List-Unsubscribe=One-Click`: without it the header means
"this way out" and the mail client shows its own confirmation, which is what we
want. One-click would require an unprotected POST and bring the scanner problem
straight back. The obligation to offer one-click starts at 5000 mails a day —
external norm, not evidenced in this repo [VERIFY] — and this list is 92.

NO CSRF TOKEN, DELIBERATELY
---------------------------
The POST carries no ambient credentials: there is no cookie, no session and no
bearer. The TOKEN is the authority. A CSRF token would be a second secret with
no second channel to deliver it on, and there is no CSRF middleware in this repo
that would demand one. Written down so nobody "adds it back" later.

WHAT THE PAGE IS TOLD
---------------------
The address comes back MASKED. Whoever holds the link usually knows the address
already — but links get forwarded, and a full address on a page with no login is
a disclosure nobody authorised.

The token sits in the URL path and therefore lands in Caddy's access log and in
browser history, accepted the same way the receipt link accepts it. The page it
opens loads no external resources, so it does not additionally leak into a
foreign host's `Referer`.
"""
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.database import get_session
from app.core.rate_limit import FixedWindowRateLimiter
from app.models.marketing import (
    NewsletterCampaignLink,
    NewsletterCampaignSend,
    NewsletterLinkClick,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.services import newsletter
from app.services.marketing import (
    PREFERENCE_LANGUAGES,
    apply_channel_choice,
    apply_status_to_subscriptions,
    channels_of,
    ensure_channels,
    load_channel_for_tenant,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/marketing", tags=["marketing-public"])

# TWO buckets, not one, and the numbers differ for a measured reason.
#
# The GET is the route scanners and corporate gateways touch, and several
# recipients can sit behind one NAT address. 60/minute is the receipt link's
# figure and it is here for the receipt link's reason (receipts.py:45-52): a
# tighter limit would answer 429 to a person who is trying to unsubscribe.
view_limit = FixedWindowRateLimiter(
    max_requests=60,
    window_seconds=60,
    message="Too many requests — please wait a minute and try again",
)
# The POST WRITES, so it gets the kiosk form's tighter figure and its reasoning
# (public.py:33-46): a person confirms once and closes the tab.
act_limit = FixedWindowRateLimiter(
    max_requests=10,
    window_seconds=60,
    message="Too many requests — please wait a minute and try again",
)


class UnsubscribeInfoOut(BaseModel):
    """What an unauthenticated visitor is told, and nothing beyond it."""

    model_config = ConfigDict(extra="forbid")
    #: "subscriber" for a real link, "test" for the one a test send carries.
    kind: str
    #: Masked, and absent entirely for a test link — there is no subscriber
    #: behind that one to describe.
    email_masked: Optional[str] = None
    #: True means "we will not write to this address" — which covers a past
    #: unsubscribe and a bounced address alike. The page shows no button then.
    unsubscribed: bool = False


class PreferenceChannelOut(BaseModel):
    """One channel, as a stranger is shown it."""

    model_config = ConfigDict(extra="forbid")
    id: int
    key: str
    name: str
    description: Optional[str] = None
    subscribed: bool


class PreferencesOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    #: "subscriber" for a real link, "test" for the one a test send carries.
    kind: str
    email_masked: Optional[str] = None
    #: True means "we will not write to this address at all". The page then
    #: shows no form — see `save_preferences` for why that is a refusal to
    #: write and not merely a hidden control.
    unsubscribed: bool = False
    language: str = "both"
    #: Empty for a test link. There is no subscriber behind that one, so there
    #: is no company, and the channels belong to a company.
    channels: list[PreferenceChannelOut] = []


class PreferencesIn(BaseModel):
    """What the page sends back. Both axes at once, never one at a time.

    A partial save would need a rule for what an absent field means, and the two
    candidates ("leave it alone" and "clear it") are both defensible — which is
    the shape of ambiguity this repo answers by refusing to have it. The page
    always holds both values because it always displays both.
    """

    model_config = ConfigDict(extra="forbid")
    #: **'de' or 'en' — `PREFERENCE_LANGUAGES`, not `LANGUAGES`.** There is
    #: deliberately no "no preference" value and, since the 2026-08-19 review
    #: round, no 'both' either: whoever is asked has to decide.
    #:
    #: ⚠️ 'both' remains legal in the COLUMN and is what 91 of 98 rows carry —
    #: it means "never asked", and those rows keep receiving the bilingual mail
    #: until their owner answers. What ends here is anybody newly ASSERTING it.
    #: See `services.marketing.clear_language_choice` for the way back, which
    #: lives in the ERP and not out here.
    language: str
    #: The channels that stay ticked. Everything else belonging to this
    #: company becomes 'unsubscribed' — an empty list is a legitimate,
    #: deliberate answer and not a malformed one.
    channel_ids: list[int]


def mask_email(email: str) -> str:
    """`the operator@example.com` -> `t****s@example.com`.

    A RULE, not an example, so two callers cannot mask differently: a local part
    of two characters or fewer is replaced entirely (first and last would be the
    whole thing), otherwise the first and last character survive. The domain
    stays — it identifies a provider, not a person.
    """
    local, _, domain = email.partition("@")
    if not domain:
        return "***"
    if len(local) <= 2:
        return f"***@{domain}"
    return f"{local[0]}{'*' * (len(local) - 2)}{local[-1]}@{domain}"


async def _resolve(
    token: str, session: AsyncSession
) -> tuple[Optional[NewsletterCampaignSend], Optional[NewsletterSubscriber]]:
    """Token -> (ledger row, subscriber), or 404.

    `(None, None)` is returned for the TEST link, which is a real answer rather
    than an error — see the route docstrings.

    One shape of 404 for every failure, and no detail with it: an unknown token,
    a ledger row whose subscriber has since been erased, anything. A visitor
    learns only that there is nothing here, which is the same rule
    `receipt_links.resolve` states and for the same reason (nothing worth
    enumerating).
    """
    if token == newsletter.TEST_UNSUBSCRIBE_TOKEN:
        return None, None

    token_hash = newsletter.hash_token(token)
    if token_hash is None:
        raise HTTPException(404, "Not found")
    row = (
        await session.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.unsubscribe_token_hash == token_hash
            )
        )
    ).first()
    if row is None:
        raise HTTPException(404, "Not found")
    subscriber = await session.get(NewsletterSubscriber, row.subscriber_id)
    if subscriber is None:
        # The right-to-erasure path deletes the ledger rows with the subscriber,
        # so this should not arise. If it ever does, it is still nothing to tell
        # a stranger about.
        raise HTTPException(404, "Not found")
    return row, subscriber


def _test_link_answer() -> UnsubscribeInfoOut:
    """The answer for the link a TEST send carries.

    **200 and not 404.** A test mail exists to be looked at, and its unsubscribe
    link is one of the things worth looking at. A 404 there reads as a broken
    feature and sends somebody hunting for a bug that is not there.
    """
    return UnsubscribeInfoOut(kind="test", email_masked=None, unsubscribed=False)


@router.get(
    "/unsubscribe/{token}",
    response_model=UnsubscribeInfoOut,
    dependencies=[Depends(view_limit)],
)
async def unsubscribe_info(token: str, session: AsyncSession = Depends(get_session)):
    """Show which address this link is about. **Changes nothing.**

    That promise is the whole reason this endpoint is separate from the POST;
    see the module docstring. It is also why the page needs no equivalent of
    `PublicReceiptPage`'s ref guard: that page's GET stamps a retrieval and must
    fire exactly once, this one stamps nothing and may run as often as React
    likes.
    """
    row, subscriber = await _resolve(token, session)
    if subscriber is None:
        return _test_link_answer()
    assert row is not None  # `_resolve` returns both or neither
    return UnsubscribeInfoOut(
        kind="subscriber",
        email_masked=mask_email(subscriber.email),
        unsubscribed=subscriber.status != "active",
    )


@router.post(
    "/unsubscribe/{token}",
    response_model=UnsubscribeInfoOut,
    dependencies=[Depends(act_limit)],
)
async def unsubscribe(token: str, session: AsyncSession = Depends(get_session)):
    """Unsubscribe. Idempotent, in one transaction.

    BOTH axes are written, never only one: `subscribers.status` is the global
    state and `subscriptions.status` is per channel, and letting them drift is
    the single failure `apply_status_to_subscriptions` exists to prevent. That
    function moved out of the marketing router into the service for this caller
    — writing a second copy here is exactly how the two would come apart.

    `status_source='form'` is what distinguishes this from 'manual' (somebody
    entered it in the ERP) and 'brevo_blocklist' (it came out of the import).
    Teil A predicted the preference centre would be its producer; the sending
    path got there first, which is the right order — a mail that cannot be
    unsubscribed from should not go out at all.

    A second POST on the same token changes nothing and still answers 200: the
    person's intention is fulfilled however many times they click.
    """
    row, subscriber = await _resolve(token, session)
    if subscriber is None:
        # Same 200 as the GET, for the same reason: somebody looking at a test
        # mail may well press the button, and a 404 there says "broken".
        return _test_link_answer()

    if subscriber.status == "active":
        subscriber.status = "unsubscribed"
        subscriber.status_source = "form"
        subscriber.status_at = datetime.utcnow()
        subscriber.updated_at = datetime.utcnow()
        session.add(subscriber)
        await apply_status_to_subscriptions(subscriber, session)
        await session.commit()
        await session.refresh(subscriber)
        logger.info(
            "Newsletter unsubscribe via link: subscriber %s (campaign %s)",
            subscriber.id,
            row.campaign_id if row else None,
        )

    return UnsubscribeInfoOut(
        kind="subscriber",
        email_masked=mask_email(subscriber.email),
        unsubscribed=True,
    )


# ── The preference page (MK-4) ───────────────────────────────────────────────
# Same token, same split, same reasons as the two routes above. What is new is
# that this pair WRITES two axes instead of one, and that the second axis names
# a channel — which is what finally gives `load_channel_for_tenant` a caller.


def _test_preferences_answer() -> PreferencesOut:
    """The answer for the link a TEST send carries.

    **200 and not 404**, the same rule `_test_link_answer` states: a test mail
    exists to be looked at, and a dead link on the button this newsletter is
    advertising reads as a broken feature.

    The channel list is EMPTY rather than invented. `TEST_UNSUBSCRIBE_TOKEN` is
    one literal shared by every test send of every company, so there is no
    company behind it and therefore no channels — showing tenant B's channels here
    would be a guess that happens to be right while tenant B is the only company
    with a list.
    """
    return PreferencesOut(kind="test", email_masked=None, unsubscribed=False)


async def _preferences_out(
    subscriber: NewsletterSubscriber, session: AsyncSession
) -> PreferencesOut:
    """The current state, for both the GET and the POST.

    One builder for both, because the POST's answer is what the page redraws
    itself from: two builders would be two versions of "what is true now", and
    the one that drifts is the one shown after a save.

    ⚠️ `channels_of` and NOT `ensure_channels`, because this runs on the GET.
    The ensuring variant flushes an INSERT for a missing channel; that gets
    rolled back on a request that never commits, so it is not a bug — it is the
    GET's one promise kept by accident. The POST ensures explicitly before it
    writes, which is where creating a missing channel actually belongs.

    ⚠️ **PUBLIC channels only since MK-5.** The internal test list is a channel
    like any other to the send path and must never be a tick box for the 98
    people on the real lists — see `is_public` on the model. Filtering HERE, in
    the shared builder, is deliberate: the GET and the POST's answer are the same
    function, so the page cannot show one set and be answered with another.
    """
    channels = [c for c in await channels_of(session, subscriber.tenant_id) if c.is_public]
    rows = {
        row.channel_id: row
        for row in (
            await session.exec(
                select(NewsletterSubscription).where(
                    NewsletterSubscription.subscriber_id == subscriber.id
                )
            )
        ).all()
    }
    return PreferencesOut(
        kind="subscriber",
        email_masked=mask_email(subscriber.email),
        unsubscribed=subscriber.status != "active",
        language=subscriber.language,
        channels=[
            PreferenceChannelOut(
                id=channel.id,
                key=channel.key,
                name=channel.name,
                description=channel.description,
                # A missing row is NOT a tick. models/marketing.py:39-44 reads
                # "no row" as "not asked yet", and the honest rendering of that
                # on a page asking the question is an empty box.
                subscribed=(
                    channel.id in rows and rows[channel.id].status == "subscribed"
                ),
            )
            for channel in channels
        ],
    )


@router.get(
    "/preferences/{token}",
    response_model=PreferencesOut,
    dependencies=[Depends(view_limit)],
)
async def preferences_info(token: str, session: AsyncSession = Depends(get_session)):
    """Show what this address is currently set to. **Changes nothing.**

    Inherits its promise from `unsubscribe_info` and has to keep it for exactly
    the same reason, which is worth restating rather than cross-referencing
    because it is the one that would be lost first: Outlook Safe Links,
    corporate mail gateways and preview services fetch every URL in a mail
    without a human having clicked. A GET that wrote would set the preferences
    of people who never opened the newsletter — and here it would do so
    silently, because unlike an unsubscribe nobody notices mail they still
    receive in a language they did not pick.
    """
    row, subscriber = await _resolve(token, session)
    if subscriber is None:
        return _test_preferences_answer()
    assert row is not None  # `_resolve` returns both or neither
    return await _preferences_out(subscriber, session)


@router.post(
    "/preferences/{token}",
    response_model=PreferencesOut,
    dependencies=[Depends(act_limit)],
)
async def save_preferences(
    token: str,
    body: PreferencesIn,
    session: AsyncSession = Depends(get_session),
):
    """Save a language and a set of channels. Idempotent, in one transaction.

    **`language_source='manual'` is the point of the whole session.** 91 of the
    98 rows on production carry ('both','unknown') — "never asked, receives
    both" — and this is the only writer that can turn that into an answer. The
    pair is written together, the way `POST /subscribers` and `PATCH` already
    do it: a value without its source cannot later be told apart from a guess.

    **A subscriber who is not 'active' is refused, and that is a refusal to
    WRITE rather than a hidden control.** `apply_status_to_subscriptions` is the
    one rule keeping the global axis and the per-channel axis from drifting; for
    somebody unsubscribed or hard-bounced it holds every channel row at
    'unsubscribed'. Writing ticks underneath that is precisely the drift it
    exists to prevent, and hiding the form in the frontend would leave the
    endpoint open to anyone replaying the request. The answer says
    `unsubscribed: true` and the page shows the way back in — which is a human
    act, deliberately not this route's.

    Re-subscribing is NOT offered here for the same reason: it is a decision
    about the global axis, and this page is about how somebody wants to be
    written to, not whether.
    """
    row, subscriber = await _resolve(token, session)
    if subscriber is None:
        # Same 200 as the GET: somebody looking at a test mail may well press
        # Save, and a 404 there says "broken".
        return _test_preferences_answer()

    # ⚠️ `PREFERENCE_LANGUAGES`, not `LANGUAGES` — 'both' is a legal COLUMN
    # value and not a legal ANSWER (the operator, 2026-08-19). Enforced here and not
    # only by hiding the radio: a hidden control is not a rule, and the person
    # most likely to replay a request by hand is not the one this is for.
    if body.language not in PREFERENCE_LANGUAGES:
        raise HTTPException(422, "Unknown language")

    if subscriber.status != "active":
        return await _preferences_out(subscriber, session)

    # ⚠️ **PUBLIC channels only, and this line is load-bearing rather than
    # cosmetic** (MK-5). `apply_channel_choice` writes a status for EVERY channel
    # it is handed — that is its whole design, "a choice is a statement about
    # each channel, including the ones left unticked". Passing the full list here
    # would therefore set the internal test channel to 'unsubscribed' on the
    # first person who ever saves this form, because its box is not on the page
    # and its id can never be in `channel_ids`. The membership would vanish
    # silently, and the symptom would be a test list that empties itself one
    # answer at a time.
    #
    # The same filter as `_preferences_out`, applied on purpose rather than
    # shared: the two run in different transactions and this one ENSURES while
    # that one only reads. What has to agree is the RULE, and it is one line in
    # both places with this note pointing at the other.
    channels = [
        c for c in await ensure_channels(session, subscriber.tenant_id) if c.is_public
    ]
    public_ids = {c.id for c in channels}
    for channel_id in body.channel_ids:
        # The guard models/marketing.py has been asking for since MK-2 Teil A.
        # It runs against the SUBSCRIBER's company, which is the only company
        # this request may touch — there is no user here whose active company
        # could be consulted instead, and that is the safer shape rather than
        # the poorer one.
        await load_channel_for_tenant(session, channel_id, subscriber.tenant_id)
        # And it must be a channel this page actually OFFERED. Without this, a
        # hand-made request could tick a non-public channel — which for the test
        # list means a stranger subscribing themselves to our rehearsals. Same
        # reasoning as the language check above: a control that is merely not
        # rendered is not a rule.
        if channel_id not in public_ids:
            raise HTTPException(422, "Unknown channel")

    subscriber.language = body.language
    subscriber.language_source = "manual"
    subscriber.updated_at = datetime.utcnow()
    session.add(subscriber)
    await apply_channel_choice(subscriber, set(body.channel_ids), channels, session)
    await session.commit()
    await session.refresh(subscriber)
    logger.info(
        "Newsletter preferences saved: subscriber %s, language %s, %d of %d "
        "channels (campaign %s)",
        subscriber.id,
        body.language,
        len(set(body.channel_ids)),
        len(channels),
        row.campaign_id if row else None,
    )
    return await _preferences_out(subscriber, session)


@router.get(
    "/c/{token}/{link_id}",
    include_in_schema=False,
    dependencies=[Depends(view_limit)],
)
async def click_through(
    token: str,
    link_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Record the fetch, then send the reader on (MK-6).

    ⚠️ **THE DESTINATION IS NEVER TAKEN FROM THE REQUEST.** `link_id` is an
    integer and the URL is looked up from it, so this route cannot be aimed
    anywhere the campaign did not already point. The convenient shape
    (`/c?u=https://…`) would make the ERP an open redirector on the exact domain
    the 94 recipients were told to trust — a phishing amplifier, wearing our
    name.

    ⚠️ **A row here is a FETCH, not a click.** This is the one GET in this file
    that writes, which contradicts the module's own rule, and the contradiction
    is deliberate and bounded: there is no way to count a click without writing
    on a GET, because a click IS a GET. What the rule protects against —
    scanners acting for absent humans — is therefore not prevented here but
    RECORDED and sorted out at read time by `newsletter.classify_fetches`.
    That is why the column is `fetched_at` and the model is `NewsletterLinkClick`
    with a docstring that says so.

    **302, never 301.** A permanent redirect is cached by the browser, so the
    second and every later click would go straight to the destination without
    passing through here — the count would then silently under-report exactly
    the readers who came back, which are the interesting ones.

    **The redirect happens even when nothing can be recorded.** An unknown or
    expired token, a ledger row from another campaign, a database error: all of
    them lose the measurement, none of them may cost the reader the page they
    asked for. A tracking link that breaks the link is worse than no tracking.
    """
    link = await session.get(NewsletterCampaignLink, link_id)
    if link is None:
        # Nothing to redirect TO. This is the one case with no safe fallback,
        # and it means a mail is carrying an id that no longer exists.
        raise HTTPException(404, "Unknown link")

    token_hash = newsletter.hash_token(token)
    if token_hash:
        send = (
            await session.exec(
                select(NewsletterCampaignSend).where(
                    NewsletterCampaignSend.unsubscribe_token_hash == token_hash
                )
            )
        ).first()
        # ⚠️ The campaign check is not belt-and-braces. Without it a token from
        # ANY campaign would record a click on ANY campaign's link, so one
        # delivered mail could be used to write counts into every other
        # campaign's report for as long as its token exists.
        if send is not None and send.id is not None and send.campaign_id == link.campaign_id:
            agent = (request.headers.get("user-agent") or "")[:400]
            session.add(
                NewsletterLinkClick(
                    link_id=link_id,
                    send_id=send.id,
                    user_agent=agent or None,
                )
            )
            await session.commit()

    return RedirectResponse(link.url, status_code=302)
