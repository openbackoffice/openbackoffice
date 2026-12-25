"""
FERN42-WEB-1 (2026-11-09) — sign-ups from the company site and the welcome mail.

The company site (fern42-site, `server/api/newsletter.php`) sends the same mail
as the guest website (NL-WEB-1) plus two fields, `Site` and `Language chosen`.
`company_site_mail()` below builds it the way the PHP does (`field_div`), line
for line; the guest website's mail stays covered by test_nl_web_1.py, and one
test here re-checks that a mail WITHOUT `Site` behaves exactly as before.
"""
import uuid
from datetime import datetime
from email.message import EmailMessage

import pytest
from sqlalchemy import delete as sa_delete
from sqlmodel import select

from app.core.config import settings
from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.models.marketing import (
    NewsletterCampaign,
    NewsletterCampaignSend,
    NewsletterChannel,
    NewsletterSubscriber,
    NewsletterSubscription,
)
from app.models.newsletter_intake import NewsletterIntake
from app.services import mail_smtp, newsletter, newsletter_intake as ni, newsletter_welcome
from app.services.marketing import ensure_channels

SENDER = "website@example.org"
BOX = "f21w1-newsletter"


def company_site_mail(name: str, email: str, language: str = "de", page: str = "en",
                      chosen: bool = True) -> str:
    """newsletter.php, `$html = …`, with `h()` being htmlspecialchars."""
    def field(label: str, value: str) -> str:
        return f"<div><strong>{label}</strong>: {value}</div>\n"

    return (
        f"<p><strong>Newsletter signup</strong> · form version 2026-11-09 ({page.upper()})</p>\n"
        + field("Site", "fern42.example")
        + field("Name", name)
        + field("Email", email)
        + field("Language", language)
        + (field("Language chosen", "yes") if chosen else "")
        + field("Consent", "yes")
        + field("Submitted", "2026-11-09 18:02:11 SAST")
        + field("IP address", "198.51.100.9")
    )


def guest_site_mail(name: str, email: str, language: str = "en") -> str:
    """The NL-WEB-1 shape: no Site, no Language chosen."""
    return (
        "<p><strong>Newsletter signup</strong> · form version 2026-10-14 (EN)</p>\n"
        f"<div><strong>Name</strong>: {name}</div>\n"
        f"<div><strong>Email</strong>: {email}</div>\n"
        f"<div><strong>Language</strong>: {language}</div>\n"
        "<div><strong>Consent</strong>: yes</div>\n"
        "<div><strong>Submitted</strong>: 2026-10-14 10:28:12 SAST</div>\n"
    )


def addr(tag: str) -> str:
    return f"f21w1-{tag}-{uuid.uuid4().hex[:8]}@example.com"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture(autouse=True)
def website_sender(monkeypatch):
    monkeypatch.setattr(settings, "indemnity_sender", SENDER)


@pytest.fixture
async def box(db, tenants):
    _, fern42 = tenants
    row = (await db.exec(select(MailAccountConfig).where(MailAccountConfig.key == BOX))).first()
    if row is None:
        db.add(MailAccountConfig(
            key=BOX, tenant_id=fern42.id, address="newsletter@example.org",
            hidden_in_mail_module=True,
        ))
        await db.commit()
    return fern42


@pytest.fixture
async def welcome(db, box, sending_account):
    """The welcome automation the migration seeds, on the test company."""
    fern42 = box
    channels = await ensure_channels(db, fern42.id)
    default = next(c for c in channels if c.key == "default")
    await _drop_welcome(db, fern42.id)
    campaign = NewsletterCampaign(
        tenant_id=fern42.id, channel_id=default.id,
        subject_en="Welcome {{first_name}}", subject_de="Willkommen {{first_name}}",
        body_en="<p><strong>Welcome on board!</strong></p>",
        body_de="<p><strong>Willkommen an Bord!</strong></p>",
        status="automation", automation="welcome", sent_from_account_key=sending_account,
    )
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    yield campaign
    await _drop_welcome(db, fern42.id)


async def _drop_welcome(db, tenant_id: int) -> None:
    ids = (await db.exec(select(NewsletterCampaign.id).where(
        NewsletterCampaign.tenant_id == tenant_id, NewsletterCampaign.automation == "welcome",
    ))).all()
    if ids:
        await db.exec(sa_delete(NewsletterCampaignSend).where(
            NewsletterCampaignSend.campaign_id.in_(ids)))  # type: ignore[attr-defined]
        await db.exec(sa_delete(NewsletterCampaign).where(
            NewsletterCampaign.id.in_(ids)))  # type: ignore[attr-defined]
        await db.commit()


@pytest.fixture
def outbox(monkeypatch) -> list[EmailMessage]:
    sent: list[EmailMessage] = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: sent.append(msg))
    monkeypatch.setattr(settings, "environment", "staging")
    return sent


async def _ingest(db, tenant_id: int, email: str, body: str, tag: str = "[Fern42]") -> NewsletterIntake:
    m = Mail(
        tenant_id=tenant_id, account_key=BOX, imap_folder="INBOX",
        thread_id=f"f21w1-{uuid.uuid4().hex}", subject=f"{tag} Newsletter – {email}",
        from_addr=SENDER, to_addrs=["newsletter@example.org"], body_html=body,
        received_at=datetime(2026, 11, 9, 16, 2),
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    await ni.ingest_pending(db)
    return (await db.exec(select(NewsletterIntake).where(NewsletterIntake.mail_id == m.id))).one()


async def _sub(db, tenant_id: int, email: str) -> NewsletterSubscriber:
    sub = (await db.exec(select(NewsletterSubscriber).where(
        NewsletterSubscriber.tenant_id == tenant_id, NewsletterSubscriber.email == email,
    ))).one()
    await db.refresh(sub)
    return sub


async def _channels(db, sub_id: int) -> dict[str, str]:
    rows = (await db.exec(
        select(NewsletterChannel.key, NewsletterSubscription.status)
        .join(NewsletterChannel, NewsletterChannel.id == NewsletterSubscription.channel_id)
        .where(NewsletterSubscription.subscriber_id == sub_id)
    )).all()
    return dict(rows)


async def _welcomes(db, campaign_id: int, sub_id: int) -> list[NewsletterCampaignSend]:
    return list((await db.exec(select(NewsletterCampaignSend).where(
        NewsletterCampaignSend.campaign_id == campaign_id,
        NewsletterCampaignSend.subscriber_id == sub_id,
    ))).all())


async def _existing(db, tenant_id: int, email: str, status: str, on: set[str],
                    language: str = "en", source: str = "detected") -> NewsletterSubscriber:
    channels = await ensure_channels(db, tenant_id)
    sub = NewsletterSubscriber(
        tenant_id=tenant_id, email=email, first_name="Old", language=language,
        language_source=source, status=status, consent_source="brevo_import",
    )
    db.add(sub)
    await db.flush()
    for c in channels:
        db.add(NewsletterSubscription(
            subscriber_id=sub.id, channel_id=c.id,
            status="subscribed" if c.key in on else "unsubscribed",
        ))
    await db.commit()
    await db.refresh(sub)
    return sub


# ── Parsing (pure) ───────────────────────────────────────────────


def test_company_site_mail_parses_site_and_chosen_language():
    p = ni.parse_signup("[Fern42] Newsletter – anna@example.com",
                        company_site_mail("Anna de Wet", "anna@example.com", "de"))
    assert (p.email, p.name, p.language, p.consent) == ("anna@example.com", "Anna de Wet", "de", True)
    assert p.site == "fern42.example"
    assert p.language_chosen is True
    assert (p.channel_key, p.consent_source, p.language_source) == (
        "default", "company_site_signup", "manual")
    assert p.submitted_at == datetime(2026, 11, 9, 16, 2, 11)


def test_guest_site_mail_keeps_the_nl_web_1_reading():
    p = ni.parse_signup("[Ecoresort Riverbend] Newsletter – b@example.com",
                        guest_site_mail("Ben", "b@example.com"))
    assert p.site is None and p.language_chosen is False
    assert (p.channel_key, p.consent_source, p.language_source) == (
        "magazine", "website_signup", "detected")


def test_language_chosen_without_a_language_is_not_a_choice():
    body = company_site_mail("Cara", "c@example.com", "xx")
    p = ni.parse_signup("[Fern42] Newsletter – c@example.com", body)
    assert p.language == "en" and p.language_chosen is False   # page language, a guess


# ── Applying ─────────────────────────────────────────────────────


async def test_new_company_site_signup_lands_on_default_with_manual_language_and_a_welcome(db, welcome):
    email = addr("new")
    row = await _ingest(db, welcome.tenant_id, email, company_site_mail("Anna de Wet", email, "de"))
    assert (row.status, row.outcome, row.site) == ("done", "created", "fern42.example")
    sub = await _sub(db, welcome.tenant_id, email)
    assert (sub.language, sub.language_source) == ("de", "manual")
    assert sub.consent_source == "company_site_signup"
    assert (sub.first_name, sub.last_name) == ("Anna", "de Wet")
    channels = await _channels(db, sub.id)
    assert channels["default"] == "subscribed"
    assert {k for k, v in channels.items() if v == "subscribed"} == {"default"}
    rows = await _welcomes(db, welcome.id, sub.id)
    assert [(r.status, r.language_at_send, r.email) for r in rows] == [("pending", "de", email)]


async def test_guest_site_signup_is_unchanged_magazine_and_no_welcome(db, welcome):
    email = addr("guest")
    row = await _ingest(db, welcome.tenant_id, email, guest_site_mail("Ben", email),
                        tag="[Ecoresort Riverbend]")
    assert (row.outcome, row.site) == ("created", None)
    sub = await _sub(db, welcome.tenant_id, email)
    assert (sub.language_source, sub.consent_source) == ("detected", "website_signup")
    assert {k for k, v in (await _channels(db, sub.id)).items() if v == "subscribed"} == {"magazine"}
    assert await _welcomes(db, welcome.id, sub.id) == []


async def test_active_magazine_reader_adds_default_and_gets_a_welcome(db, welcome):
    email = addr("mag")
    sub = await _existing(db, welcome.tenant_id, email, "active", {"magazine"})
    row = await _ingest(db, welcome.tenant_id, email, company_site_mail("Dora", email, "en"))
    assert row.outcome == "subscribed"
    on = {k for k, v in (await _channels(db, sub.id)).items() if v == "subscribed"}
    assert on == {"magazine", "default"}
    assert len(await _welcomes(db, welcome.id, sub.id)) == 1


async def test_already_on_default_is_unchanged_and_gets_no_welcome(db, welcome):
    email = addr("dup")
    sub = await _existing(db, welcome.tenant_id, email, "active", {"default"}, "en", "manual")
    row = await _ingest(db, welcome.tenant_id, email, company_site_mail("Old", email, "en"))
    assert row.outcome == "unchanged"
    assert await _welcomes(db, welcome.id, sub.id) == []


@pytest.mark.parametrize("status", ["unsubscribed", "bounced"])
async def test_unsubscribed_or_bounced_is_reactivated_on_default_only_with_a_welcome(db, welcome, status):
    email = addr(status)
    sub = await _existing(db, welcome.tenant_id, email, status, {"magazine"})
    row = await _ingest(db, welcome.tenant_id, email, company_site_mail("Eva", email, "de"))
    assert row.outcome == "reactivated"
    sub = await _sub(db, welcome.tenant_id, email)
    assert (sub.status, sub.status_source, sub.consent_source) == ("active", "form", "company_site_signup")
    assert {k for k, v in (await _channels(db, sub.id)).items() if v == "subscribed"} == {"default"}
    assert len(await _welcomes(db, welcome.id, sub.id)) == 1


async def test_a_second_signup_never_queues_a_second_welcome(db, welcome):
    email = addr("twice")
    await _ingest(db, welcome.tenant_id, email, company_site_mail("Finn", email, "en"))
    sub = await _sub(db, welcome.tenant_id, email)
    sub.status = "unsubscribed"
    db.add(sub)
    await db.commit()
    row = await _ingest(db, welcome.tenant_id, email, company_site_mail("Finn", email, "en"))
    assert row.outcome == "reactivated"
    assert len(await _welcomes(db, welcome.id, sub.id)) == 1


async def test_a_chosen_language_overrides_a_guess(db, welcome):
    email = addr("lang")
    await _existing(db, welcome.tenant_id, email, "active", {"magazine"}, "en", "detected")
    await _ingest(db, welcome.tenant_id, email, company_site_mail("Gus", email, "de"))
    sub = await _sub(db, welcome.tenant_id, email)
    assert (sub.language, sub.language_source) == ("de", "manual")


async def test_test_signup_creates_nothing_and_queues_nothing(db, welcome):
    email = addr("test")
    row = await _ingest(db, welcome.tenant_id, email, company_site_mail("Tobias (TEST)", email))
    assert row.status == "test" and row.subscriber_id is None
    assert (await db.exec(select(NewsletterSubscriber).where(
        NewsletterSubscriber.email == email))).first() is None


async def test_no_welcome_campaign_means_signup_still_works(db, box):
    await _drop_welcome(db, box.id)
    email = addr("nocamp")
    row = await _ingest(db, box.id, email, company_site_mail("Hana", email))
    assert row.outcome == "created"
    sub = await _sub(db, box.id, email)
    assert (await db.exec(select(NewsletterCampaignSend).where(
        NewsletterCampaignSend.subscriber_id == sub.id))).all() == []


# ── Sending ──────────────────────────────────────────────────────


async def test_the_send_job_delivers_one_welcome_and_leaves_the_automation_standing(
    db, session_factory, welcome, outbox
):
    email = addr("send")
    await _ingest(db, welcome.tenant_id, email, company_site_mail("Ines Muster", email, "de"))
    sub = await _sub(db, welcome.tenant_id, email)

    async with session_factory() as own:
        await newsletter.run_with_session(own)
    mine = [m for m in outbox if m["To"] == email]
    assert len(mine) == 1
    msg = mine[0]
    assert msg["Subject"] == "Willkommen Ines"
    assert "/unsubscribe/" in msg["List-Unsubscribe"]
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "Willkommen an Bord!" in html and "Welcome on board!" not in html

    async with session_factory() as own:
        await newsletter.run_with_session(own)
    assert len([m for m in outbox if m["To"] == email]) == 1, "a second tick must not resend"

    async with session_factory() as fresh:
        campaign = await fresh.get(NewsletterCampaign, welcome.id)
        assert campaign.status == "automation" and campaign.finished_at is None
        rows = await _welcomes(fresh, welcome.id, sub.id)
        assert [r.status for r in rows] == ["sent"] and rows[0].unsubscribe_token_hash


async def test_the_welcome_is_not_sent_when_outbound_mail_is_off(db, session_factory, welcome, monkeypatch):
    sent: list = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda a, m: sent.append(m))
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "mail_outbound_enabled", False, raising=False)
    email = addr("off")
    await _ingest(db, welcome.tenant_id, email, company_site_mail("Jo", email))
    await newsletter.run_newsletter_tick()
    assert sent == []
    sub = await _sub(db, welcome.tenant_id, email)
    assert [r.status for r in await _welcomes(db, welcome.id, sub.id)] == ["pending"]


def test_only_creating_outcomes_earn_a_welcome():
    assert newsletter_welcome.WELCOMED_OUTCOMES == ("created", "reactivated", "subscribed")
