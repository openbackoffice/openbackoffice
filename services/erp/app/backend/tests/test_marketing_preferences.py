"""Session MK-4 — the public preference page, the second channel, the way back.

Eight gates. Three of them guard against a GREEN failure rather than a red one
and are worth naming here:

  T-D1   the GET must not write. It passes trivially if the POST is broken too,
         which is why it asserts the subscriber's state directly rather than
         reading it back off the endpoint.
  T-D6   the company move must carry the channel KEY across, not fall back to
         `default`. The naive implementation passes every other test in this
         file: the campaign still has a valid channel, of the right company,
         with a plausible recipient count. What it lost is WHICH list — and the
         count goes UP, so the symptom looks like good news.
  T-D9   the suite must be unable to WRITE to Brevo. The dev container has
         carried a valid contact key since 2026-08-19, so this door has real
         records behind it.

Fern42 throughout, because that is whose list this is. Umber Works appears only
as the wrong company, which is the one thing it is needed for here.
"""
from datetime import datetime
from typing import Optional

import pytest
from httpx import AsyncClient
from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.marketing import (
    NewsletterCampaign,
    NewsletterCampaignSend,
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.services import newsletter
from app.services.marketing import (
    DEFAULT_CHANNEL_KEY,
    MAGAZINE_CHANNEL_KEY,
    TEST_CHANNEL_KEY,
    TEST_CHANNEL_NAME,
    channels_of,
    ensure_channel,
    ensure_channels,
)
from tests.conftest import auth_headers


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the test's own event loop (test_marketing pattern)."""
    async with session_factory() as s:
        yield s


@pytest.fixture
async def clean_list(db: AsyncSession, tenants):
    """Empty both companies' mailing lists around each test.

    `_recipients` answers with EVERY active subscriber of a company, so a row
    another test left behind joins the next campaign and turns a counted
    assertion into an unpredictable one. Cleared BEFORE as well as after, so a
    failing test leaves its rows to be looked at.
    """
    umber, fern42 = tenants
    for tenant in (umber, fern42):
        await _wipe(db, tenant.id)
    yield umber, fern42
    for tenant in (umber, fern42):
        await _wipe(db, tenant.id)


@pytest.fixture
async def umber_account(session_factory, tenants):
    """A sendable company mailbox for UMBER WORKS. Yields its key.

    conftest's `sending_account` builds one for Fern42 only, which is right for
    every other file — Fern42 is whose newsletter this is. T-D6 needs a second
    company that can legally hold a campaign, because
    `_assert_company_can_campaign` demands BOTH a list and a mailbox at the
    destination, and refusing the move for a missing mailbox would make the test
    pass without ever exercising the channel mapping it exists to check.

    Same shape as the conftest fixture, including the really-encrypted password:
    an empty one fails `smtp_configured`, an undecryptable one fails
    `credentials_readable`, and both end in the same 422 through different
    checks.
    """
    from app.core.secrets import encrypt_secret
    from app.models.mail_account import MailAccountConfig
    from app.services import mail_accounts as registry

    umber, _ = tenants
    async with session_factory() as s:
        key = await registry.generate_key(
            s, scope="company", tenant=umber, owner_user_id=None
        )
        config = MailAccountConfig(
            key=key,
            scope="company",
            tenant_id=umber.id,
            address="newsletter@umber.test",
            display_name="Umber Newsletter",
            smtp_host="smtp.umber.test",
            smtp_port=465,
            smtp_user="newsletter@umber.test",
            smtp_password_enc=encrypt_secret("s3cret"),
            active=True,
        )
        s.add(config)
        await s.commit()
        config_id = config.id
    try:
        yield key
    finally:
        async with session_factory() as s:
            row = await s.get(MailAccountConfig, config_id)
            if row is not None:
                await s.delete(row)
                await s.commit()


async def _wipe(db: AsyncSession, tenant_id: int) -> None:
    campaign_ids = (
        await db.exec(
            select(NewsletterCampaign.id).where(
                NewsletterCampaign.tenant_id == tenant_id
            )
        )
    ).all()
    if campaign_ids:
        await db.exec(
            sa_delete(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id.in_(campaign_ids)  # type: ignore[attr-defined]
            )
        )
        await db.exec(
            sa_delete(NewsletterCampaign).where(
                NewsletterCampaign.id.in_(campaign_ids)  # type: ignore[attr-defined]
            )
        )
    sub_ids = (
        await db.exec(
            select(NewsletterSubscriber.id).where(
                NewsletterSubscriber.tenant_id == tenant_id
            )
        )
    ).all()
    if sub_ids:
        await db.exec(
            sa_delete(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id.in_(sub_ids)  # type: ignore[attr-defined]
            )
        )
        await db.exec(
            sa_delete(NewsletterSubscriber).where(
                NewsletterSubscriber.id.in_(sub_ids)  # type: ignore[attr-defined]
            )
        )
    await db.commit()


async def _subscriber(
    db: AsyncSession,
    tenant_id: int,
    email: str,
    *,
    language: str = "both",
    language_source: str = "unknown",
    status: str = "active",
    consent_at: Optional[datetime] = None,
    channels: tuple[str, ...] = (DEFAULT_CHANNEL_KEY, MAGAZINE_CHANNEL_KEY),
) -> NewsletterSubscriber:
    """A subscriber with a row on every channel named, and none on the others.

    The default is BOTH channels, which is the state the MK-4 migration leaves
    production in (the operator, 2026-08-19: everybody who never chose gets both,
    because they subscribed to "the newsletter" and it is the newsletter that
    split).

    ⚠️ `consent_at` matters only to the pull tests, and it cost this file a
    false red before it was a parameter. `build_plan` compares THREE fields —
    first_name, language and consent_at — so a subscriber with no consent date
    is reported as differing from a Brevo contact that has a `createdAt`, and
    the report says `differing_not_changed: 1` for a reason that has nothing to
    do with the language. A test measuring the language round trip has to pin
    the other two, or it measures whichever of the three happens to move.
    """
    sub = NewsletterSubscriber(
        tenant_id=tenant_id,
        email=email,
        language=language,
        language_source=language_source,
        status=status,
        consent_at=consent_at,
    )
    db.add(sub)
    await db.flush()
    for key in channels:
        channel = await ensure_channel(db, tenant_id, key)
        db.add(
            NewsletterSubscription(subscriber_id=sub.id, channel_id=channel.id)
        )
    await db.commit()
    await db.refresh(sub)
    return sub


async def _token_for(db: AsyncSession, sub: NewsletterSubscriber) -> str:
    """A real ledger token for this subscriber.

    Minted the way the send loop mints it — plaintext returned, only the hash
    stored — because that IS the mechanism the preference page rests on. A test
    fixture that stored the plaintext would be testing a different design.
    """
    channel = await ensure_channel(db, sub.tenant_id, DEFAULT_CHANNEL_KEY)
    campaign = NewsletterCampaign(
        tenant_id=sub.tenant_id,
        channel_id=channel.id,
        subject_en="Taking Stock",
        subject_de="Bestandsaufnahme",
        body_en="<p>EN</p>",
        body_de="<p>DE</p>",
        status="sent",
    )
    db.add(campaign)
    await db.flush()
    raw, hashed = newsletter.mint_unsubscribe_token()
    db.add(
        NewsletterCampaignSend(
            campaign_id=campaign.id,
            subscriber_id=sub.id,
            email=sub.email,
            language_at_send=sub.language,
            status="sent",
            unsubscribe_token_hash=hashed,
        )
    )
    await db.commit()
    return raw


async def _edges(db: AsyncSession, sub_id: int) -> dict[str, str]:
    """{channel key: subscription status} — read in a session of its own."""
    rows = (
        await db.exec(
            select(NewsletterSubscription, NewsletterChannel)
            .join(
                NewsletterChannel,
                NewsletterChannel.id == NewsletterSubscription.channel_id,  # type: ignore[arg-type]
            )
            .where(NewsletterSubscription.subscriber_id == sub_id)
        )
    ).all()
    return {channel.key: sub.status for sub, channel in rows}


# ── T-D1 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_d1_the_page_needs_no_login_and_the_get_does_not_write(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """GET without a bearer → 200 with a masked address, and NOTHING changed.

    **Inherits T-B1's reasoning and has to keep it.** It fails exactly when
    somebody moves a write into the GET — the change that link scanners in
    corporate mailboxes (Outlook Safe Links, gateways, preview services) turn
    into preferences set for people who never opened the mail. Here that is
    worse than the unsubscribe case, because nobody notices mail they still
    receive in a language they did not pick.

    The address is MASKED: the link gets forwarded, and a full address on a page
    with no login is a disclosure nobody authorised.
    """
    _, fern42 = clean_list
    sub = await _subscriber(db, fern42.id, "reader@example.com")
    token = await _token_for(db, sub)

    res = await client.get(f"/api/v1/marketing/preferences/{token}")

    assert res.status_code == 200, "the preference page must not need a login"
    body = res.json()
    assert body["kind"] == "subscriber"
    assert body["email_masked"] == "r****r@example.com"
    assert "reader@example.com" not in res.text, "the full address must not leak"
    assert body["language"] == "both"
    assert {c["key"] for c in body["channels"]} == {
        DEFAULT_CHANNEL_KEY,
        MAGAZINE_CHANNEL_KEY,
    }

    # Read the subscriber DIRECTLY rather than through the endpoint: asserting
    # the response would pass even if both routes were broken the same way.
    await db.refresh(sub)
    assert sub.language_source == "unknown", "a GET must never record a choice"
    assert await _edges(db, sub.id) == {
        DEFAULT_CHANNEL_KEY: "subscribed",
        MAGAZINE_CHANNEL_KEY: "subscribed",
    }

    # ⚠️ And it must not create a CHANNEL either. The obvious way to build this
    # handler is `ensure_channels`, which flushes an INSERT for anything
    # missing — harmless today only because a request that never commits rolls
    # back, i.e. the promise is kept by accident rather than by construction.
    # `channels_of` is the read-only twin, and this is what keeps it one.
    #
    # The state exercised here is real: a company whose magazine channel does
    # not exist yet is every environment before the MK-4 migration runs.
    magazine = await ensure_channel(db, fern42.id, MAGAZINE_CHANNEL_KEY)
    await db.exec(
        sa_delete(NewsletterSubscription).where(
            NewsletterSubscription.channel_id == magazine.id
        )
    )
    await db.exec(
        sa_delete(NewsletterChannel).where(NewsletterChannel.id == magazine.id)
    )
    await db.commit()

    again = await client.get(f"/api/v1/marketing/preferences/{token}")
    assert again.status_code == 200
    assert [c["key"] for c in again.json()["channels"]] == [DEFAULT_CHANNEL_KEY], (
        "the GET reports the channels that exist, and invents none"
    )
    recreated = (
        await db.exec(
            select(NewsletterChannel).where(
                NewsletterChannel.tenant_id == fern42.id,
                NewsletterChannel.key == MAGAZINE_CHANNEL_KEY,
            )
        )
    ).all()
    assert recreated == [], "the GET created a channel row it was only reading"

    missing = await client.get("/api/v1/marketing/preferences/nope-not-a-token")
    assert missing.status_code == 404


# ── T-D2 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_d2_a_choice_writes_manual_and_both_axes_move(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """POST language + one channel → ('de','manual'), and the edges follow.

    **`language_source='manual'` is the point of the whole session.** 91 of the
    98 rows on production are ('both','unknown') — "never asked, receives both" —
    and this route is the only writer that can turn that into an answer.

    The counter-assertion is the sharper half: a DESELECTED channel becomes
    'unsubscribed' and its row is NOT deleted. models/marketing.py is explicit
    that a missing row means "not asked yet", so deleting on deselect would
    record the one thing the person did not say — and would make them a
    candidate to be asked again about a channel they just declined.
    """
    _, fern42 = clean_list
    sub = await _subscriber(db, fern42.id, "reader@example.com")
    token = await _token_for(db, sub)
    default = await ensure_channel(db, fern42.id, DEFAULT_CHANNEL_KEY)

    res = await client.post(
        f"/api/v1/marketing/preferences/{token}",
        json={"language": "de", "channel_ids": [default.id]},
    )

    assert res.status_code == 200
    assert res.json()["language"] == "de"
    assert {c["key"]: c["subscribed"] for c in res.json()["channels"]} == {
        DEFAULT_CHANNEL_KEY: True,
        MAGAZINE_CHANNEL_KEY: False,
    }

    await db.refresh(sub)
    assert sub.language == "de"
    assert sub.language_source == "manual", (
        "a stated choice must be distinguishable from 'never asked' — that "
        "difference is the whole reason this page exists"
    )
    assert await _edges(db, sub.id) == {
        DEFAULT_CHANNEL_KEY: "subscribed",
        MAGAZINE_CHANNEL_KEY: "unsubscribed",
    }, "a deselected channel is unsubscribed, never deleted"

    # The global axis is untouched: this page is about HOW somebody is written
    # to, not WHETHER. That is the unsubscribe link's job.
    assert sub.status == "active"


@pytest.mark.asyncio
async def test_d2b_a_channel_never_offered_before_gets_a_row(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """A subscriber with no magazine row at all ends up with one.

    The state "no row" is what a subscriber created before the second channel
    existed looks like. After a save, every channel of the company must carry a
    row — that is the claim "this person was asked about all of them", and
    `apply_channel_choice` is what makes it true.
    """
    _, fern42 = clean_list
    sub = await _subscriber(
        db, fern42.id, "old@example.com", channels=(DEFAULT_CHANNEL_KEY,)
    )
    assert await _edges(db, sub.id) == {DEFAULT_CHANNEL_KEY: "subscribed"}
    token = await _token_for(db, sub)
    magazine = await ensure_channel(db, fern42.id, MAGAZINE_CHANNEL_KEY)

    res = await client.post(
        f"/api/v1/marketing/preferences/{token}",
        json={"language": "en", "channel_ids": [magazine.id]},
    )

    assert res.status_code == 200
    assert await _edges(db, sub.id) == {
        DEFAULT_CHANNEL_KEY: "unsubscribed",
        MAGAZINE_CHANNEL_KEY: "subscribed",
    }


@pytest.mark.asyncio
async def test_d2c_an_unsubscribed_person_is_refused_not_merely_hidden(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """Somebody who is not 'active' cannot be re-ticked through this route.

    `apply_status_to_subscriptions` is the one rule holding the global axis and
    the per-channel axis together; for an unsubscribed or hard-bounced person it
    pins every channel row to 'unsubscribed'. Writing ticks underneath that is
    exactly the drift it exists to prevent.

    **Refused on the SERVER, not merely hidden on the page.** Hiding the form
    would leave the endpoint open to anyone replaying the request, and the
    person most likely to do so is the one whose address hard-bounced.
    """
    _, fern42 = clean_list
    sub = await _subscriber(
        db, fern42.id, "gone@example.com", status="unsubscribed"
    )
    token = await _token_for(db, sub)
    default = await ensure_channel(db, fern42.id, DEFAULT_CHANNEL_KEY)

    res = await client.post(
        f"/api/v1/marketing/preferences/{token}",
        json={"language": "de", "channel_ids": [default.id]},
    )

    assert res.status_code == 200, "a stranger is told the state, not given a 4xx"
    assert res.json()["unsubscribed"] is True
    await db.refresh(sub)
    assert sub.language_source == "unknown", "nothing was written"
    assert sub.language == "both"


# ── T-D3 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_d3_a_channel_of_another_company_is_refused(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """Umber's channel on a Fern42 subscriber → 422, and NOTHING is written.

    **This is the check `models/marketing.py` has been announcing since MK-2
    Teil A**, in as many words: *"The check has to be written the day an
    endpoint lets a channel be chosen."* Until MK-4 the invariant held by
    construction — subscriber and channel always came from the same local
    `tenant_id`, because nothing could pick a channel at all.

    ⚠️ Not theoretical. In MK-3, 96 subscribers hung off the wrong company for
    two sessions without a single number looking wrong. On a selectable channel
    edge the same mistake is a person receiving mail from a company they never
    gave anything to.

    The second assertion is the one that matters: the language must not be
    written either. A route that refuses the channel but keeps the language has
    applied half a request.
    """
    umber, fern42 = clean_list
    sub = await _subscriber(db, fern42.id, "reader@example.com")
    token = await _token_for(db, sub)
    foreign = await ensure_channel(db, umber.id, MAGAZINE_CHANNEL_KEY)

    res = await client.post(
        f"/api/v1/marketing/preferences/{token}",
        json={"language": "de", "channel_ids": [foreign.id]},
    )

    assert res.status_code == 422
    await db.refresh(sub)
    assert sub.language_source == "unknown", "a refused request writes nothing"
    assert sub.language == "both"
    edges = await _edges(db, sub.id)
    assert MAGAZINE_CHANNEL_KEY in edges and len(edges) == 2
    assert all(status == "subscribed" for status in edges.values())

    # And no edge was created into the other company.
    foreign_edges = (
        await db.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.channel_id == foreign.id
            )
        )
    ).all()
    assert foreign_edges == []


# ── T-D4 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_d4_the_test_send_token_works_here_too(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """`test-link` → 200 with a note, never a 404.

    A test mail exists to be looked at, and this session puts the preference
    link in the footer of every newsletter — one line ABOVE the unsubscribe. A
    404 on the very button the mail is advertising reads as a broken feature and
    sends somebody hunting for a bug that is not there.

    The channel list is empty rather than invented: `TEST_UNSUBSCRIBE_TOKEN` is
    one literal shared by every company's test send, so there is no company
    behind it, and channels belong to a company.
    """
    for method in ("get", "post"):
        call = getattr(client, method)
        res = await (
            call(f"/api/v1/marketing/preferences/{newsletter.TEST_UNSUBSCRIBE_TOKEN}")
            if method == "get"
            else call(
                f"/api/v1/marketing/preferences/{newsletter.TEST_UNSUBSCRIBE_TOKEN}",
                json={"language": "de", "channel_ids": []},
            )
        )
        assert res.status_code == 200, f"{method.upper()} on the test link 404ed"
        assert res.json()["kind"] == "test"
        assert res.json()["channels"] == []


@pytest.mark.asyncio
async def test_d4b_the_newsletter_footer_carries_the_preference_link(
    db: AsyncSession, tenants
):
    """The mail links to the page, in both languages.

    ⚠️ **Without this the session has no way to collect anything.** The token is
    minted per recipient INSIDE the send loop, so it cannot be typed into a body
    by hand — there is no placeholder for it and there could not be one. The
    footer is the only place the link can come from, which is why it is built
    here rather than left to whoever writes the next campaign.
    """
    _, fern42 = tenants
    campaign = NewsletterCampaign(
        tenant_id=fern42.id,
        channel_id=(await ensure_channel(db, fern42.id, DEFAULT_CHANNEL_KEY)).id,
        subject_en="Taking Stock",
        subject_de="Bestandsaufnahme",
        body_en="<p>EN</p>",
        body_de="<p>DE</p>",
    )
    html = newsletter.preview_html(
        campaign,
        newsletter.Company(name="Fern42", address="Riverbend", logo_url=None),
        "info@fern42.example",
    )
    assert f"/preferences/{newsletter.TEST_UNSUBSCRIBE_TOKEN}" in html
    assert "Choose your language and topics" in html
    assert "Sprache und Themen" in html, (
        "the link is offered in both languages — a German reader should not "
        "have to read English to find the page that switches the mail to German"
    )


# ── T-D5 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_d5_a_magazine_campaign_reaches_only_magazine_readers(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account
):
    """Two subscribers, one per channel. The magazine campaign counts ONE.

    Fails the moment anything assumes the default channel again. `_recipients`
    is the single definition of "who counts" — the composer's estimate, the
    frozen list at `POST /send` and `_assert_company_can_campaign` all call it —
    so a channel that is ignored here is ignored in all three.
    """
    _, fern42 = clean_list
    await _subscriber(
        db, fern42.id, "personal@example.com", channels=(DEFAULT_CHANNEL_KEY,)
    )
    await _subscriber(
        db, fern42.id, "magazine@example.com", channels=(MAGAZINE_CHANNEL_KEY,)
    )
    headers = auth_headers(fern42_user)

    created = await client.post(
        "/api/v1/marketing/campaigns",
        headers=headers,
        json={"subject_en": "Autumn", "subject_de": "Herbst", "body_en": "<p>a</p>", "body_de": "<p>b</p>"},
    )
    assert created.status_code == 201
    campaign_id = created.json()["id"]
    # A new campaign lands on the default channel: `ensure_default_channel`
    # answers "what if nobody chose", and nobody has yet.
    assert created.json()["channel_key"] == DEFAULT_CHANNEL_KEY
    assert created.json()["recipient_estimate"] == 1

    magazine = await ensure_channel(db, fern42.id, MAGAZINE_CHANNEL_KEY)
    moved = await client.patch(
        f"/api/v1/marketing/campaigns/{campaign_id}",
        headers=headers,
        json={"channel_id": magazine.id},
    )
    assert moved.status_code == 200
    assert moved.json()["channel_key"] == MAGAZINE_CHANNEL_KEY
    assert moved.json()["recipient_estimate"] == 1, (
        "the magazine list has exactly one reader — if this says 2, the channel "
        "is being ignored and the campaign goes to everybody"
    )

    recipients = await client.get(
        f"/api/v1/marketing/campaigns/{campaign_id}/recipients", headers=headers
    )
    assert [r["email"] for r in recipients.json()] == ["magazine@example.com"]


# ── T-D6 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_d6_moving_a_draft_keeps_the_channel_key_not_the_default(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    umber_account,
):
    """A magazine draft moved to another company lands on THAT company's magazine.

    ⚠️ **The naive implementation passes everything else in this file.** Before
    MK-4 the company move read `ensure_default_channel(session, destination)`,
    which was right while `default` was the only channel there was. With two, it
    silently rewrites a magazine campaign into one addressed to everybody — and
    the only visible symptom is a recipient count that went UP, which reads as
    good news.
    """
    umber, fern42 = clean_list
    # Both companies need a list and a mailbox before they can hold a campaign
    # (`_assert_company_can_campaign`), so give Umber one subscriber on each.
    await _subscriber(db, fern42.id, "farm-reader@example.com")
    await _subscriber(db, umber.id, "ridge-personal@example.com",
                      channels=(DEFAULT_CHANNEL_KEY,))
    await _subscriber(db, umber.id, "ridge-magazine@example.com",
                      channels=(MAGAZINE_CHANNEL_KEY,))
    headers = auth_headers(fern42_user)

    created = await client.post(
        "/api/v1/marketing/campaigns",
        headers=headers,
        json={"subject_en": "Autumn", "subject_de": "Herbst", "body_en": "<p>a</p>", "body_de": "<p>b</p>"},
    )
    campaign_id = created.json()["id"]
    farm_magazine = await ensure_channel(db, fern42.id, MAGAZINE_CHANNEL_KEY)
    await client.patch(
        f"/api/v1/marketing/campaigns/{campaign_id}",
        headers=headers,
        json={"channel_id": farm_magazine.id},
    )

    moved = await client.patch(
        f"/api/v1/marketing/campaigns/{campaign_id}",
        headers=headers,
        json={"tenant_id": umber.id},
    )

    assert moved.status_code == 200, moved.text
    assert moved.json()["tenant_id"] == umber.id
    assert moved.json()["channel_key"] == MAGAZINE_CHANNEL_KEY, (
        "the company move must carry the channel KEY across; falling back to "
        "'default' turns a magazine campaign into one addressed to everybody"
    )
    umber_magazine = await ensure_channel(db, umber.id, MAGAZINE_CHANNEL_KEY)
    assert moved.json()["channel_id"] == umber_magazine.id
    assert moved.json()["recipient_estimate"] == 1


# ── The way back from 'manual' (Block 5) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_the_way_back_from_manual_exists_in_the_erp_only(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user
):
    """`{"language": null}` on PATCH returns somebody to "never asked".

    The transition `models/marketing.py` has said was missing since MK-2 Teil A.
    It exists because the preference page now writes ('…','manual') to real
    people and a mis-click has to be correctable.

    ⚠️ It is deliberately NOT offered on the public page (the operator, 2026-08-19):
    for a reader "I want both" and "I have not decided" are the same mail, and
    only the second lets us ask again. The frontend gate for that is
    `preferenceCopy.test.ts`; this one proves the ERP-side transition works.
    """
    _, fern42 = clean_list
    sub = await _subscriber(
        db, fern42.id, "chose@example.com", language="de", language_source="manual"
    )
    headers = auth_headers(fern42_user)

    res = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"language": None},
    )

    assert res.status_code == 200, res.text
    assert res.json()["language"] == "both"
    assert res.json()["language_source"] == "unknown"

    # An unknown language is still a 422 — `null` gained a meaning, the check
    # did not go away.
    bad = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"language": "fr"},
    )
    assert bad.status_code == 422


# ── The channels themselves (Block 1) ────────────────────────────────────────


@pytest.mark.asyncio
async def test_every_company_has_both_channels_and_the_keys_are_stable(
    db: AsyncSession, tenants
):
    """All three channels exist for both companies, and `default` keeps its key.

    The key is what 98 subscription rows, the campaign router and every
    marketing test point at. Renaming it would be a data migration plus every
    call site, for a value no human ever sees — `channels.name` is the one on
    screen, and that is what MK-4 changed.

    ⚠️ **Three since MK-5, and the third is not public.** The internal test list
    is a channel to the send path and invisible to a subscriber; asserting both
    facts here is what keeps `is_public` from being quietly defaulted to True on
    the day somebody adds a fourth.
    """
    for tenant in tenants:
        channels = await ensure_channels(db, tenant.id)
        assert [c.key for c in channels] == [
            DEFAULT_CHANNEL_KEY,
            MAGAZINE_CHANNEL_KEY,
            TEST_CHANNEL_KEY,
        ], (
            "order matters: the personal channel is listed first on the public "
            "page, rather than in whatever order the ids happen to fall"
        )
        assert all(c.tenant_id == tenant.id for c in channels)
        assert [c.is_public for c in channels] == [True, True, False], (
            "the internal test list must never be offered to a subscriber"
        )
    await db.commit()


@pytest.mark.asyncio
async def test_the_channel_filter_covers_every_company_the_caller_holds(
    client: AsyncClient, db: AsyncSession, clean_list, admin_user
):
    """`?channel=magazine` finds the magazine readers of BOTH companies.

    ⚠️ A channel key is unique per COMPANY, not globally
    (`uq_newsletter_channel_tenant_key`), so a caller holding both has two rows
    behind one key. The handler used to take `.first()` and quietly answered
    with one company's subscribers while still presenting itself as a channel
    filter — the exact fault its own docstring condemns in `GET /persons?tag=X`,
    "a filter that silently does not apply is worse than one that refuses".

    The bug is older than MK-4: both companies have had a `default` channel
    since MK-1. What MK-4 changes is that the filter becomes reachable at all —
    with one channel it was, in the docstring's words, an empty choice.
    """
    umber, fern42 = clean_list
    await _subscriber(
        db, fern42.id, "farm-mag@example.com", channels=(MAGAZINE_CHANNEL_KEY,)
    )
    await _subscriber(
        db, umber.id, "ridge-mag@example.com", channels=(MAGAZINE_CHANNEL_KEY,)
    )
    await _subscriber(
        db, fern42.id, "farm-personal@example.com", channels=(DEFAULT_CHANNEL_KEY,)
    )

    headers = auth_headers(admin_user)
    res = await client.get(
        "/api/v1/marketing/subscribers?channel=magazine", headers=headers
    )

    assert res.status_code == 200, res.text
    assert sorted(r["email"] for r in res.json()) == [
        "farm-mag@example.com",
        "ridge-mag@example.com",
    ]

    unknown = await client.get(
        "/api/v1/marketing/subscribers?channel=nosuchthing", headers=headers
    )
    assert unknown.status_code == 422, "an unknown channel refuses, never returns all"


@pytest.mark.asyncio
# ── MK-5: the internal test list ─────────────────────────────────────────────
#
# A channel to the send path, invisible to a subscriber. Four gates, and three
# of them guard against a GREEN failure — the list quietly filling up with
# people who never asked for it, or quietly emptying itself.


@pytest.mark.asyncio
async def test_mk5_the_test_list_is_not_offered_and_cannot_be_ticked(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """T-MK5-5: the preference page neither SHOWS nor ACCEPTS the test channel.

    ⚠️ **Two assertions because hiding is not a rule.** The page omitting a
    checkbox stops an ordinary reader; it does not stop a replayed request, and
    the person most likely to replay one is not the person this page is for.
    Same reasoning `PREFERENCE_LANGUAGES` is enforced server-side by, one
    function above.
    """
    _, fern42 = clean_list
    sub = await _subscriber(db, fern42.id, "mk5-offer@example.com")
    test_channel = await ensure_channel(db, fern42.id, TEST_CHANNEL_KEY)
    await db.commit()
    token = await _token_for(db, sub)

    page = await client.get(f"/api/v1/marketing/preferences/{token}")
    assert page.status_code == 200, page.text
    offered = [c["key"] for c in page.json()["channels"]]
    assert offered == [DEFAULT_CHANNEL_KEY, MAGAZINE_CHANNEL_KEY], (
        "the internal test list must not appear on a page a stranger reads"
    )

    refused = await client.post(
        f"/api/v1/marketing/preferences/{token}",
        json={"language": "de", "channel_ids": [test_channel.id]},
    )
    assert refused.status_code == 422, refused.text
    assert "Unknown channel" in refused.json()["detail"]


@pytest.mark.asyncio
async def test_mk5_saving_preferences_leaves_a_test_membership_alone(
    client: AsyncClient, db: AsyncSession, clean_list
):
    """T-MK5-6: the page writes the channels it offered, and only those.

    ⚠️ **This is the gate that catches the expensive mistake, and it would have
    fired.** `apply_channel_choice` writes a status for EVERY channel handed to
    it — that is its design, "a choice is a statement about each channel,
    including the ones left unticked". Hand it the full list on a page that only
    renders two boxes, and the third channel is set to 'unsubscribed' by
    everybody who ever saves the form. The test list would empty itself one
    answer at a time, silently, and the symptom would appear weeks later as a
    rehearsal that reached nobody.

    The public choice still has to WORK, so the magazine is unticked in the same
    request and asserted to have moved.
    """
    _, fern42 = clean_list
    sub = await _subscriber(db, fern42.id, "mk5-keep@example.com")
    test_channel = await ensure_channel(db, fern42.id, TEST_CHANNEL_KEY)
    db.add(
        NewsletterSubscription(
            subscriber_id=sub.id, channel_id=test_channel.id, status="subscribed"
        )
    )
    await db.commit()
    token = await _token_for(db, sub)

    default_channel = await ensure_channel(db, fern42.id, DEFAULT_CHANNEL_KEY)
    saved = await client.post(
        f"/api/v1/marketing/preferences/{token}",
        json={"language": "de", "channel_ids": [default_channel.id]},
    )
    assert saved.status_code == 200, saved.text

    rows = {
        row.channel_id: row.status
        for row in (
            await db.exec(
                select(NewsletterSubscription).where(
                    NewsletterSubscription.subscriber_id == sub.id
                )
            )
        ).all()
    }
    magazine = await ensure_channel(db, fern42.id, MAGAZINE_CHANNEL_KEY)
    assert rows[default_channel.id] == "subscribed"
    assert rows[magazine.id] == "unsubscribed", "the public choice still applies"
    assert rows[test_channel.id] == "subscribed", (
        "a channel the page never offered must survive a save of that page"
    )


@pytest.mark.asyncio
async def test_mk5_nobody_joins_the_test_list_by_accident(
    client: AsyncClient, db: AsyncSession, clean_list, admin_user
):
    """T-MK5-7: creation and reactivation both keep off the non-public channel.

    Two paths, and both used to end at "subscribed to everything":

      * `POST /marketing/subscribers` writes a row on every channel of the
        company, with the model default 'subscribed'.
      * `apply_status_to_subscriptions` forces every row to match the global
        axis, so setting somebody back to 'active' re-ticked all of them.

    Either would put a new or reactivated subscriber on our rehearsal list, where
    the next test send reaches them. The ROW still exists in both cases — "no
    row" must never have to be read as "not asked yet" — it just does not say
    'subscribed'.
    """
    _, fern42 = clean_list
    headers = auth_headers(admin_user)
    created = await client.post(
        "/api/v1/marketing/subscribers",
        headers=headers,
        json={"email": "mk5-fresh@example.com"},
    )
    assert created.status_code == 201, created.text
    channels = {c["key"]: c for c in created.json()["channels"]}
    assert channels[DEFAULT_CHANNEL_KEY]["subscribed"] is True
    assert channels[MAGAZINE_CHANNEL_KEY]["subscribed"] is True
    assert channels[TEST_CHANNEL_KEY]["subscribed"] is False, (
        "a new subscriber must not land on the internal test list"
    )
    assert channels[TEST_CHANNEL_KEY]["is_public"] is False

    subscriber_id = created.json()["id"]
    # Off and on again. The round trip is the point: 'unsubscribed' reaches every
    # channel, coming back reaches only the public ones.
    for status in ("unsubscribed", "active"):
        moved = await client.patch(
            f"/api/v1/marketing/subscribers/{subscriber_id}",
            headers=headers,
            json={"status": status},
        )
        assert moved.status_code == 200, moved.text
    back = {c["key"]: c["subscribed"] for c in moved.json()["channels"]}
    assert back[DEFAULT_CHANNEL_KEY] is True and back[MAGAZINE_CHANNEL_KEY] is True
    assert back[TEST_CHANNEL_KEY] is False, (
        "reactivating somebody must not hand out a membership nobody granted"
    )


@pytest.mark.asyncio
async def test_mk5_a_manager_can_put_an_address_on_the_test_list(
    client: AsyncClient, db: AsyncSession, clean_list, admin_user
):
    """T-MK5-8: `channel_keys` on the PATCH, which is the whole point of MK-5.

    the operator, 2026-09-09: *"wir legen meine emails als testgruppe an, so kann ich
    die newsletter richtig verschicken, ich sehe die sprachen und themen"*. The
    public page deliberately does not offer this channel, so the manager's screen
    is the ONLY way onto it — without this field the test list could exist and
    never have a member.

    ⚠️ **Absent means unchanged, present means replace.** Every caller that
    existed before MK-5 omits the field and must be unaffected; a caller that
    sends it is making a complete statement, the same contract the public page
    has. The second PATCH here asserts the replacement half by taking the
    magazine away in the same breath.
    """
    _, fern42 = clean_list
    headers = auth_headers(admin_user)
    sub = await _subscriber(db, fern42.id, "mk5-manager@example.com")

    # Absent: the memberships stand.
    untouched = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"first_name": "Tobias"},
    )
    assert untouched.status_code == 200, untouched.text
    assert {c["key"]: c["subscribed"] for c in untouched.json()["channels"]} == {
        DEFAULT_CHANNEL_KEY: True,
        MAGAZINE_CHANNEL_KEY: True,
        TEST_CHANNEL_KEY: False,
    }

    # Present: exactly this set, test list included and magazine dropped.
    changed = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"channel_keys": [DEFAULT_CHANNEL_KEY, TEST_CHANNEL_KEY]},
    )
    assert changed.status_code == 200, changed.text
    assert {c["key"]: c["subscribed"] for c in changed.json()["channels"]} == {
        DEFAULT_CHANNEL_KEY: True,
        MAGAZINE_CHANNEL_KEY: False,
        TEST_CHANNEL_KEY: True,
    }

    # A key nobody has is named rather than ignored. A silent no-op is how an
    # address gets "added" to the test list, shows a green toast, and is missing
    # at the next rehearsal.
    unknown = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"channel_keys": ["does-not-exist"]},
    )
    assert unknown.status_code == 422, unknown.text
    assert "does-not-exist" in unknown.json()["detail"]


@pytest.mark.asyncio
async def test_mk5_a_channel_with_no_row_yet_is_still_shown_and_joinable(
    client: AsyncClient, db: AsyncSession, clean_list, admin_user
):
    """T-MK5-9: a DEFINED channel appears on the tile before its row exists.

    ⚠️ **This is the gate for a defect the whole suite was blind to, and it was
    found in the browser instead** (2026-09-09). `ensure_channels` creates a
    missing channel lazily, on the first WRITE that needs it. Every test in this
    file goes through a fixture that writes, so all three rows always existed —
    but a real database that has only been read since the migration has two. The
    subscriber tile would then render two chips, the chip is the only control
    there is, and the internal test list would be unreachable on exactly the
    deployment MK-5 was built for.

    So the tile lists the union of what EXISTS and what is DEFINED, and ticking a
    defined-but-absent one creates it — which works only because the PATCH
    addresses channels by key rather than by id.

    ⚠️ The channel row is deleted here rather than mocked, because the mistake
    lives in the difference between `channels_of` (creates nothing) and
    `CHANNEL_DEFINITIONS` (the intended set). A test that stubbed either of them
    would be testing its own stub.
    """
    _, fern42 = clean_list
    headers = auth_headers(admin_user)

    # The state a freshly migrated database is in: the channel is defined and has
    # no row. `clean_list` has already removed every subscriber, so nothing points
    # at it and the delete is clean.
    await db.exec(
        sa_delete(NewsletterChannel).where(
            NewsletterChannel.tenant_id == fern42.id,
            NewsletterChannel.key == TEST_CHANNEL_KEY,
        )
    )
    await db.commit()
    assert [c.key for c in await channels_of(db, fern42.id)] == [
        DEFAULT_CHANNEL_KEY,
        MAGAZINE_CHANNEL_KEY,
    ], "the premise: the row really is gone"

    sub = await _subscriber(db, fern42.id, "mk5-lazy@example.com")
    listed = await client.get(
        f"/api/v1/marketing/subscribers/{sub.id}", headers=headers
    )
    assert listed.status_code == 200, listed.text
    shown = {c["key"]: c for c in listed.json()["channels"]}
    assert TEST_CHANNEL_KEY in shown, (
        "a channel with no row yet must still be offered on the manager's screen, "
        "or it can never be joined"
    )
    assert shown[TEST_CHANNEL_KEY]["subscribed"] is False
    assert shown[TEST_CHANNEL_KEY]["is_public"] is False
    assert shown[TEST_CHANNEL_KEY]["name"] == TEST_CHANNEL_NAME

    # And the GET really did not write it — the promise of a read route.
    assert [c.key for c in await channels_of(db, fern42.id)] == [
        DEFAULT_CHANNEL_KEY,
        MAGAZINE_CHANNEL_KEY,
    ]

    joined = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"channel_keys": [DEFAULT_CHANNEL_KEY, TEST_CHANNEL_KEY]},
    )
    assert joined.status_code == 200, joined.text
    assert {c["key"]: c["subscribed"] for c in joined.json()["channels"]}[
        TEST_CHANNEL_KEY
    ] is True
    assert TEST_CHANNEL_KEY in [c.key for c in await channels_of(db, fern42.id)], (
        "the write created the row the read only promised"
    )


@pytest.mark.asyncio
async def test_mk5_lists_are_refused_for_somebody_we_may_not_write_to(
    client: AsyncClient, db: AsyncSession, clean_list, admin_user
):
    """T-MK5-10: `channel_keys` needs an ACTIVE subscriber, and both in one go works.

    ⚠️ **Nothing would actually be sent either way** — `_recipients` demands both
    status axes, so an unsubscribed person is out regardless of their channel
    rows. What this refuses is the DISPLAY becoming a lie: a lit chip on a row
    badged "Unsubscribed" reads as a decision somebody made, and the manager's
    screen is where that decision would appear to have been made.

    The same rule the public preference page enforces one router over, applied
    here for the same reason rather than by copying: two writers of
    `subscriptions.status`, one rule about when it may move.

    ⚠️ The second half is the part that keeps the guard from being an
    obstruction: the check runs AFTER the status assignment, so "reactivate them
    and put them on these lists" is one valid request. A guard that forced two
    round trips would be answered by somebody doing it in two round trips and
    resenting it, not by better data.
    """
    _, fern42 = clean_list
    headers = auth_headers(admin_user)
    sub = await _subscriber(db, fern42.id, "mk5-gone@example.com", status="unsubscribed")

    refused = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"channel_keys": [TEST_CHANNEL_KEY]},
    )
    assert refused.status_code == 422, refused.text
    assert "no list applies" in refused.json()["detail"]

    # Both at once: allowed, and the channels are the LAST word — not overwritten
    # by `apply_status_to_subscriptions`, which runs first and would otherwise
    # re-tick every public channel.
    together = await client.patch(
        f"/api/v1/marketing/subscribers/{sub.id}",
        headers=headers,
        json={"status": "active", "channel_keys": [TEST_CHANNEL_KEY]},
    )
    assert together.status_code == 200, together.text
    assert {c["key"]: c["subscribed"] for c in together.json()["channels"]} == {
        DEFAULT_CHANNEL_KEY: False,
        MAGAZINE_CHANNEL_KEY: False,
        TEST_CHANNEL_KEY: True,
    }, "the explicit list wins over the reactivation that ran in the same request"
