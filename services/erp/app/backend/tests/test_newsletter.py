"""Session MK-2, Teil B — the newsletter sending path.

Seventeen gates, and every one of them can go red. What each one catches is on
the test itself; three are worth naming here because they guard against a GREEN
failure rather than a red one:

  T-B4   a row stuck on 'sending' must not be retried. It passes trivially if
         the job cannot resolve a mailbox, which is why `sending_account` exists
         in conftest and why this file never hardcodes an account key.
  T-B14  'sending' is transient — committed in step 2, overwritten in step 4, so
         it is invisible after the run. Observing it needs a SECOND session,
         read from inside the patched `_deliver`, across a thread boundary.
         It is also the only proof that step 2 commits BEFORE the SMTP handoff,
         which is the whole basis of "a doubtful row beats a silent duplicate".
  T-B16  the suite must be unable to open a real SMTP connection. That door had
         real hard bounces behind it once (see conftest).

The tenant is Fern42 throughout, because that is whose newsletter this is and
whose mailbox `sending_account` builds.
"""
import uuid
from datetime import datetime, timedelta
from email.message import EmailMessage

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import delete as sa_delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

import app.services.mail_smtp as mail_smtp
from app.core.config import settings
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
from app.services import branding, newsletter
from app.services.mail_accounts import get_account
from app.services.marketing import (
    CAMPAIGN_SEND_STATUSES,
    CAMPAIGN_STATUSES,
    STATUS_SOURCES,
    ensure_default_channel,
)
from tests.conftest import auth_headers


@pytest.fixture
async def db(session_factory):
    """Fresh AsyncSession in the test's own event loop (test_marketing pattern)."""
    async with session_factory() as s:
        yield s


@pytest.fixture(autouse=True)
def not_development(monkeypatch):
    """Run this module as if it were not a development container.

    ⚠️ Needed because the suite runs INSIDE the dev container, where
    `settings.environment == "development"` — and `POST /send` refuses there on
    purpose (see `_refuse_bulk_send_in_development`, and the measured reason: the
    dev database holds the real 96 subscribers and real SMTP credentials).
    Without this every sending gate would get a 409 and prove nothing.

    Autouse and MODULE-LOCAL, so it cannot quietly disable the guard anywhere
    else. `test_bulk_send_is_refused_in_development` sets the value back and is
    what keeps the guard honest — monkeypatch unwinds in reverse, so a test's own
    patch wins over this one.
    """
    monkeypatch.setattr(settings, "environment", "staging")


@pytest.fixture
async def clean_list(db: AsyncSession, tenants):
    """Empty the Fern42 mailing list before each test in this file.

    `_recipients` answers with EVERY active subscriber of the company — that is
    its job — so a subscriber another test left behind would join the next
    campaign and turn "three recipients" into an unpredictable number. Cleared
    BEFORE rather than after, so a failing test leaves its rows to be looked at.
    """
    _, fern42 = tenants
    await _wipe(db, fern42.id)
    yield fern42
    await _wipe(db, fern42.id)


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


@pytest.fixture
def run_job(session_factory, db: AsyncSession):
    """Run one tick the way the scheduler does: in a SESSION OF ITS OWN.

    ⚠️ Handing the job the test's own session looks tidier and is wrong, which
    cost the first run of this file. That session already holds the campaign
    from before `POST /send`, and SQLAlchemy answers a query out of its identity
    map: the WHERE clause matches in SQL, the instance comes back with
    `status='draft'`, and the job returns immediately having done nothing. The
    test then reports "no mail was sent" — true, and for a reason that has
    nothing to do with what it was checking.

    The mirror image of that problem is on the reading side, and it is handled
    per assertion rather than here: an ORM instance the test loaded BEFORE the
    run keeps answering with its old values. `db.refresh(x)` is the fix for a
    single instance; `_rows()` opens a session of its own for the same reason.
    (`expire_all()` looks like the general answer and is not — it makes every
    later attribute access a lazy load, which on an async session is
    `MissingGreenlet` rather than a fresh value.)
    """

    async def _run() -> dict:
        async with session_factory() as own:
            return await newsletter.run_with_session(own)

    return _run


@pytest.fixture
def outbox(monkeypatch) -> list[tuple[object, EmailMessage]]:
    """Capture what would have gone out.

    Patched on the MODULE, which is how `services/newsletter.py` reaches it too.
    The autouse fixture in conftest patched the same name first; monkeypatch
    unwinds in reverse, so this one wins for the tests that want to look.
    """
    sent: list[tuple[object, EmailMessage]] = []

    def capture(account, msg):
        sent.append((account, msg))

    monkeypatch.setattr(mail_smtp, "_deliver", capture)
    return sent


def html_of(msg: EmailMessage) -> str:
    return msg.get_body(preferencelist=("html",)).get_content()


def unsubscribe_values(msg: EmailMessage) -> list[str]:
    """The `List-Unsubscribe` routes, unbracketed, in preference order.

    ⚠️ ONE place knows the header's shape. MK-3 gave it a second value — the
    `mailto:` fallback — and the old inline `header.strip("<>")` silently
    produced `https://…/unsubscribe/TOK>, <mailto:…` from that, so the token
    that came out of it was garbage and the public route answered 404. Three
    gates went red for a reason that had nothing to do with what they check.

    That is the argument for the helper rather than three repaired one-liners:
    the next change to the header should break one function, not scatter.
    """
    return [v.strip().strip("<>") for v in msg["List-Unsubscribe"].split(",")]


def unsubscribe_link_of(msg: EmailMessage) -> str:
    """The https route — the first value, by preference order."""
    return unsubscribe_values(msg)[0]


def unsubscribe_token_of(msg: EmailMessage) -> str:
    """The plaintext token off the mail itself.

    It is never stored, so the mail is the only place it exists — which makes
    reading it here also the proof that the mail carried a usable link.
    """
    return unsubscribe_link_of(msg).rsplit("/", 1)[1]


async def _subscriber(
    db: AsyncSession,
    tenant_id: int,
    email: str,
    *,
    language: str = "both",
    status: str = "active",
    subscription: str = "subscribed",
    first_name: str = "",
) -> NewsletterSubscriber:
    channel = await ensure_default_channel(db, tenant_id)
    sub = NewsletterSubscriber(
        tenant_id=tenant_id,
        email=email,
        first_name=first_name or None,
        language=language,
        language_source="manual",
        status=status,
    )
    db.add(sub)
    await db.flush()
    db.add(
        NewsletterSubscription(
            subscriber_id=sub.id, channel_id=channel.id, status=subscription
        )
    )
    await db.commit()
    await db.refresh(sub)
    return sub


async def _campaign(
    db: AsyncSession,
    tenant_id: int,
    *,
    subject_en: str = "Taking Stock",
    subject_de: str = "Bestandsaufnahme",
    body_en: str = "<p>Hello from the ridge.</p>",
    body_de: str = "<p>Gruesse vom Berg.</p>",
) -> NewsletterCampaign:
    channel = await ensure_default_channel(db, tenant_id)
    campaign = NewsletterCampaign(
        tenant_id=tenant_id,
        channel_id=channel.id,
        subject_en=subject_en,
        subject_de=subject_de,
        body_en=body_en,
        body_de=body_de,
        status="draft",
    )
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    return campaign


async def _start(
    client: AsyncClient, headers: dict, campaign_id: int, account_key: str
):
    return await client.post(
        f"/api/v1/marketing/campaigns/{campaign_id}/send",
        headers=headers,
        json={"account_key": account_key},
    )


# ── T-B1 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b1_the_link_unsubscribes_and_the_get_does_not(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """GET shows, POST acts, a second POST changes nothing, unknown is a 404.

    **The first assertion is the important one.** It fails exactly when somebody
    moves the unsubscribe into the GET — the change a link scanner in a
    corporate mailbox turns into unsubscribes from people who never opened the
    mail.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    sub = await _subscriber(db, fern42.id, "t-b1@example.com")
    campaign = await _campaign(db, fern42.id)
    assert (await _start(client, headers, campaign.id, sending_account)).status_code == 200
    await run_job()

    row = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.subscriber_id == sub.id
            )
        )
    ).first()
    assert row is not None and row.status == "sent"

    # The plaintext is never stored, so it has to come off the mail itself —
    # which is also the only proof that the mail carried a usable link.
    _, msg = outbox[0]
    token = unsubscribe_token_of(msg)

    info = await client.get(f"/api/v1/marketing/unsubscribe/{token}")
    assert info.status_code == 200, info.text
    # "t-b1" is four characters: first, two stars, last.
    assert info.json()["email_masked"] == "t**1@example.com"
    assert info.json()["unsubscribed"] is False
    await db.refresh(sub)
    assert sub.status == "active", "a GET must never unsubscribe — link scanners follow it"

    done = await client.post(f"/api/v1/marketing/unsubscribe/{token}")
    assert done.status_code == 200
    assert done.json()["unsubscribed"] is True
    await db.refresh(sub)
    assert sub.status == "unsubscribed"
    assert sub.status_source == "form"
    assert sub.status_at is not None
    edge = (
        await db.exec(
            select(NewsletterSubscription).where(
                NewsletterSubscription.subscriber_id == sub.id
            )
        )
    ).first()
    # BOTH axes, never only one — the whole reason
    # `apply_status_to_subscriptions` exists.
    assert edge.status == "unsubscribed"
    assert edge.unsubscribed_at is not None

    again = await client.post(f"/api/v1/marketing/unsubscribe/{token}")
    assert again.status_code == 200
    stamp = sub.status_at
    await db.refresh(sub)
    assert sub.status_at == stamp, "a second click must not restamp anything"

    missing = await client.get("/api/v1/marketing/unsubscribe/nope-not-a-token")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Not found"


# ── T-B2 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b2_the_unsubscribe_needs_no_login(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """The public router answers with NO Authorization header.

    Goes red the moment these routes are moved into `api/v1/marketing.py`: that
    router carries `require_module("marketing")`, whose dependency chain demands
    a bearer token and answers 401 before the handler runs.

    The frontend half of this gate is `publicRoutes.test.ts` — without
    `/unsubscribe/` in `PUBLIC_PREFIXES`, a browser with a dead ERP session gets
    bounced to /login on the way here.
    """
    fern42 = clean_list
    await _subscriber(db, fern42.id, "t-b2@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, auth_headers(fern42_user), campaign.id, sending_account)
    await run_job()
    _, msg = outbox[0]
    token = unsubscribe_token_of(msg)

    anonymous = await client.get(f"/api/v1/marketing/unsubscribe/{token}")
    assert anonymous.status_code == 200, anonymous.text
    assert "Authorization" not in anonymous.request.headers


# ── T-B3 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b3_one_ledger_row_per_recipient_and_no_second_send(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """Three recipients, three rows, three mails — and no way to do it twice.

    The 409 is the FIRST line of defence: the button is a button, and a double
    click or a reload is the normal case. `UNIQUE(campaign_id, subscriber_id)`
    is the second, and this test exercises both by checking that no extra row
    appeared either.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    for i in range(3):
        await _subscriber(db, fern42.id, f"t-b3-{i}@example.com")
    campaign = await _campaign(db, fern42.id)

    assert (await _start(client, headers, campaign.id, sending_account)).status_code == 200
    await run_job()

    rows = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign.id
            )
        )
    ).all()
    assert len(rows) == 3
    assert {r.status for r in rows} == {"sent"}
    assert len(outbox) == 3

    # A second job pass sends nothing more.
    await run_job()
    assert len(outbox) == 3

    second = await _start(client, headers, campaign.id, sending_account)
    assert second.status_code == 409, second.text
    rows_after = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign.id
            )
        )
    ).all()
    assert len(rows_after) == 3, "the refused send must not have written rows"


# ── T-B4 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b4_a_stuck_sending_row_is_never_retried(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """A row left on 'sending' by a crash stays untouched. No mail goes to it.

    The gate against the silent duplicate, and it fails the moment somebody
    "tidies up" by treating 'sending' like 'pending'.

    ⚠️ It would also pass for the wrong reason if no mailbox could be resolved —
    the job then aborts and touches nothing at all. `sending_account` is what
    makes the pass mean something, and the second half (the OTHER recipient does
    get a mail) is what proves the job ran at all.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    stuck_sub = await _subscriber(db, fern42.id, "t-b4-stuck@example.com")
    await _subscriber(db, fern42.id, "t-b4-fine@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, sending_account)

    stuck = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.subscriber_id == stuck_sub.id
            )
        )
    ).first()
    stuck.status = "sending"
    db.add(stuck)
    await db.commit()

    await run_job()

    recipients = [msg["To"] for _, msg in outbox]
    assert recipients == ["t-b4-fine@example.com"], (
        "the job must have run, and must not have touched the stuck row"
    )
    await db.refresh(stuck)
    assert stuck.status == "sending"
    assert stuck.sent_at is None


# ── T-B5 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b5_unsubscribing_mid_run_stops_the_mail(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    monkeypatch, run_job,
):
    """Somebody who unsubscribes at minute three gets nothing.

    The recipient list is frozen at `POST /send`; step 1 of the loop is the one
    point where it reopens, and it reopens exactly where a person's wishes are
    concerned. Remove that step and this goes red.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    subs = [
        await _subscriber(db, fern42.id, f"t-b5-{i}@example.com") for i in range(3)
    ]
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, sending_account)

    sent: list[EmailMessage] = []
    second = subs[1]

    def capture(account, msg):
        sent.append(msg)
        if len(sent) == 1:
            # Unsubscribe number two WHILE the run is going, from another
            # connection — the thread has no event loop of its own, so the
            # coroutine is handed back through anyio's thread portal.
            anyio.from_thread.run(_unsubscribe_directly, second.id)

    monkeypatch.setattr(mail_smtp, "_deliver", capture)
    await run_job()

    assert [m["To"] for m in sent] == [
        "t-b5-0@example.com",
        "t-b5-2@example.com",
    ]
    row = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.subscriber_id == second.id
            )
        )
    ).first()
    assert row.status == "failed"
    assert "unsubscribed" in (row.error or "")


async def _unsubscribe_directly(subscriber_id: int) -> None:
    """Flip a subscriber through a SEPARATE session, so the running job sees the
    committed change on its next read."""
    from app.core.database import AsyncSessionLocal
    from app.services.marketing import apply_status_to_subscriptions

    async with AsyncSessionLocal() as s:
        sub = await s.get(NewsletterSubscriber, subscriber_id)
        sub.status = "unsubscribed"
        sub.status_source = "form"
        s.add(sub)
        await apply_status_to_subscriptions(sub, s)
        await s.commit()


# ── T-B6 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b6_list_unsubscribe_header_carries_the_real_token(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """The header is present, bracketed, points at the GET, and holds THIS row's
    token. `List-Unsubscribe-Post` is absent — with it, this would be one-click,
    which needs an unprotected POST and brings the scanner problem back.

    The same link is visible in the HTML body, because a header nobody sees is
    not an unsubscribe path for a human.

    ⚠️ Reads the FIRST route since MK-3, which gave the header a second one. The
    two values and their order are T-C5's subject; what this gate still owns is
    that the https route carries a token the ledger recognises.
    """
    fern42 = clean_list
    sub = await _subscriber(db, fern42.id, "t-b6@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, auth_headers(fern42_user), campaign.id, sending_account)
    await run_job()

    _, msg = outbox[0]
    header = msg["List-Unsubscribe"]
    assert header.startswith("<") and header.endswith(">")
    assert msg["List-Unsubscribe-Post"] is None, "one-click would need an open POST"

    link = unsubscribe_link_of(msg)
    assert link.startswith(f"{settings.frontend_base_url}/unsubscribe/")
    token = link.rsplit("/", 1)[1]

    row = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.subscriber_id == sub.id
            )
        )
    ).first()
    assert row.unsubscribe_token_hash == newsletter.hash_token(token)
    assert link in html_of(msg), "the link must be visible in the body too"


# ── T-B7 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b7_bilingual_means_both_and_a_choice_means_one(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """'both' carries both bodies, 'de' only the German, 'en' only the English.

    This is where the operator’s decision of 2026-08-16 becomes observable, and the
    language switch is a single place — so any mix-up in it shows here.
    """
    fern42 = clean_list
    await _subscriber(db, fern42.id, "t-b7-both@example.com", language="both")
    await _subscriber(db, fern42.id, "t-b7-de@example.com", language="de")
    await _subscriber(db, fern42.id, "t-b7-en@example.com", language="en")
    campaign = await _campaign(
        db, fern42.id, body_en="<p>ENGLISH-MARK</p>", body_de="<p>GERMAN-MARK</p>"
    )
    await _start(client, auth_headers(fern42_user), campaign.id, sending_account)
    await run_job()

    by_address = {msg["To"]: html_of(msg) for _, msg in outbox}
    both = by_address["t-b7-both@example.com"]
    assert "ENGLISH-MARK" in both and "GERMAN-MARK" in both
    assert both.index("ENGLISH-MARK") < both.index("GERMAN-MARK"), "English on top"

    german = by_address["t-b7-de@example.com"]
    assert "GERMAN-MARK" in german and "ENGLISH-MARK" not in german

    english = by_address["t-b7-en@example.com"]
    assert "ENGLISH-MARK" in english and "GERMAN-MARK" not in english


# ── T-B8 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b8_the_preview_is_the_same_function_as_the_send(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """What the composer shows and what a 'both' recipient receives are the same
    document.

    Two things are excluded from the comparison, and both are excluded because
    they are SUPPOSED to differ:

      * substituted placeholder values — the preview has no recipient;
      * the unsubscribe link, which is per recipient and which the preview
        renders as the test literal, since a draft has no ledger row to own one.

    Goes red the moment somebody rebuilds the preview in the frontend — the
    mistake `services/email.py:136-141` already records.
    """
    fern42 = clean_list
    await _subscriber(db, fern42.id, "t-b8@example.com", language="both")
    campaign = await _campaign(db, fern42.id)
    detail = await client.get(
        f"/api/v1/marketing/campaigns/{campaign.id}?account={sending_account}",
        headers=auth_headers(fern42_user),
    )
    assert detail.status_code == 200, detail.text
    preview = detail.json()["preview_html"]

    await _start(client, auth_headers(fern42_user), campaign.id, sending_account)
    await run_job()
    _, msg = outbox[0]
    real = html_of(msg)

    def comparable(html: str) -> str:
        import re

        # `.strip()` because the email layer normalises trailing whitespace on
        # the way into a MIME part — a difference in the transport, not in the
        # document, and comparing it would make this test about `set_content`.
        #
        # ⚠️ TWO token-carrying links since MK-4, not one. The footer gained the
        # preference page, which is minted from the SAME token in the same step
        # — so a pattern that masked only `/unsubscribe/` left the second one
        # comparing a real token against `test-link`, and this gate went red for
        # the one difference it is designed to ignore.
        masked = re.sub(r"/unsubscribe/[A-Za-z0-9_\-]+", "/unsubscribe/X", html)
        return re.sub(r"/preferences/[A-Za-z0-9_\-]+", "/preferences/X", masked).strip()

    assert comparable(preview) == comparable(real)


# ── T-B9 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b9_a_test_send_leaves_nothing_behind(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """One mail, no ledger row, campaign still a draft — and its link is honest.

    The test link answers 200 rather than 404: a test mail exists to be looked
    at, and a 404 on the one thing you are meant to click reads as a broken
    feature.
    """
    fern42 = clean_list
    campaign = await _campaign(db, fern42.id)
    result = await client.post(
        f"/api/v1/marketing/campaigns/{campaign.id}/test",
        headers=auth_headers(fern42_user),
        json={"account_key": sending_account, "to_email": "t-b9@example.com"},
    )
    assert result.status_code == 200, result.text
    assert result.json()["sent_to"] == "t-b9@example.com"
    assert len(outbox) == 1
    assert outbox[0][1]["To"] == "t-b9@example.com"

    rows = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign.id
            )
        )
    ).all()
    assert rows == [], "a test mail is not a record of who received the campaign"
    await db.refresh(campaign)
    assert campaign.status == "draft"

    info = await client.get(
        f"/api/v1/marketing/unsubscribe/{newsletter.TEST_UNSUBSCRIBE_TOKEN}"
    )
    assert info.status_code == 200
    assert info.json() == {"kind": "test", "email_masked": None, "unsubscribed": False}

    acted = await client.post(
        f"/api/v1/marketing/unsubscribe/{newsletter.TEST_UNSUBSCRIBE_TOKEN}"
    )
    assert acted.status_code == 200
    assert acted.json()["kind"] == "test"
    still_active = (
        await db.exec(
            select(NewsletterSubscriber).where(
                NewsletterSubscriber.status != "active",
                NewsletterSubscriber.tenant_id == fern42.id,
            )
        )
    ).all()
    assert still_active == [], "the test link must not touch any subscriber"


# ── T-B10 ────────────────────────────────────────────────────────────────────


def test_b10_the_unsubscribe_link_follows_the_configured_base(monkeypatch):
    """The link is built from `frontend_base_url`, never from a request host.

    ⚠️ The other half of this gate is NOT a test and cannot be: the PR has to
    name the value measured on production. A green test about configuration is
    not a statement about the configured value — measured 2026-08-17,
    `https://erp.product.example`.
    """
    monkeypatch.setattr(settings, "frontend_base_url", "https://erp.example.test")
    assert (
        newsletter.unsubscribe_url("abc123")
        == "https://erp.example.test/unsubscribe/abc123"
    )


# ── T-B11 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b11_a_run_can_be_stopped_and_the_failures_retried(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    monkeypatch, run_job,
):
    """Cancel mid-run, stay cancelled, then retry only what failed.

    Three assertions that each catch a different mistake:
      * checking the campaign status only on ENTRY to the loop → the cancel runs
        on for another seventeen minutes;
      * `_settle` without its "only while still sending" condition → the next
        tick overwrites 'cancelled' with 'sent';
      * `retry-failed` touching 'sent' or 'sending' rows → a duplicate to a real
        person, or a retry of a row nobody knows the fate of.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    for i in range(3):
        await _subscriber(db, fern42.id, f"t-b11-{i}@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, sending_account)

    sent: list[EmailMessage] = []

    def capture(account, msg):
        sent.append(msg)
        if len(sent) == 1:
            anyio.from_thread.run(_cancel_directly, campaign.id)

    monkeypatch.setattr(mail_smtp, "_deliver", capture)
    await run_job()

    assert len(sent) == 1, "the run must stop at the next recipient, not at the end"
    await db.refresh(campaign)
    assert campaign.status == "cancelled"
    assert campaign.finished_at is not None
    stopped = campaign.finished_at

    rows = await _rows(db, campaign.id)
    assert sorted(r.status for r in rows) == ["failed", "failed", "sent"]
    assert {r.error for r in rows if r.status == "failed"} == {"cancelled by user"}

    # The next tick must not resurrect it.
    await run_job()
    await db.refresh(campaign)
    assert campaign.status == "cancelled"
    assert campaign.finished_at == stopped
    assert len(sent) == 1

    retry = await client.post(
        f"/api/v1/marketing/campaigns/{campaign.id}/retry-failed", headers=headers
    )
    assert retry.status_code == 200, retry.text
    rows = await _rows(db, campaign.id)
    assert len(rows) == 3, "retry must not create ledger rows"
    assert sorted(r.status for r in rows) == ["pending", "pending", "sent"]

    monkeypatch.setattr(mail_smtp, "_deliver", lambda a, m: sent.append(m))
    await run_job()
    assert len(sent) == 3, "exactly the two failures go out again"
    await db.refresh(campaign)
    assert campaign.status == "sent"


async def _cancel_directly(campaign_id: int) -> None:
    """Cancel through a SEPARATE session, the way the endpoint would."""
    from datetime import datetime

    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        campaign = await s.get(NewsletterCampaign, campaign_id)
        rows = (
            await s.exec(
                select(NewsletterCampaignSend).where(
                    NewsletterCampaignSend.campaign_id == campaign_id,
                    NewsletterCampaignSend.status == "pending",
                )
            )
        ).all()
        now = datetime.utcnow()
        for row in rows:
            row.status = "failed"
            row.error = "cancelled by user"
            row.updated_at = now
            s.add(row)
        campaign.status = "cancelled"
        campaign.finished_at = now
        s.add(campaign)
        await s.commit()


async def _rows(db: AsyncSession, campaign_id: int) -> list[NewsletterCampaignSend]:
    """The ledger as it stands in the DATABASE right now.

    Read through a session of its own, not through `db`. The job commits from
    another session, and `db`'s identity map would otherwise hand back the rows
    as they were before the run — the same trap the `run_job` docstring
    describes from the writing side.
    """
    from app.core.database import AsyncSessionLocal  # conftest points it at the test DB

    async with AsyncSessionLocal() as fresh:
        return list(
            (
                await fresh.exec(
                    select(NewsletterCampaignSend)
                    .where(NewsletterCampaignSend.campaign_id == campaign_id)
                    .order_by(NewsletterCampaignSend.id)
                )
            ).all()
        )


# ── T-B12 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b12_zero_deliveries_is_not_called_sent(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    monkeypatch, run_job,
):
    """Every delivery fails: the campaign ends 'failed', not 'sent'.

    Goes red the moment the end state is decided by "no pending rows left" — the
    reading under which a campaign that delivered nothing counts as sent.

    **This is the state a wrong SMTP password or a rotated SECRET_KEY produces.**
    Without this gate it would leave a campaign repairable only by SQL on the
    box; with it, `retry-failed` is the way out.
    """
    import smtplib

    fern42 = clean_list
    headers = auth_headers(fern42_user)
    for i in range(3):
        await _subscriber(db, fern42.id, f"t-b12-{i}@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, sending_account)

    def always_fail(account, msg):
        raise smtplib.SMTPAuthenticationError(535, b"authentication failed")

    monkeypatch.setattr(mail_smtp, "_deliver", always_fail)
    await run_job()

    rows = await _rows(db, campaign.id)
    assert [r.status for r in rows] == ["failed"] * 3
    await db.refresh(campaign)
    assert campaign.status == "failed", "nothing was delivered, so nothing was sent"
    assert campaign.finished_at is not None

    retry = await client.post(
        f"/api/v1/marketing/campaigns/{campaign.id}/retry-failed", headers=headers
    )
    assert retry.status_code == 200, retry.text
    rows = await _rows(db, campaign.id)
    assert [r.status for r in rows] == ["pending"] * 3
    assert len(rows) == 3, "retry must not create ledger rows"


# ── T-B13 ────────────────────────────────────────────────────────────────────


def test_b13_the_newsletter_job_is_registered():
    """The job exists, with the right settings and a boot run.

    ⚠️ Without this the whole send path can be dead in production while T-B3 to
    T-B5 are green — `main.py` says it plainly: "Tests never reach this (httpx
    ASGITransport does not run lifespan)". The registration was pulled out of
    `lifespan` into `register_jobs` so that a test CAN reach it, which closes the
    same hole for the four jobs that were there before.

    **Not a source-text check.** It calls the real function against a real,
    unstarted `AsyncIOScheduler` and reads what came out.

    The boot run is asserted as the PRESENCE of `next_run_time`, and that is a
    measurement rather than a guess: on an unstarted scheduler APScheduler only
    sets that attribute for a job given an explicit one.

    ⚠️ **T-C6 lives here too since MK-3.** `weekly_digest` was one of the four
    that did NOT have it, and that was the cause of a measured bug: the digest
    went out at 09:00 instead of 08:00 on 2026-08-17, because an `interval`
    trigger with no `next_run_time` first fires a whole interval after boot.

    The other three are deliberately NOT asserted, and adding them would be a
    mistake rather than extra rigour: `mail_poll`, `guest_automation` and
    `document_intake` have boot runs hung off `app.state` in `lifespan`, which
    do the same job and are invisible to `get_jobs()`. A test that demanded
    `next_run_time` from them would go red for a state that is perfectly fine.
    """
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from app.main import register_jobs

    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)
    jobs = {j.id: j for j in scheduler.get_jobs()}

    assert "newsletter_send" in jobs, "the send path has no caller without this job"
    job = jobs["newsletter_send"]
    assert job.coalesce is True
    assert job.max_instances == 1
    assert hasattr(job, "next_run_time"), (
        "an interval job without an explicit next_run_time first fires a whole "
        "interval after boot"
    )

    # T-C6.
    assert "weekly_digest" in jobs
    assert hasattr(jobs["weekly_digest"], "next_run_time"), (
        "the digest went out at 09:00 instead of 08:00 for exactly this reason "
        "— the boot run is safe here because the tick sends what is still OWED "
        "rather than firing on a clock reading"
    )


# ── T-B14 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b14_every_status_value_has_a_producer_that_is_called(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    monkeypatch, run_job,
):
    """Each value in the three tuples is really written by something.

    The pattern is `test_a1_each_language_value_has_a_producer_that_is_called`:
    CALL the producers and collect what they wrote, rather than compare a tuple
    against itself, which would be a tautology.

    ⚠️ **'sending' is transient** — step 2 commits it and step 4 overwrites it,
    so after the run it is nowhere. Setting it by hand would be exactly the
    tautology this test exists to avoid. It is read instead from INSIDE the
    patched `_deliver`, through a second session — which is also the only proof
    that step 2 commits BEFORE the SMTP handoff, the entire basis of "a doubtful
    row beats a silent duplicate".

    ⚠️ And that needs a thread crossing. `_deliver` is SYNCHRONOUS and runs
    through `run_in_threadpool` in a worker thread with no event loop, so
    `async with session_factory()` there dies with "no running event loop".
    `anyio.from_thread.run` works because `run_in_threadpool` goes through anyio
    and the thread therefore holds a portal token. Without this paragraph
    somebody spends an hour at the wrong end.

    The test database is Postgres with `NullPool`, so the second connection
    really does see the commit from step 2.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    seen_send_statuses: set[str] = set()
    seen_campaign_statuses: set[str] = set()

    # ⚠️ The subscribers are created BEFORE the POST since MK-3. The company
    # rule refuses a campaign for a company with no list, so the old order
    # (campaign first, subscribers after) now gets a 422 — not the test bending
    # to the code, but the same order a person would work in.
    sub_ok = await _subscriber(db, fern42.id, "t-b14-ok@example.com")
    sub_bad = await _subscriber(db, fern42.id, "t-b14-bad@example.com")

    # 'draft' — POST /campaigns.
    created = await client.post(
        "/api/v1/marketing/campaigns",
        headers=headers,
        json={"subject_en": "T-B14", "body_en": "<p>en</p>", "body_de": "<p>de</p>"},
    )
    assert created.status_code == 201, created.text
    campaign_id = created.json()["id"]
    seen_campaign_statuses.add(created.json()["status"])

    # 'pending' + 'sending' (campaign) — POST /send.
    started = await _start(client, headers, campaign_id, sending_account)
    assert started.status_code == 200, started.text
    seen_campaign_statuses.add(started.json()["status"])
    seen_send_statuses.update(r.status for r in await _rows(db, campaign_id))

    captured: list[str] = []

    def capture(account, msg):
        # Read the row's CURRENT status from a second connection, while the
        # first is still inside this call. This is the only moment 'sending'
        # exists.
        captured.append(anyio.from_thread.run(_status_of, campaign_id, msg["To"]))
        if msg["To"] == "t-b14-bad@example.com":
            import smtplib

            raise smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"no")})

    monkeypatch.setattr(mail_smtp, "_deliver", capture)
    await run_job()

    seen_send_statuses.update(captured)  # 'sending'
    seen_send_statuses.update(r.status for r in await _rows(db, campaign_id))  # sent+failed
    campaign = await db.get(NewsletterCampaign, campaign_id)
    await db.refresh(campaign)
    seen_campaign_statuses.add(campaign.status)  # 'sent'

    assert "sending" in captured, (
        "step 2 must commit 'sending' BEFORE the SMTP handoff — that commit is "
        "what makes a crash mid-send a doubtful row rather than a duplicate"
    )
    assert set(CAMPAIGN_SEND_STATUSES) == seen_send_statuses

    # 'cancelled' and 'failed' on the campaign — two more real runs.
    cancelled = await _fresh_campaign_in_state(
        client, db, fern42, headers, sending_account, monkeypatch, run_job, "cancelled"
    )
    seen_campaign_statuses.add(cancelled)
    failed = await _fresh_campaign_in_state(
        client, db, fern42, headers, sending_account, monkeypatch, run_job, "failed"
    )
    seen_campaign_statuses.add(failed)
    # FERN42-WEB-1: 'automation' has no route as producer, only the migration
    # that seeds the welcome mail; test_fern42_web_1
    # `test_the_migration_seeds_the_welcome_automation` CALLS that producer.
    assert set(CAMPAIGN_STATUSES) - {"automation"} == seen_campaign_statuses

    # 'form' in STATUS_SOURCES — through a real POST on the unsubscribe route.
    row = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.subscriber_id == sub_ok.id
            )
        )
    ).first()
    assert row.unsubscribe_token_hash is not None
    # The plaintext is gone, so this one is driven from the other end: mint a
    # fresh pair and plant the hash, which is what the send loop does.
    raw, digest = newsletter.mint_unsubscribe_token()
    row.unsubscribe_token_hash = digest
    db.add(row)
    await db.commit()
    acted = await client.post(f"/api/v1/marketing/unsubscribe/{raw}")
    assert acted.status_code == 200
    await db.refresh(sub_ok)
    assert sub_ok.status_source == "form"
    assert sub_ok.status_source in STATUS_SOURCES
    assert sub_bad is not None


async def _status_of(campaign_id: int, email: str) -> str:
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        row = (
            await s.exec(
                select(NewsletterCampaignSend).where(
                    NewsletterCampaignSend.campaign_id == campaign_id,
                    NewsletterCampaignSend.email == email,
                )
            )
        ).first()
        return row.status


async def _fresh_campaign_in_state(
    client, db, fern42, headers, account_key, monkeypatch, run_job, want: str
) -> str:
    """Drive one more campaign into 'cancelled' or 'failed' and report its
    status — a producer that is CALLED, not a value that is asserted."""
    import smtplib

    sub = await _subscriber(db, fern42.id, f"t-b14-{want}@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, account_key)

    if want == "cancelled":
        response = await client.post(
            f"/api/v1/marketing/campaigns/{campaign.id}/cancel", headers=headers
        )
        assert response.status_code == 200, response.text
    else:
        monkeypatch.setattr(
            mail_smtp,
            "_deliver",
            lambda a, m: (_ for _ in ()).throw(smtplib.SMTPServerDisconnected("gone")),
        )
        await run_job()

    await db.refresh(campaign)
    assert sub is not None
    return campaign.status


# ── T-B15 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b15_recipients_need_both_axes(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account
):
    """Four subscribers, exactly ONE ledger row.

    The four cases are chosen so that each axis is load-bearing: the bounced and
    the unsubscribed one fall on `subscribers.status`, and the FOURTH — active,
    but with an unsubscribed subscription — falls only on
    `subscriptions.status`. Filter on one axis and this returns two rows.

    ⚠️ The gate against the most expensive mistake of this session. The measured
    production list on 2026-08-16 was 96 = 92 active + 3 bounced + 1
    unsubscribed, and writing to three hard-bounced addresses costs sender
    reputation on the mailbox the invoices also go out on.
    """
    fern42 = clean_list
    good = await _subscriber(db, fern42.id, "t-b15-good@example.com")
    await _subscriber(db, fern42.id, "t-b15-bounced@example.com", status="bounced")
    await _subscriber(db, fern42.id, "t-b15-gone@example.com", status="unsubscribed")
    await _subscriber(
        db, fern42.id, "t-b15-optout@example.com", subscription="unsubscribed"
    )
    campaign = await _campaign(db, fern42.id)

    started = await _start(
        client, auth_headers(fern42_user), campaign.id, sending_account
    )
    assert started.status_code == 200, started.text
    rows = await _rows(db, campaign.id)
    assert len(rows) == 1
    assert rows[0].subscriber_id == good.id
    assert started.json()["total"] == 1


# ── T-B16 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b16_the_suite_cannot_open_a_real_smtp_connection(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account
):
    """A test that does NOT patch `_deliver` gets an AssertionError, not a mail.

    Note the absence of `outbox` in the parameters — that is the whole test.

    ⚠️ This is the door with real hard bounces behind it (conftest records ten,
    on the mailbox the invoices go out on). It also has to survive the send
    loop's per-recipient error isolation, which is why that isolation catches
    `smtplib.SMTPException` and `OSError` and not `Exception`: an
    `AssertionError` swallowed there would be 92 tidy 'failed' rows and a green,
    mute guard.
    """
    fern42 = clean_list
    campaign = await _campaign(db, fern42.id)
    with pytest.raises(AssertionError, match="real SMTP connection"):
        await client.post(
            f"/api/v1/marketing/campaigns/{campaign.id}/test",
            headers=auth_headers(fern42_user),
            json={"account_key": sending_account, "to_email": "t-b16@example.com"},
        )


# ── T-B17 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_b17_sending_accounts_route_is_not_shadowed(
    client: AsyncClient, fern42_user, sending_account
):
    """`/campaigns/sending-accounts` resolves to the literal route, not to
    `/campaigns/{id}` with "sending-accounts" as the id.

    EXERCISES the resolution rather than reading the source, following
    `test_import_route_is_not_shadowed`. It is the one real shadowing hazard of
    this session: `/campaigns/{id}/test` and `/campaigns/{id}/send` cannot be
    swallowed at all, because Starlette matches the full path regex.
    """
    response = await client.get(
        "/api/v1/marketing/campaigns/sending-accounts",
        headers=auth_headers(fern42_user),
    )
    assert response.status_code == 200, response.text
    keys = [a["key"] for a in response.json()]
    assert sending_account in keys


# ── The delete path (Block 11.2) ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_erasing_a_subscriber_takes_its_ledger_rows(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """The right-to-erasure path must clear the ledger too.

    Without it the 204 becomes an IntegrityError the moment this person has ever
    been sent a newsletter — which, after the first mailing, is everybody. And
    the ledger holds a SNAPSHOT of the address, so leaving it would make the
    erasure incomplete in the one table nobody thinks to look in.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    sub = await _subscriber(db, fern42.id, "t-erase@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, sending_account)
    await run_job()
    assert len(await _rows(db, campaign.id)) == 1

    gone = await client.delete(
        f"/api/v1/marketing/subscribers/{sub.id}", headers=headers
    )
    assert gone.status_code == 204, gone.text
    assert await _rows(db, campaign.id) == []


# ── The composer's own guards ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unknown_placeholders_are_refused_at_save_time(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account
):
    """A typo is a 422 when it is typed, never a discovery in 92 inboxes.

    ⚠️ The subscriber and `sending_account` are MK-3 additions, and they are not
    an adaptation of the test to the code: since the company rule
    (`_assert_company_can_campaign`) a company with no list or no mailbox gets no
    campaign at all, so without them the second half here would get a 422 for
    the wrong reason and the test would prove nothing about placeholders. It is
    the same state a person would be in.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-placeholders@example.com")
    bad = await client.post(
        "/api/v1/marketing/campaigns",
        headers=headers,
        json={"subject_en": "Hi {{firstname}}", "body_en": "", "body_de": ""},
    )
    assert bad.status_code == 422, bad.text
    assert "firstname" in bad.json()["detail"]

    good = await client.post(
        "/api/v1/marketing/campaigns",
        headers=headers,
        json={"subject_en": "Hi {{first_name}}", "body_en": "", "body_de": ""},
    )
    assert good.status_code == 201, good.text


@pytest.mark.asyncio
async def test_a_started_campaign_can_no_longer_be_edited_or_deleted(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account
):
    """PATCH and DELETE are draft-only, both 409 afterwards.

    A campaign that went out is the only record of what its recipients received:
    the newsletter writes no `Mail` rows, so there is no second copy anywhere.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-lock@example.com")
    campaign = await _campaign(db, fern42.id)
    await _start(client, headers, campaign.id, sending_account)

    patched = await client.patch(
        f"/api/v1/marketing/campaigns/{campaign.id}",
        headers=headers,
        json={"subject_en": "changed"},
    )
    assert patched.status_code == 409, patched.text
    deleted = await client.delete(
        f"/api/v1/marketing/campaigns/{campaign.id}", headers=headers
    )
    assert deleted.status_code == 409, deleted.text


@pytest.mark.asyncio
async def test_sending_without_a_usable_mailbox_is_a_422_before_any_row(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user
):
    """No `sending_account` fixture here, so nothing can send.

    A 422 BEFORE the ledger is written, rather than a job that marks 92 rows
    'failed' — that would be a statement about delivery nobody made.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-nomail@example.com")
    campaign = await _campaign(db, fern42.id)

    refused = await _start(client, headers, campaign.id, "no-such-mailbox")
    assert refused.status_code == 422, refused.text
    assert await _rows(db, campaign.id) == []
    await db.refresh(campaign)
    assert campaign.status == "draft"


@pytest.mark.asyncio
async def test_bulk_send_is_refused_in_development(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    monkeypatch,
):
    """A development container may not write to a list. The test send still may.

    ⚠️ MEASURED, not precautionary: on 2026-08-17 the dev database held the same
    96 real subscribers as production, and the dev container carries real SMTP
    credentials for `info@umberworks.example` — the mailbox the invoices go out
    on. One click on "Send to 92" would have reached 92 real inboxes from the
    invoice address.

    The mirror image of the rule CLAUDE.md wrote after ten hard bounces: that one
    stops a test action reaching an INVENTED address, this one stops it reaching
    92 REAL ones.

    This test undoes the module's `not_development` fixture, which is what makes
    the guard provable rather than merely present.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    monkeypatch.setattr(settings, "environment", "development")
    await _subscriber(db, fern42.id, "t-devguard@example.com")
    campaign = await _campaign(db, fern42.id)

    refused = await _start(client, headers, campaign.id, sending_account)
    assert refused.status_code == 409, refused.text
    assert "development" in refused.json()["detail"]
    assert await _rows(db, campaign.id) == []
    await db.refresh(campaign)
    assert campaign.status == "draft"

    # The safe path stays open — one address, typed by a person.
    import app.services.mail_smtp as smtp_module

    captured = []
    monkeypatch.setattr(smtp_module, "_deliver", lambda a, m: captured.append(m))
    allowed = await client.post(
        f"/api/v1/marketing/campaigns/{campaign.id}/test",
        headers=headers,
        json={"account_key": sending_account, "to_email": "t-devguard@example.com"},
    )
    assert allowed.status_code == 200, allowed.text
    assert len(captured) == 1


@pytest.mark.asyncio
async def test_a_campaign_with_nobody_to_write_to_is_refused(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account
):
    """Zero recipients is a 422, not a campaign that settles as 'failed'."""
    fern42 = clean_list
    campaign = await _campaign(db, fern42.id)
    refused = await _start(
        client, auth_headers(fern42_user), campaign.id, sending_account
    )
    assert refused.status_code == 422, refused.text
    assert "Nobody" in refused.json()["detail"]
    assert await _rows(db, campaign.id) == []


@pytest.mark.asyncio
async def test_the_sender_list_and_the_send_path_agree(
    client: AsyncClient, db: AsyncSession, clean_list, tenants, admin_user,
    fern42_user, sending_account, outbox,
):
    """**Whatever `sending-accounts` offers for a campaign, the send path takes.**

    ⚠️ This is a REGRESSION gate for a defect that reached production
    (2026-08-17). The list answered for `user.default_tenant_id` — the ACTIVE
    company — while `POST /send` and `POST /test` resolve against
    `campaign.tenant_id`. Identical right up until somebody switches company
    with a campaign already open, and then the dropdown offers a mailbox the
    send path refuses with a 422. the operator hit exactly that: a campaign under
    Umber Works, company switched to Fern42, `newsletter@fern42.example` offered
    and then rejected.

    A list that offers what the next call rejects is worse than a short list.

    The second half is the other direction: a mailbox of the WRONG company must
    be refused, and the refusal must name the company rather than an API path —
    the old wording reached a person and told them nothing they could act on.
    """
    umber, fern42 = tenants
    fern42_headers = auth_headers(fern42_user)

    # A Fern42 campaign, offered a Fern42 mailbox — and it works.
    await _subscriber(db, fern42.id, "t-agree@example.com")
    campaign = await _campaign(db, fern42.id)

    offered = await client.get(
        f"/api/v1/marketing/campaigns/sending-accounts?campaign={campaign.id}",
        headers=fern42_headers,
    )
    assert offered.status_code == 200, offered.text
    keys = [a["key"] for a in offered.json()]
    assert keys, "the fixture mailbox must be offered for its own company"

    for key in keys:
        accepted = await client.post(
            f"/api/v1/marketing/campaigns/{campaign.id}/test",
            headers=fern42_headers,
            json={"account_key": key, "to_email": "t-agree@example.com"},
        )
        assert accepted.status_code == 200, (
            f"'{key}' was offered for this campaign and then refused: {accepted.text}"
        )

    # The list is scoped to the CAMPAIGN, not to whoever is asking. `admin_user`
    # works in Umber and still gets Fern42's mailbox for a Fern42 campaign.
    from_umber = await client.get(
        f"/api/v1/marketing/campaigns/sending-accounts?campaign={campaign.id}",
        headers=auth_headers(admin_user),
    )
    assert from_umber.status_code == 200, from_umber.text
    assert [a["key"] for a in from_umber.json()] == keys, (
        "the answer must follow the campaign's company, not the caller's active one"
    )

    # And a mailbox of the other company is refused, by name.
    umber_campaign = await _campaign(db, umber.id)
    refused = await client.post(
        f"/api/v1/marketing/campaigns/{umber_campaign.id}/test",
        headers=auth_headers(admin_user),
        json={"account_key": sending_account, "to_email": "t-agree@example.com"},
    )
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert umber.display_name in detail, "the message must name the company"
    assert "/marketing/" not in detail, "an API path is not something a person can act on"


@pytest.mark.asyncio
async def test_a_hidden_mailbox_leaves_the_mail_module_but_not_the_newsletter(
    client: AsyncClient, session_factory, fern42_user, sending_account
):
    """The flag hides a mailbox from the Mail module and from NOTHING else.

    Both halves are the test. Hiding it in `visible_accounts()` instead would
    have looked equally "done" and would have taken the mailbox away from the
    one feature it was created for — the newsletter's own sender picker reads
    that function.

    ⚠️ `active = False` is the trap this flag exists to avoid: it would hide the
    mailbox from `get_mail_accounts()` altogether, so `POST /send` could no
    longer resolve it and would answer 422.
    """
    from app.models.mail_account import MailAccountConfig

    headers = auth_headers(fern42_user)

    before = await client.get("/api/v1/mail/accounts", headers=headers)
    assert before.status_code == 200, before.text
    assert sending_account in [a["account_key"] for a in before.json()]

    async with session_factory() as s:
        config = (
            await s.exec(
                select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
            )
        ).first()
        config.hidden_in_mail_module = True
        s.add(config)
        await s.commit()

    after = await client.get("/api/v1/mail/accounts", headers=headers)
    assert sending_account not in [a["account_key"] for a in after.json()], (
        "a hidden mailbox must not be selectable as a sender in the mail composer"
    )

    # ... and the newsletter still finds it.
    senders = await client.get(
        "/api/v1/marketing/campaigns/sending-accounts", headers=headers
    )
    assert senders.status_code == 200, senders.text
    assert sending_account in [a["key"] for a in senders.json()], (
        "hiding it in visible_accounts() would break the feature it exists for"
    )

    # The settings screen still shows it — a mailbox you cannot find is one you
    # cannot un-hide.
    manage = await client.get(
        "/api/v1/mail/accounts/manage?scope=company", headers=auth_headers(fern42_user)
    )
    if manage.status_code == 200:  # needs role=admin; fern42_user may not be one
        keys = {a["account_key"]: a for a in manage.json()}
        assert keys[sending_account]["hidden_in_mail_module"] is True


@pytest.mark.asyncio
async def test_masking_is_a_rule_not_an_example():
    """Short local parts are replaced whole; the domain always stays."""
    from app.api.v1.newsletter_public import mask_email

    # 6 characters: first + four stars + last. Counted, not guessed — the first
    # version of this test asserted five stars and the code was right.
    assert mask_email("tobias@example.com") == "t****s@example.com"
    assert mask_email("ab@example.com") == "***@example.com"
    assert mask_email("a@example.com") == "***@example.com"
    assert mask_email("abc@example.com") == "a*c@example.com"
    assert mask_email("broken") == "***"


@pytest.mark.asyncio
async def test_the_channel_and_tenant_of_a_campaign_are_not_client_chosen(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user
):
    """Neither the company nor the channel can be named in the body.

    Same rule as the subscriber POST: an implied company on a table that decides
    who gets written to is the thing that goes wrong quietly. `extra="forbid"`
    is what enforces it.
    """
    fern42 = clean_list
    response = await client.post(
        "/api/v1/marketing/campaigns",
        headers=auth_headers(fern42_user),
        json={"subject_en": "x", "body_en": "", "body_de": "", "tenant_id": 1},
    )
    assert response.status_code == 422
    channel = (
        await db.exec(
            select(NewsletterChannel).where(NewsletterChannel.tenant_id == fern42.id)
        )
    ).first()
    assert channel is not None


# ═════════════════════════════════════════════════════════════════════════════
# Session MK-3 — the newsletter gets its face and its handling
#
# Ten gates. Three of them guard against a GREEN failure rather than a red one
# and are worth naming here:
#
#   T-C2   the negative half. "No mail-sized logo means NO image" passes
#          trivially if the whole `<img>` block is broken, so the positive half
#          runs against a company that HAS one, in the same test.
#   T-C8   a clone must carry no ledger. `model_copy` would produce a campaign
#          that looks right in every field this test could read except the one
#          it actually checks — the row count behind it.
#   T-C10  the draft's mailbox must run through the SAME check as the send. A
#          second, laxer check would let a draft store a mailbox that
#          `POST /send` refuses, which is PR #140 one level down.
# ═════════════════════════════════════════════════════════════════════════════


@pytest.fixture
async def fern42_particulars(db: AsyncSession, tenants):
    """Give Fern42 the footer particulars, and put them back afterwards.

    The shared `tenants` fixture creates the two companies without
    `legal_name`, `physical_address` or `logo_path` — so a test that needs them
    sets them itself, and RESTORES them, because that fixture outlives it.

    The values are invented and have the form the live ones have.
    `logo_path` points at the invoice asset; what the mail uses is its
    `-email.png` sibling, which is checked in beside it.

    ⚠️ **Re-loaded through `db` by id, never mutated on the instance `tenants`
    hands over.** That one belongs to conftest's `fixture_session`, and
    `db.add()` on it raises "already attached to session". Loading it here also
    settles the reading side: `company_for` calls `session.get(Tenant, …)`, so
    the change has to be in THIS session's identity map or the test would read
    the old row back.
    """
    _, shared = tenants
    fern42 = await db.get(Tenant, shared.id)
    before = (fern42.legal_name, fern42.physical_address, fern42.logo_path)
    # NI-2 b: the logo files left the image (`app/static/logos/`), so the test
    # writes its own pair into the data volume, the way an upload would. A
    # random name, so a parallel or left-over file can never be mistaken for it.
    logo_path = _write_test_logo_pair(f"test-fern42-{uuid.uuid4().hex[:8]}")
    fern42.legal_name = "FERN 42 (PTY) LTD"
    fern42.physical_address = "100 Sample St, Riverbend Heights, 9999"
    fern42.logo_path = logo_path
    db.add(fern42)
    await db.commit()
    yield fern42
    fern42.legal_name, fern42.physical_address, fern42.logo_path = before
    db.add(fern42)
    await db.commit()
    branding.remove_logo_files(logo_path)


def _write_test_logo_pair(stem: str, *, with_mail: bool = True) -> str:
    """A real JPEG under `branding.LOGOS_DIR`, plus its `-email.png` sibling
    unless `with_mail=False`. Returns the stored path (`logos/<stem>.jpg`)."""
    from io import BytesIO

    from PIL import Image

    branding.LOGOS_DIR.mkdir(parents=True, exist_ok=True)
    buf = BytesIO()
    Image.new("RGB", (60, 30), (255, 166, 48)).save(buf, "JPEG")
    (branding.LOGOS_DIR / f"{stem}.jpg").write_bytes(buf.getvalue())
    path = f"{branding.LOGOS_URL_PREFIX}{stem}.jpg"
    if with_mail:
        buf = BytesIO()
        Image.new("RGBA", (36, 18), (255, 166, 48, 255)).save(buf, "PNG")
        (branding.LOGOS_DIR / f"{stem}{branding.MAIL_SUFFIX}.png").write_bytes(buf.getvalue())
    return path


@pytest.fixture
async def umber_sending_account(session_factory, tenants):
    """A mailbox Umber Works can send through, for the company-switch gates.

    `conftest.sending_account` builds one for Fern42 only. T-C9 moves a draft
    BETWEEN the two, and since MK-3 the destination needs a mailbox as well as
    a list — so the test needs both halves on both companies.

    Torn down for the same reason the Fern42 one is: `generate_key` counts
    across every account, so a row left behind shifts the key another test
    asserts on.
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
            address="news@umber.test",
            display_name="Umber Works",
            smtp_host="smtp.umber.test",
            smtp_port=465,
            smtp_user="news@umber.test",
            smtp_password_enc=encrypt_secret("s3cret"),
            active=True,
        )
        s.add(config)
        await s.commit()
        await s.refresh(config)
        config_id = config.id
    try:
        yield key
    finally:
        async with session_factory() as s:
            row = await s.get(MailAccountConfig, config_id)
            if row is not None:
                await s.delete(row)
                await s.commit()


def _account(**overrides):
    """A `MailAccount` built by hand, for the gates that only read headers.

    Cheaper and clearer than a database row where the test cares about exactly
    two fields — and it is the same dataclass the send path receives, so a field
    renamed on it breaks this too rather than passing silently.
    """
    from app.services.mail_accounts import MailAccount

    defaults = dict(
        key="fern42-2",
        tenant_name="fern42",
        address="newsletter@fern42.test",
        display_name="Fern42 Newsletter",
        imap_host="", imap_port=993, imap_user="", imap_password="",
        smtp_host="smtp.fern42.test", smtp_port=465,
        smtp_user="newsletter@fern42.test", smtp_password="s3cret",
    )
    defaults.update(overrides)
    return MailAccount(**defaults)


# ── T-C1 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_c1_the_footer_carries_the_company_and_its_address(
    db: AsyncSession, clean_list, fern42_particulars,
):
    """The built mail names the company of the CAMPAIGN, with its postal address.

    Goes red the moment somebody hard-codes the footer — and then an Umber
    campaign would carry Fern42's address, which is the failure mode that makes
    this worth a gate rather than a glance at the preview.

    The postal address is the part that is not cosmetic: a reachable postal
    address is the customary mandatory particular on commercial mail.
    [VERIFY — external norm, not evidenced in this repo.]
    """
    fern42 = fern42_particulars
    campaign = await _campaign(db, fern42.id)
    company = await newsletter.company_for(db, fern42.id)
    msg, _ = newsletter.build_message(
        campaign,
        newsletter.Recipient(
            email="t-c1@example.com", first_name="", language_at_send="both"
        ),
        _account(),
        None,
        company,
    )
    html = html_of(msg)

    assert "FERN 42 (PTY) LTD" in html
    assert "100 Sample St, Riverbend Heights, 9999" in html
    # The mailbox's own display name is deliberately GONE from the footer
    # (the operator, 2026-08-18): the footer is the formal particular, and stacking
    # "Fern42 Newsletter" over "FERN 42 (PTY) LTD" is one sender with two names.
    assert "Fern42 Newsletter" not in html, (
        "the footer names the company, not the mailbox — see render_html"
    )


@pytest.mark.asyncio
async def test_c1b_the_legal_name_wins_but_the_display_name_is_the_fallback(
    db: AsyncSession, tenants,
):
    """`legal_name` where set, else `display_name`.

    Both are populated on both companies today, so the fallback is a bolt rather
    than the normal path — asserted anyway, because an untested fallback is how a
    company created later ends up with a blank line where its name goes.
    """
    _, shared = tenants
    fern42 = await db.get(Tenant, shared.id)  # this session's own instance
    before = fern42.legal_name
    fern42.legal_name = None
    db.add(fern42)
    await db.commit()
    try:
        company = await newsletter.company_for(db, fern42.id)
        assert company.name == "Fern42 (Pty) Ltd"
    finally:
        fern42.legal_name = before
        db.add(fern42)
        await db.commit()


# ── T-C2 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_c2_the_logo_is_absolute_and_absent_without_a_mail_version(
    db: AsyncSession, tenants, clean_list, fern42_particulars, monkeypatch,
):
    """Both halves, in one test, because each covers the other's blind spot.

    POSITIVE — Fern42 has a `-email.png` beside its invoice logo, so the mail
    carries an `<img>` whose `src` starts with the CONFIGURED base and not with
    `/`. A relative src in a mail never loads: there is no page for it to be
    relative to.

    NEGATIVE — Umber Works has no mail-sized logo (the operator, 2026-08-18: Fern42
    only). Its mail then carries NO image at all, rather than falling back to the
    108 KB invoice asset. On its own that assertion would also pass if the whole
    block were broken, which is why the positive half runs beside it.
    """
    monkeypatch.setattr(settings, "frontend_base_url", "https://erp.example.test")
    shared_umber, _ = tenants
    fern42 = fern42_particulars
    umber = await db.get(Tenant, shared_umber.id)  # this session's own instance
    recipient = newsletter.Recipient(
        email="t-c2@example.com", first_name="", language_at_send="both"
    )

    campaign = await _campaign(db, fern42.id)
    msg, _ = newsletter.build_message(
        campaign, recipient, _account(), None,
        await newsletter.company_for(db, fern42.id),
    )
    html = html_of(msg)
    mail_path = branding.mail_sibling(fern42.logo_path)
    assert f'src="https://erp.example.test/media/{mail_path}"' in html, html
    assert 'src="/' not in html, "a relative src in a mail never loads"

    before = umber.logo_path
    # An invoice logo WITHOUT a mail sibling — Umber's real situation.
    umber_logo = _write_test_logo_pair(f"test-umber-{uuid.uuid4().hex[:8]}", with_mail=False)
    umber.logo_path = umber_logo
    db.add(umber)
    await db.commit()
    try:
        umber_campaign = await _campaign(db, umber.id)
        msg2, _ = newsletter.build_message(
            umber_campaign, recipient, _account(), None,
            await newsletter.company_for(db, umber.id),
        )
        assert "<img" not in html_of(msg2), (
            "no mail-sized logo means no image — never the full-size one, which "
            "is 108 KB in front of every recipient"
        )
    finally:
        umber.logo_path = before
        db.add(umber)
        await db.commit()
        await db.exec(
            sa_delete(NewsletterCampaign).where(
                NewsletterCampaign.tenant_id == umber.id
            )
        )
        await db.commit()
        branding.remove_logo_files(umber_logo)


# ── T-C4 ─────────────────────────────────────────────────────────────────────
#
# T-C3 is not a test of its own. It is the promise that
# `test_b8_the_preview_is_the_same_function_as_the_send` stays UNTOUCHED — and it
# did: that gate drives the preview through the API and the mail through the job,
# so neither of the changed signatures appears anywhere in it.


@pytest.mark.asyncio
async def test_c4_reply_to_is_written_only_where_the_mailbox_carries_one(
    db: AsyncSession, clean_list, fern42_particulars,
):
    """Set → the header is there. Not set → the header is ABSENT, not empty.

    An empty `Reply-To` is worse than none: a client that honours it replies to
    nowhere. `EmailMessage` answers None for a header that was never added, so
    `is None` is the real assertion and `== ""` would be the wrong one.
    """
    fern42 = fern42_particulars
    campaign = await _campaign(db, fern42.id)
    recipient = newsletter.Recipient(
        email="t-c4@example.com", first_name="", language_at_send="both"
    )
    company = await newsletter.company_for(db, fern42.id)

    with_reply, _ = newsletter.build_message(
        campaign, recipient, _account(reply_to="info@fern42.test"), None, company
    )
    assert with_reply["Reply-To"] == "info@fern42.test"

    without, _ = newsletter.build_message(
        campaign, recipient, _account(), None, company
    )
    assert without["Reply-To"] is None, (
        "no Reply-To at all, never an empty one — a client honouring an empty "
        "header replies to nowhere"
    )


@pytest.mark.asyncio
async def test_c4b_send_mail_honours_reply_to_too(
    db: AsyncSession, tenants, fern42_user, monkeypatch,
):
    """The other half of the decision (the operator, 2026-08-18): the column hangs on
    the MAILBOX, so both sending paths read it.

    Practically without consequence today — only the newsletter mailbox carries
    a value, and nothing else sends from it. What it buys is that the column
    means one thing rather than two, which is what stops a later session
    building a second check with a different meaning.
    """
    _, fern42 = tenants
    captured: list[EmailMessage] = []
    monkeypatch.setattr(
        mail_smtp, "_deliver", lambda account, msg: captured.append(msg)
    )

    await mail_smtp.send_mail(
        db,
        _account(reply_to="info@fern42.test"),
        fern42_user,
        fern42.id,
        ["t-c4b@example.com"],
        "Subject",
        "<p>Body</p>",
    )
    assert captured[0]["Reply-To"] == "info@fern42.test"

    captured.clear()
    await mail_smtp.send_mail(
        db, _account(), fern42_user, fern42.id,
        ["t-c4b@example.com"], "Subject", "<p>Body</p>",
    )
    assert captured[0]["Reply-To"] is None


# ── T-C5 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_c5_list_unsubscribe_carries_both_routes_and_still_no_one_click(
    db: AsyncSession, clean_list, fern42_particulars,
):
    """Two values, https first, `mailto:` second — and no `List-Unsubscribe-Post`.

    The order is the preference order RFC 2369 reads: https leads because it is
    the better route when it works. The `mailto:` covers the reboot window, any
    unplanned outage, and the reader whose client drives its unsubscribe button
    through mail.

    The last assertion INHERITS T-B6 and must stay green: one-click needs an
    unprotected POST, which brings back exactly the link-scanner problem the
    GET/POST split exists to solve.
    """
    fern42 = fern42_particulars
    campaign = await _campaign(db, fern42.id)
    msg, _ = newsletter.build_message(
        campaign,
        newsletter.Recipient(
            email="t-c5@example.com", first_name="", language_at_send="both"
        ),
        _account(reply_to="info@fern42.test"),
        "tok-c5",
        await newsletter.company_for(db, fern42.id),
    )
    header = msg["List-Unsubscribe"]
    values = [v.strip() for v in header.split(",")]

    assert len(values) == 2, header
    assert values[0] == "<" + newsletter.unsubscribe_url("tok-c5") + ">"
    assert values[0].startswith("<http"), "the https route leads"
    assert values[1] == "<mailto:info@fern42.test?subject=unsubscribe>"
    assert msg["List-Unsubscribe-Post"] is None, (
        "one-click needs an unprotected POST — the whole reason for the GET/POST "
        "split"
    )
    # The visible line in the footer is the half that helps a person whose click
    # just failed, and it names the same route the header carries.
    assert "or simply reply to this mail" in html_of(msg)


@pytest.mark.asyncio
async def test_c5b_the_mail_route_falls_back_to_the_mailbox_address(
    db: AsyncSession, clean_list, fern42_particulars,
):
    """No `reply_to` → the `mailto:` uses the mailbox's own address.

    Never a literal. Hard-coding `info@fern42.example` would be a second place
    that has to be right, and Umber's first campaign would then send Fern42's
    address to Umber's readers.
    """
    fern42 = fern42_particulars
    campaign = await _campaign(db, fern42.id)
    msg, _ = newsletter.build_message(
        campaign,
        newsletter.Recipient(
            email="t-c5b@example.com", first_name="", language_at_send="both"
        ),
        _account(address="solo@fern42.test"),
        "tok-c5b",
        await newsletter.company_for(db, fern42.id),
    )
    assert "<mailto:solo@fern42.test?subject=unsubscribe>" in msg["List-Unsubscribe"]


# ── T-C7 ─────────────────────────────────────────────────────────────────────
#
# T-C6 is not a test of its own either: it is the `weekly_digest` assertion
# added to `test_b13_the_newsletter_job_is_registered`, where the other four
# jobs already live.


@pytest.fixture
async def as_umber(db: AsyncSession, tenants, fern42_user):
    """Point `fern42_user` at Umber Works, and put it back afterwards.

    The user already holds both companies (`grant_full_access` in conftest), so
    only the ACTIVE one moves. Restored because the fixture is session-scoped
    and every other test in this file assumes Fern42.

    Umber's list is wiped as well: `clean_list` only clears Fern42, and a
    subscriber some other module's test left on Umber would turn "no
    subscribers" into a pass or a fail depending on execution order.

    ⚠️ Loaded through `db` by id for the same reason `fern42_particulars` is:
    the instance conftest hands over belongs to `fixture_session`, and `db.add`
    on it raises.
    """
    shared_umber, _ = tenants
    umber = await db.get(Tenant, shared_umber.id)
    await _wipe(db, umber.id)
    user = await db.get(User, fern42_user.id)
    before = user.default_tenant_id
    user.default_tenant_id = umber.id
    db.add(user)
    await db.commit()
    yield umber
    user.default_tenant_id = before
    db.add(user)
    await db.commit()
    await _wipe(db, umber.id)


@pytest.mark.asyncio
async def test_c7_a_company_without_a_list_gets_no_campaign(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, as_umber,
    umber_sending_account,
):
    """422, naming the company and saying what to do about it.

    The occasion is measured: on 2026-08-17 the operator created a campaign under
    Umber Works, switched to Fern42, was offered `newsletter@fern42.example` and
    got a 422 at the send. The campaign could never have reached anybody — Umber
    has no subscribers at all.

    The message has to be one a person can act on, which is the correction
    `_resolve_account` already records: naming an API path reached a real person
    on production and told them nothing.

    Counter-check with a subscriber → 201, so this cannot pass by refusing
    everything.
    """
    umber = as_umber
    headers = auth_headers(fern42_user)
    body = {"subject_en": "T-C7", "body_en": "", "body_de": ""}

    refused = await client.post("/api/v1/marketing/campaigns", headers=headers, json=body)
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert "Umber Works (Pty) Ltd" in detail, detail
    assert "active company" in detail.lower(), detail

    await _subscriber(db, umber.id, "t-c7@example.com")
    accepted = await client.post(
        "/api/v1/marketing/campaigns", headers=headers, json=body
    )
    assert accepted.status_code == 201, accepted.text


@pytest.mark.asyncio
async def test_c7b_a_company_without_a_sending_mailbox_gets_no_campaign_either(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, as_umber,
):
    """The second half of the rule, and it is deliberate rather than incidental.

    A company with a list but no mailbox produces a campaign that cannot leave
    the building: `POST /send` refuses it at `_resolve_account`. Refusing here
    costs one step; refusing at the end costs a written newsletter and the hunt
    for why.

    Note the fixtures: `umber_sending_account` is NOT among them, which is the
    whole point of this test — and the subscriber IS created, so the first half
    of the rule cannot be what answers.
    """
    umber = as_umber
    await _subscriber(db, umber.id, "t-c7b@example.com")
    refused = await client.post(
        "/api/v1/marketing/campaigns",
        headers=auth_headers(fern42_user),
        json={"subject_en": "T-C7b", "body_en": "", "body_de": ""},
    )
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert "Umber Works (Pty) Ltd" in detail, detail
    assert "mailbox" in detail.lower(), detail


# ── T-C8 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_c8_a_clone_is_a_draft_with_no_past(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """Cloned from a SENT campaign — the main case, "last month's as a template".

    Same subject and same bodies; everything that records a RUN is reset, and
    there is no ledger behind it. Goes red the moment somebody duplicates the
    row with `model_copy`, which would carry the status, both timestamps, the
    account key and — through the campaign id — the ledger of the campaign it
    was copied from.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-c8@example.com")
    source = await _campaign(
        db, fern42.id, subject_en="T-C8 original", body_en="<p>en</p>", body_de="<p>de</p>"
    )
    await _start(client, headers, source.id, sending_account)
    await run_job()
    await db.refresh(source)
    assert source.status == "sent", "the interesting case is cloning a SENT campaign"
    assert len(await _rows(db, source.id)) == 1

    response = await client.post(
        f"/api/v1/marketing/campaigns/{source.id}/clone", headers=headers
    )
    assert response.status_code == 201, response.text
    clone = response.json()

    assert clone["id"] != source.id
    assert clone["subject_en"] == "T-C8 original", "no automatic 'Copy of' prefix"
    assert clone["body_en"] == "<p>en</p>"
    assert clone["body_de"] == "<p>de</p>"
    assert clone["tenant_id"] == fern42.id
    assert clone["channel_id"] == source.channel_id

    assert clone["status"] == "draft"
    assert clone["started_at"] is None
    assert clone["finished_at"] is None
    assert clone["sent_from_account_key"] is None
    assert await _rows(db, clone["id"]) == [], (
        "a clone has never written to anybody — a copied ledger would claim it had"
    )


# ── T-C9 ─────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_c9_moving_a_draft_drags_the_channel_and_the_mailbox_along(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    umber_sending_account, tenants,
):
    """Company A → B: the channel becomes B's, the mailbox is cleared, the
    recipient estimate is B's.

    Each of the three is a real fault if it is missed. A channel belongs to a
    company, so a draft still pointing at A's would have a recipient set spread
    across two companies; A's mailbox would be refused by `POST /send`; and an
    estimate left over from A is a number the send will not keep.
    """
    umber, fern42 = tenants
    headers = auth_headers(fern42_user)
    await _wipe(db, umber.id)
    try:
        await _subscriber(db, fern42.id, "t-c9-a@example.com")
        await _subscriber(db, umber.id, "t-c9-b1@example.com")
        await _subscriber(db, umber.id, "t-c9-b2@example.com")

        created = await client.post(
            "/api/v1/marketing/campaigns",
            headers=headers,
            json={"subject_en": "T-C9", "body_en": "", "body_de": ""},
        )
        assert created.status_code == 201, created.text
        campaign_id = created.json()["id"]
        assert created.json()["recipient_estimate"] == 1

        # Choose Fern42's mailbox first, so the move has something to clear.
        chosen = await client.patch(
            f"/api/v1/marketing/campaigns/{campaign_id}",
            headers=headers,
            json={"sent_from_account_key": sending_account},
        )
        assert chosen.status_code == 200, chosen.text
        assert chosen.json()["sent_from_account_key"] == sending_account

        moved = await client.patch(
            f"/api/v1/marketing/campaigns/{campaign_id}",
            headers=headers,
            json={"tenant_id": umber.id},
        )
        assert moved.status_code == 200, moved.text
        result = moved.json()

        assert result["tenant_id"] == umber.id
        umber_channel = await ensure_default_channel(db, umber.id)
        assert result["channel_id"] == umber_channel.id, (
            "a channel belongs to a company — a draft left on the old one would "
            "have a recipient set spread across two"
        )
        assert result["sent_from_account_key"] is None, (
            "the old company's mailbox must not survive the move"
        )
        assert result["recipient_estimate"] == 2
    finally:
        await _wipe(db, umber.id)


@pytest.mark.asyncio
async def test_c9b_a_draft_cannot_be_moved_to_a_company_without_a_list(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    tenants,
):
    """The move is not the way around the rule `POST /campaigns` enforces.

    Without this, the recipe would be: create under a company that qualifies,
    then move the draft to one that does not.
    """
    umber, fern42 = tenants
    headers = auth_headers(fern42_user)
    await _wipe(db, umber.id)
    try:
        await _subscriber(db, fern42.id, "t-c9b@example.com")
        created = await client.post(
            "/api/v1/marketing/campaigns",
            headers=headers,
            json={"subject_en": "T-C9b", "body_en": "", "body_de": ""},
        )
        assert created.status_code == 201, created.text

        refused = await client.patch(
            f"/api/v1/marketing/campaigns/{created.json()['id']}",
            headers=headers,
            json={"tenant_id": umber.id},
        )
        assert refused.status_code == 422, refused.text
        assert "Umber Works (Pty) Ltd" in refused.json()["detail"]
    finally:
        await _wipe(db, umber.id)


# ── T-C10 ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_c10_the_chosen_sender_survives_closing_the_dialog(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    umber_sending_account, tenants,
):
    """`PATCH` stores it, a fresh `GET` still has it — and a mailbox of the wrong
    company is refused with the SAME check the send uses, not a second one.

    Until MK-3 the composer held the choice in local state and only `POST /send`
    wrote it, so closing the dialog and reopening it lost the selection.

    The second half is the one that matters more: a draft carrying a mailbox the
    send would reject is the failure of PR #140 rebuilt one level down.
    """
    _, fern42 = tenants
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-c10@example.com")
    created = await client.post(
        "/api/v1/marketing/campaigns",
        headers=headers,
        json={"subject_en": "T-C10", "body_en": "", "body_de": ""},
    )
    assert created.status_code == 201, created.text
    campaign_id = created.json()["id"]
    assert created.json()["sent_from_account_key"] is None

    saved = await client.patch(
        f"/api/v1/marketing/campaigns/{campaign_id}",
        headers=headers,
        json={"sent_from_account_key": sending_account},
    )
    assert saved.status_code == 200, saved.text

    reloaded = await client.get(
        f"/api/v1/marketing/campaigns/{campaign_id}", headers=headers
    )
    assert reloaded.status_code == 200, reloaded.text
    assert reloaded.json()["sent_from_account_key"] == sending_account

    # Umber's mailbox on a Fern42 campaign — the same 422 `POST /send` gives,
    # produced by the same `_resolve_account`.
    refused = await client.patch(
        f"/api/v1/marketing/campaigns/{campaign_id}",
        headers=headers,
        json={"sent_from_account_key": umber_sending_account},
    )
    assert refused.status_code == 422, refused.text

    unchanged = await client.get(
        f"/api/v1/marketing/campaigns/{campaign_id}", headers=headers
    )
    assert unchanged.json()["sent_from_account_key"] == sending_account, (
        "a refused choice must not have half-written itself"
    )


# ── 6.4 and 6.5 ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_deleting_a_draft_already_worked_and_still_only_for_a_draft(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """MK-3 6.4 was a CHECK, not a build: `DELETE /campaigns/{id}` already
    existed and was already draft-only. Written down rather than passed over in
    silence, because "nothing to do" is only worth anything if somebody looked.

    `test_a_started_campaign_can_no_longer_be_edited_or_deleted` covers the 409
    from the other direction; this covers the 204 and that the row is gone.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-del@example.com")
    campaign = await _campaign(db, fern42.id)

    response = await client.delete(
        f"/api/v1/marketing/campaigns/{campaign.id}", headers=headers
    )
    assert response.status_code == 204, response.text

    # ⚠️ Read through a session of its OWN. `db` created this campaign, so
    # `db.get` answers out of its identity map and would hand the row back as if
    # nothing had happened — the same trap `_rows` and the `run_job` fixture
    # already describe from the other side.
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as fresh:
        assert await fresh.get(NewsletterCampaign, campaign.id) is None


@pytest.mark.asyncio
async def test_the_newsletter_mailbox_is_offered_first(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    session_factory, tenants,
):
    """The dedicated campaign mailbox leads the list (the operator, 2026-08-18).

    ⚠️ **This is a measured defect, not a preference.** The list came back in
    `mail_accounts.id` order, and the composer seeds its picker from the first
    entry when a draft has no mailbox yet. On production that first entry was
    `info@fern42.example` (id 2), not `newsletter@fern42.example` (id 4) — so the
    default sender of a newsletter was the address the invoices go out on, and
    `PATCH` then froze it onto the draft without anybody having chosen.

    The signal is `hidden_in_mail_module`: a mailbox kept out of everyday mail
    is one that exists to send campaigns. That is the column's whole argument
    (models/mail_account.py), read here in the other direction.

    The fixture mailbox is deliberately created SECOND and flagged, so a test
    that passed only because of insertion order would fail.
    """
    from app.core.secrets import encrypt_secret
    from app.models.mail_account import MailAccountConfig
    from app.services import mail_accounts as registry

    _, fern42 = tenants
    async with session_factory() as s:
        key = await registry.generate_key(
            s, scope="company", tenant=fern42, owner_user_id=None
        )
        config = MailAccountConfig(
            key=key,
            scope="company",
            tenant_id=fern42.id,
            address="campaigns@fern42.test",
            display_name="Fern42 Campaigns",
            smtp_host="smtp.fern42.test",
            smtp_port=465,
            smtp_user="campaigns@fern42.test",
            smtp_password_enc=encrypt_secret("s3cret"),
            active=True,
            hidden_in_mail_module=True,
        )
        s.add(config)
        await s.commit()
        await s.refresh(config)
        config_id = config.id
    try:
        await _subscriber(db, fern42.id, "t-order@example.com")
        created = await client.post(
            "/api/v1/marketing/campaigns",
            headers=auth_headers(fern42_user),
            json={"subject_en": "T-order", "body_en": "", "body_de": ""},
        )
        assert created.status_code == 201, created.text

        listed = await client.get(
            "/api/v1/marketing/campaigns/sending-accounts"
            f"?campaign={created.json()['id']}",
            headers=auth_headers(fern42_user),
        )
        assert listed.status_code == 200, listed.text
        keys = [a["key"] for a in listed.json()]
        assert len(keys) >= 2, "the point of this gate needs a second mailbox"
        assert keys[0] == key, (
            f"the campaign mailbox must lead the list, got {keys} — the composer "
            f"seeds its picker from the first entry"
        )

        # And the composer can tell them apart, which is what drives the warning
        # when somebody picks an everyday mailbox anyway.
        by_key = {a["key"]: a["hidden_in_mail_module"] for a in listed.json()}
        assert by_key[key] is True
        assert by_key[sending_account] is False
    finally:
        async with session_factory() as s:
            row = await s.get(MailAccountConfig, config_id)
            if row is not None:
                await s.delete(row)
                await s.commit()


@pytest.mark.asyncio
async def test_an_image_in_the_body_survives_into_the_built_mail(
    db: AsyncSession, clean_list, fern42_particulars,
):
    """A photograph pasted into the composer reaches the recipient (MK-3
    feedback, 2026-08-18).

    The images live on `fern42.example`, not on our box — the operator already uploads
    them there for the gallery and the blog, and that host stays up through our
    04:30 reboot and any outage. A mail can be opened years later; the image had
    better not depend on us.

    ⚠️ **This gate exists because the failure would be SILENT.** The body is
    passed through with `| safe`, and `placeholders.render(escape_html=True)`
    escapes only the substituted VALUES, not the surrounding text — the template
    says so explicitly. The day somebody adds body sanitising (the Brevo
    campaign import needs it, and that is on the list), the natural naive
    implementation strips `<img>` and nobody finds out until a newsletter goes
    out with holes where the photographs were.

    The `width` attribute is asserted too: Outlook renders through Word and
    ignores `max-width` on images, so without it a 2000px photograph breaks the
    600px body for exactly the readers least likely to report it.
    """
    fern42 = fern42_particulars
    photo = (
        '<p><img src="https://fern42.example/wp-content/uploads/2026/08/'
        'ridge-1024x768.jpg" alt="ridge" width="552"></p>'
    )
    campaign = await _campaign(db, fern42.id, body_en=photo)
    msg, _ = newsletter.build_message(
        campaign,
        newsletter.Recipient(
            email="t-img@example.com", first_name="", language_at_send="both"
        ),
        _account(),
        None,
        await newsletter.company_for(db, fern42.id),
    )
    html = html_of(msg)

    assert "ridge-1024x768.jpg" in html, (
        "the body is passed through with | safe — if this fails, something "
        "started sanitising it"
    )
    assert 'alt="ridge"' in html, (
        "the alt is derived from the file name and carries into the mail — it "
        "is what a reader with images blocked actually sees"
    )
    assert 'width="552"' in html, "Outlook ignores max-width on images"


@pytest.mark.asyncio
async def test_the_recipient_list_shows_and_does_not_touch(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user,
):
    """MK-3 6.5. The same `_recipients` the estimate and the send use — so it
    obeys BOTH status axes rather than a third definition of who counts.

    Read-only by decision (the operator, 2026-08-17): a per-campaign exception list
    would be a second definition of "who gets written to" beside the two axes,
    and the two would part company.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-r-in@example.com", first_name="Ada")
    await _subscriber(db, fern42.id, "t-r-out@example.com", status="unsubscribed")
    await _subscriber(
        db, fern42.id, "t-r-off@example.com", subscription="unsubscribed"
    )
    campaign = await _campaign(db, fern42.id)

    response = await client.get(
        f"/api/v1/marketing/campaigns/{campaign.id}/recipients", headers=headers
    )
    assert response.status_code == 200, response.text
    rows = response.json()
    assert [r["email"] for r in rows] == ["t-r-in@example.com"], (
        "both axes, as `_recipients` documents — the global status AND the "
        "per-channel subscription"
    )
    assert rows[0]["first_name"] == "Ada"
    assert rows[0]["language"] == "both"


# ── T-B18 (BLOG-4) ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_b18_a_send_is_refused_when_a_language_it_renders_has_no_text(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
):
    """An empty body for a language this run WOULD render is a 422, not a send.

    ⚠️ **This gap was open until BLOG-4 and it could reach a reader.**
    `CampaignIn` defaults both bodies to `""`, `PATCH` accepts an empty one, and
    nothing between the composer and the SMTP handoff looked. What
    `render_html` does with an empty German half is not "send the English
    version": it sends the masthead, the subject as a heading, a horizontal
    rule, the label "Deutsch", and nothing underneath.

    Nobody had hit it because a person writing a campaign by hand fills both
    boxes. BLOG-4 changes that arithmetic — a campaign generated from material
    starts with `body_de = ""` by decision (the operator, 2026-08-29: *"Nur EN
    generieren, DE schreibst du"*), so the empty half became the STARTING state
    of every generated campaign.

    **Three cases, and the middle one is the whole point.** A `both` subscriber
    renders BOTH blocks, so an English-only body is not a smaller mail for them,
    it is a broken one. The third case is what keeps the guard from being a
    blanket rule: a list that reads English only has no missing German body, and
    such a campaign must still go out.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)

    # 0. The PREMISE, measured rather than asserted in prose. If the template
    #    ever learns to omit the divider for an empty half, this guard stops
    #    being necessary and this line is what will say so.
    await _subscriber(db, fern42.id, "t-b18-de@example.com", language="de")
    german_missing = await _campaign(db, fern42.id, body_de="")
    preview = await client.get(
        f"/api/v1/marketing/campaigns/{german_missing.id}", headers=headers
    )
    assert preview.status_code == 200, preview.text
    rendered = preview.json()["preview_html"].split("</style>", 1)[1]
    after_label = rendered.split('class="language-label">Deutsch</p>', 1)
    assert len(after_label) == 2, "the German block is rendered at all"
    assert "<p>" not in after_label[1].split('class="footer"', 1)[0], (
        "an empty German body renders the divider, the label 'Deutsch' and then "
        "the footer — this is the empty mail the guard exists to stop"
    )
    # 1. A `de` reader and no German text.
    refused = await _start(client, headers, german_missing.id, sending_account)
    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert "German" in detail and "empty mail" in detail, detail
    assert (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == german_missing.id
            )
        )
    ).all() == [], "a refusal must leave no ledger rows"

    # 2. A `both` reader and no German text — the case that looks harmless.
    await _subscriber(db, fern42.id, "t-b18-both@example.com", language="both")
    still_refused = await _start(client, headers, german_missing.id, sending_account)
    assert still_refused.status_code == 422, still_refused.text
    assert "German (2 recipients)" in still_refused.json()["detail"], (
        "the count names both the `de` reader and the `both` reader"
    )

    # 3. The same missing half, a list that never renders it. Must go through.
    await _wipe(db, fern42.id)
    await _subscriber(db, fern42.id, "t-b18-en@example.com", language="en")
    english_only = await _campaign(db, fern42.id, body_de="")
    allowed = await _start(client, headers, english_only.id, sending_account)
    assert allowed.status_code == 200, allowed.text


# ── MK-5 ─────────────────────────────────────────────────────────────────────
#
# The subject became two fields and stopped being printed above the body. Four
# gates, and the first is the one that can go green while being wrong: joining
# two halves is easy, deciding WHICH half a given reader gets is the part with a
# rule behind it.


def test_mk5_the_subject_follows_the_readers_language_and_falls_back():
    """T-MK5-1: `subject_for` — three languages, and what an empty half does.

    ⚠️ **The `both` case is the compatibility promise.** 83 of 98 subscribers on
    production carry `('both','unknown')`, and what they received before MK-5 was
    one hand-joined string. Joining the two halves with `SUBJECT_JOINER` gives
    them byte-identical output, which is why the migration could rename rather
    than copy.

    ⚠️ **The fallback is asserted in BOTH directions**, not only the likely one.
    A German-only campaign is legal (the composer does not require English), and
    an `en` reader must then get the German subject rather than a mail whose
    subject line is empty. An empty subject reads as broken, and several clients
    render it as "(no subject)".
    """
    both = NewsletterCampaign(
        tenant_id=1, channel_id=1, subject_en="Autumn", subject_de="Herbst",
        body_en="", body_de="",
    )
    assert newsletter.subject_for(both, "en") == "Autumn"
    assert newsletter.subject_for(both, "de") == "Herbst"
    assert newsletter.subject_for(both, "both") == "Autumn / Herbst"

    english_only = NewsletterCampaign(
        tenant_id=1, channel_id=1, subject_en="Autumn", subject_de="",
        body_en="", body_de="",
    )
    assert newsletter.subject_for(english_only, "de") == "Autumn", "falls back"
    assert newsletter.subject_for(english_only, "both") == "Autumn", (
        "no joiner and no trailing separator when one half is missing"
    )

    german_only = NewsletterCampaign(
        tenant_id=1, channel_id=1, subject_en="", subject_de="Herbst",
        body_en="", body_de="",
    )
    assert newsletter.subject_for(german_only, "en") == "Herbst", "and back again"

    # Whitespace is not a subject. Without the strip, a stray space would defeat
    # both the fallback here and `_assert_subjects_cover` at send time, and the
    # recipient would get a subject line consisting of one space.
    blank = NewsletterCampaign(
        tenant_id=1, channel_id=1, subject_en="   ", subject_de="Herbst",
        body_en="", body_de="",
    )
    assert newsletter.subject_for(blank, "both") == "Herbst"


@pytest.mark.asyncio
async def test_mk5_the_subject_is_the_header_and_no_longer_a_heading(
    db: AsyncSession, clean_list, sending_account,
):
    """T-MK5-2: the mail carries the subject ONCE, in the Subject header.

    the operator, 2026-09-09: *"betreff ist sowohl im betreff als auch ueber dem
    text"*. The shell printed the subject as an `<h1>` from MK-2 Teil B until
    now, so a client showed it in its message list, again at the top of the open
    message, and a third time as the first line of the body.

    ⚠️ **Asserted on `build_message`, not on the template file.** A test that
    grepped the `.jinja` for `<h1>` would pass the day somebody reintroduced the
    subject through a different tag, and would FAIL the day the `h1` style rule
    is legitimately kept — which it is, because a body written in the composer
    may contain one.
    """
    fern42 = clean_list
    campaign = await _campaign(db, fern42.id, subject_en="Autumn", subject_de="Herbst")
    account = await get_account(db, sending_account)
    company = await newsletter.company_for(db, fern42.id)

    msg, _ = newsletter.build_message(
        campaign,
        newsletter.Recipient(
            email="reader@example.com", first_name="", language_at_send="both"
        ),
        account,
        None,
        company,
    )
    assert msg["Subject"] == "Autumn / Herbst"
    html = msg.get_payload()[1].get_payload(decode=True).decode()
    body = html.split("</style>", 1)[1]
    assert "Autumn" not in body and "Herbst" not in body, (
        "the subject must appear in the header and nowhere in the rendered body"
    )
    assert "<h1>" not in body, "no empty heading left behind either"
    # And it is still a mail: both bodies and the footer are untouched.
    assert "Hello from the ridge." in body and "Gruesse vom Berg." in body
    assert "Unsubscribe from this newsletter" in body

    # The per-language switch reaches the header too, not only the bodies.
    german, _ = newsletter.build_message(
        campaign,
        newsletter.Recipient(
            email="de@example.com", first_name="", language_at_send="de"
        ),
        account,
        None,
        company,
    )
    assert german["Subject"] == "Herbst"


@pytest.mark.asyncio
async def test_mk5_a_campaign_with_no_subject_at_all_is_refused_at_send(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
):
    """T-MK5-3: neither subject is a 422; ONE subject is enough.

    ⚠️ **The weaker half is the deliberate half.** The guard refuses only the
    campaign with no subject in either language, not the one whose reached
    language happens to lack its own — because `subject_for` falls back, so such
    a reader gets the wrong language rather than an empty subject line.

    The measured reason for not tightening it: campaign 10 exists on production
    with `subject_de = ''` after the rename, and `retry-failed` puts an old
    campaign back into sending. A guard that turned yesterday's valid campaign
    into an unsendable one would punish the migration rather than catch a
    mistake. Both halves of that decision are pinned here.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-mk5-de@example.com", language="de")

    nothing = await _campaign(db, fern42.id, subject_en="", subject_de="")
    refused = await _start(client, headers, nothing.id, sending_account)
    assert refused.status_code == 422, refused.text
    assert "no subject in either language" in refused.json()["detail"]
    assert (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == nothing.id
            )
        )
    ).all() == [], "a refusal must leave no ledger rows"

    # English only, reaching a German reader. Allowed: they get the English
    # subject, which is exactly what campaign 10 looks like after the migration.
    english_only = await _campaign(db, fern42.id, subject_en="Autumn", subject_de="")
    allowed = await _start(client, headers, english_only.id, sending_account)
    assert allowed.status_code == 200, allowed.text


def test_mk5_the_newsletter_links_can_leave_the_erp_domain(monkeypatch):
    """T-MK5-4: `newsletter_base_url` and `newsletter_logo_url`, and their defaults.

    ⚠️ **The DEFAULT is the important assertion.** Both settings ship empty and
    must then behave exactly as MK-4 did. A setting that silently rewrote 94
    unsubscribe links the moment it was deployed would be worse than the problem
    it addresses.

    The problem, measured on 2026-09-08: campaign 10 went out from
    `newsletter@fern42.example` and GMX filed it as spam. SPF, DKIM and DMARC are
    all in order for that domain; what is not is that every link in the mail, and
    the masthead image, pointed at `erp.product.example` — a domain with no
    mail relationship to the sender and no reputation of its own.

    ⚠️ `frontend_base_url` is asserted to STAY PUT, because it is what the
    password reset, the receipt links and the magic link are built from. Those go
    to people logging in and belong on the ERP's own domain; collapsing the two
    settings would move every one of them onto a marketing hostname.
    """
    monkeypatch.setattr(settings, "frontend_base_url", "https://erp.example.test")
    monkeypatch.setattr(settings, "newsletter_base_url", "")
    monkeypatch.setattr(settings, "newsletter_logo_url", "")
    assert newsletter.unsubscribe_url("tok") == "https://erp.example.test/unsubscribe/tok"
    assert newsletter.preferences_url("tok") == "https://erp.example.test/preferences/tok"

    monkeypatch.setattr(settings, "newsletter_base_url", "https://news.fern42.test/")
    assert newsletter.unsubscribe_url("tok") == "https://news.fern42.test/unsubscribe/tok", (
        "the trailing slash of a hand-typed setting must not double up"
    )
    assert newsletter.preferences_url("tok") == "https://news.fern42.test/preferences/tok"
    assert settings.frontend_base_url == "https://erp.example.test", (
        "the ERP's own links are untouched by the newsletter setting"
    )

    # The logo override wins over the file-on-disk convention, and deliberately
    # does not need that file to exist: it names something in the WordPress
    # media library, on a host that is not ours.
    monkeypatch.setattr(settings, "newsletter_logo_url", "https://fern42.test/logo.png")
    assert newsletter.mail_logo_url("static/logos/nothing-here.jpg") == (
        "https://fern42.test/logo.png"
    )
    monkeypatch.setattr(settings, "newsletter_logo_url", "")
    assert newsletter.mail_logo_url("static/logos/nothing-here.jpg") is None


# ── MK-6: the click route ────────────────────────────────────────────────────

async def test_mk6_a_tracked_link_redirects_and_is_counted_once(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """The link works, the destination comes from the DATABASE, and one fetch
    lands in the ledger.

    The destination assertion is the one that matters: it is what proves the
    route cannot be aimed by whoever holds the URL.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-mk6a@example.com")
    campaign = await _campaign(
        db, fern42.id, body_en='<p><a href="https://fern42.example/book">Book</a></p>'
    )
    assert (await _start(client, headers, campaign.id, sending_account)).status_code == 200
    await run_job()

    link = (
        await db.exec(
            select(NewsletterCampaignLink).where(
                NewsletterCampaignLink.campaign_id == campaign.id
            )
        )
    ).first()
    assert link is not None and link.url == "https://fern42.example/book"

    body = outbox[-1][1].get_payload()[-1].get_payload(decode=True).decode()
    token = body.split(f"/c/")[1].split("/")[0]

    response = await client.get(
        f"/api/v1/marketing/c/{token}/{link.id}", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"] == "https://fern42.example/book"

    clicks = (
        await db.exec(
            select(NewsletterLinkClick).where(NewsletterLinkClick.link_id == link.id)
        )
    ).all()
    assert len(clicks) == 1


async def test_mk6_a_token_from_another_campaign_counts_nothing(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """⚠️ The gate for the check that is easy to leave out.

    Without it, ONE delivered mail could be replayed against every other
    campaign's links for as long as its token exists, and every report in the
    module would be writable by anybody holding it. The reader is still
    redirected — a wrong token must cost the measurement, never the page.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-mk6b@example.com")

    first = await _campaign(
        db, fern42.id, body_en='<p><a href="https://fern42.example/one">1</a></p>'
    )
    assert (await _start(client, headers, first.id, sending_account)).status_code == 200
    await run_job()
    body = outbox[-1][1].get_payload()[-1].get_payload(decode=True).decode()
    stolen = body.split("/c/")[1].split("/")[0]

    second = await _campaign(
        db, fern42.id, body_en='<p><a href="https://fern42.example/two">2</a></p>'
    )
    assert (await _start(client, headers, second.id, sending_account)).status_code == 200
    await run_job()
    other_link = (
        await db.exec(
            select(NewsletterCampaignLink).where(
                NewsletterCampaignLink.campaign_id == second.id
            )
        )
    ).first()
    assert other_link is not None

    response = await client.get(
        f"/api/v1/marketing/c/{stolen}/{other_link.id}", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["location"] == "https://fern42.example/two"

    clicks = (
        await db.exec(
            select(NewsletterLinkClick).where(
                NewsletterLinkClick.link_id == other_link.id
            )
        )
    ).all()
    assert clicks == []


async def test_mk6_an_unknown_link_is_a_404_not_a_redirect(client: AsyncClient):
    """The one case with no safe fallback: there is nothing to redirect TO."""
    response = await client.get(
        "/api/v1/marketing/c/whatever/99999999", follow_redirects=False
    )
    assert response.status_code == 404


async def test_mk6_a_scanner_walking_three_links_is_human_in_no_column(
    client: AsyncClient, db: AsyncSession, clean_list, fern42_user, sending_account,
    outbox, run_job,
):
    """⚠️ The gate for the subtlest decision in the whole feature.

    The per-link figures are derived from ONE classification of the campaign's
    whole set of fetches. Classifying each link's fetches on their own looks
    equivalent and is not: a scanner walking a mail touches every link EXACTLY
    ONCE, so per link it is a single fetch, no burst, and it would be reported
    as a human reader on every row at once — the one thing this feature exists
    to avoid.

    `sent_at` is pushed into the past first, so the age rule cannot do the work
    and the burst rule is what is actually being measured.
    """
    fern42 = clean_list
    headers = auth_headers(fern42_user)
    await _subscriber(db, fern42.id, "t-mk6c@example.com")
    campaign = await _campaign(
        db,
        fern42.id,
        body_en=(
            '<p><a href="https://fern42.example/a">a</a>'
            '<a href="https://fern42.example/b">b</a>'
            '<a href="https://fern42.example/c">c</a></p>'
        ),
    )
    assert (await _start(client, headers, campaign.id, sending_account)).status_code == 200
    await run_job()

    send = (
        await db.exec(
            select(NewsletterCampaignSend).where(
                NewsletterCampaignSend.campaign_id == campaign.id
            )
        )
    ).first()
    assert send is not None
    send.sent_at = datetime.utcnow() - timedelta(days=1)
    db.add(send)
    await db.commit()

    body = outbox[-1][1].get_payload()[-1].get_payload(decode=True).decode()
    token = body.split("/c/")[1].split("/")[0]
    links = (
        await db.exec(
            select(NewsletterCampaignLink).where(
                NewsletterCampaignLink.campaign_id == campaign.id
            )
        )
    ).all()
    assert len(links) == 3

    # ⚠️ A BROWSER user agent, and the test is worthless without it. The test
    # client sends `python-httpx/…`, which `AUTOMATED_AGENTS` catches outright —
    # so with the default header all three fetches are flagged by the AGENT rule
    # and the burst rule this test exists for never runs. Found by a mutation
    # probe: classifying every fetch on its own left the test green.
    browser = {"user-agent": "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Safari/537.36"}
    for link in links:
        await client.get(
            f"/api/v1/marketing/c/{token}/{link.id}",
            headers=browser,
            follow_redirects=False,
        )

    report = await client.get(
        f"/api/v1/marketing/campaigns/{campaign.id}/clicks", headers=headers
    )
    assert report.status_code == 200, report.text
    data = report.json()
    assert data["fetches"] == 3
    assert data["human_fetches"] == 0, "a scanner walking three links is not three readers"
    assert data["human_people"] == 0
    assert [row["human_people"] for row in data["links"]] == [0, 0, 0]
