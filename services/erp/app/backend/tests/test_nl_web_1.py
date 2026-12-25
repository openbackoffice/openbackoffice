"""
NL-WEB-1 (2026-10-14) — newsletter sign-ups from the guest website, bounces,
and subscribers that can be added and edited by hand.

Fixtures, and which of them are REAL:

  newsletter_signup_337_unrendered.html  a mail on the box, byte for byte
        (CRs removed): the first real sign-up, sent while the Twig variables
        were not yet filled. Its body carries no personal data, only
        placeholders; the address is in the subject.
  bounce_exim_mail_16.txt                mail 16 on the box: the hoster's Exim
        bounce, the shape every hard bounce of `newsletter@` will have.
  FILLED (below)                         337 with the placeholders filled the
        way the contract in known-context.md says. NOT measured yet: the first
        filled sign-up the ERP reads is the check (`docs/SESSION-OUTCOMES.md`).
"""
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import delete, select

from app.core.config import settings
from app.models.app_setting import AppSetting
from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.models.marketing import NewsletterChannel, NewsletterSubscriber, NewsletterSubscription
from app.models.newsletter_intake import NewsletterIntake
from app.services import attention, mail_imap, newsletter_intake as ni
from app.services.notifications_feed import build_feed
from app.services.permission_loading import load_permissions
from tests.conftest import auth_headers, create_user_via_api
from tests.test_mail import FakeIMAP, farm_account, make_raw

FIXTURES = Path(__file__).parent / "fixtures"
UNRENDERED = (FIXTURES / "newsletter_signup_337_unrendered.html").read_text(encoding="utf-8")
EXIM_BOUNCE = (FIXTURES / "bounce_exim_mail_16.txt").read_text(encoding="utf-8")
SENDER = "website@fern42.example"
NEWSLETTER_BOX = "nlweb-newsletter"


def filled(name: str, email: str, lang: str = "en", consent: str = "yes") -> str:
    return (
        UNRENDERED.replace("(EN)", f"({lang.upper()})")
        .replace("{{ form.value.name|e }}", name)
        .replace("{{ form.value.email|e }}", email)
        .replace("<strong>Language</strong>: en", f"<strong>Language</strong>: {lang}")
        .replace("<strong>Consent</strong>: yes", f"<strong>Consent</strong>: {consent}")
        .replace('{{ "now"|date("Y-m-d H:i:s T") }}', "2026-10-14 10:28:12 SAST")
        .replace("{{ grav.uri.ip|e }}", "198.51.100.7")
    )


def subject(email: str) -> str:
    return f"[Ecoresort Riverbend] Newsletter – {email}"


def addr(tag: str) -> str:
    return f"nlweb-{tag}-{uuid.uuid4().hex[:8]}@example.com"


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


@pytest.fixture(autouse=True)
def website_sender(monkeypatch):
    monkeypatch.setattr(settings, "indemnity_sender", SENDER)


@pytest.fixture
async def newsletter_box(db, tenants):
    """The machine mailbox, hidden from the Mail module, like `fern42-2`."""
    _, fern42 = tenants
    row = (await db.exec(select(MailAccountConfig).where(MailAccountConfig.key == NEWSLETTER_BOX))).first()
    if row is None:
        row = MailAccountConfig(
            key=NEWSLETTER_BOX, tenant_id=fern42.id, address="newsletter@fern42.example",
            hidden_in_mail_module=True,
        )
        db.add(row)
        await db.commit()
    return row


async def _mail(db, tenant_id: int, subj: str, body: str, *, sender: str = SENDER,
                account: str = NEWSLETTER_BOX, text: bool = False) -> Mail:
    m = Mail(
        tenant_id=tenant_id, account_key=account, imap_folder="INBOX",
        thread_id=f"nlweb-{uuid.uuid4().hex}", subject=subj, from_addr=sender,
        to_addrs=["newsletter@fern42.example"],
        body_html=None if text else body, body_text=body if text else None,
        received_at=datetime(2026, 10, 14, 9, 0),
    )
    db.add(m)
    await db.commit()
    await db.refresh(m)
    return m


async def _row(db, mail_id: int) -> NewsletterIntake:
    return (await db.exec(select(NewsletterIntake).where(NewsletterIntake.mail_id == mail_id))).one()


async def _sub(db, tenant_id: int, email: str) -> NewsletterSubscriber:
    return (await db.exec(select(NewsletterSubscriber).where(
        NewsletterSubscriber.tenant_id == tenant_id, NewsletterSubscriber.email == email,
    ))).one()


async def _channels(db, sub_id: int) -> dict[str, str]:
    rows = (await db.exec(
        select(NewsletterChannel.key, NewsletterSubscription.status)
        .join(NewsletterChannel, NewsletterChannel.id == NewsletterSubscription.channel_id)
        .where(NewsletterSubscription.subscriber_id == sub_id)
    )).all()
    return dict(rows)


# ── Parsing (pure) ───────────────────────────────────────────────


def test_filled_mail_parses_every_field_of_the_contract():
    p = ni.parse_signup(subject("anna@example.com"), filled("Anna de Wet", "Anna@Example.com", "de"))
    assert (p.email, p.name, p.language, p.consent) == ("anna@example.com", "Anna de Wet", "de", True)
    assert p.form_version == "2026-10-14"
    assert p.submitted_at == datetime(2026, 10, 14, 8, 28, 12)   # SAST → naive UTC
    assert not p.is_test


def test_the_real_unrendered_mail_337_is_read_from_its_subject():
    """Placeholders count as absent; the address is in the subject Grav filled."""
    p = ni.parse_signup(subject("sam.subscriber@example.com"), UNRENDERED)
    assert p.email == "sam.subscriber@example.com"
    assert p.language == "en" and p.consent is True
    assert p.name is None and p.submitted_at is None


def test_test_marker_and_the_unreadable_cases():
    assert ni.parse_signup(subject("t@example.com"), filled("Tobias (TEST DE)", "t@example.com")).is_test
    # "the operator Test" of 2026-10-14 10:28 carries no marker — that one is a real row.
    assert not ni.parse_signup(subject("t@example.com"), filled("Tobias Test", "t@example.com")).is_test
    with pytest.raises(ni.UnreadableSignup, match="agreed"):
        ni.parse_signup(subject("t@example.com"), filled("A", "t@example.com", consent="no"))
    with pytest.raises(ni.UnreadableSignup, match="address"):
        ni.parse_signup("[Ecoresort Riverbend] Newsletter – ", UNRENDERED)


def test_signup_subject_does_not_take_the_other_website_forms():
    assert ni.is_signup_subject(subject("x@example.com"))
    assert not ni.is_signup_subject("[Ecoresort Riverbend] Indemnity – Anna – garden-retreat from 2026-12-19")
    assert not ni.is_signup_subject("[Ecoresort Riverbend] Booking request – Anna")


def test_the_real_exim_bounce_names_its_failed_address():
    assert ni.bounce_candidates(EXIM_BOUNCE, {"newsletter@fern42.example"}) == ["qa@riverbend-lodge.example"]
    dsn = "Final-Recipient: rfc822; gone@example.org\nFrom: newsletter@fern42.example\nTo: other@example.org"
    assert ni.bounce_candidates(dsn, {"newsletter@fern42.example"}) == ["gone@example.org", "other@example.org"]


def test_imap_date_ignores_the_locale():
    assert mail_imap.imap_date(datetime(2026, 10, 7)) == "7-Oct-2026"
    assert mail_imap.imap_date(datetime(2027, 3, 14)) == "14-Mar-2027"


# ── Applying ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_new_address_becomes_a_magazine_only_subscriber(db, tenants, newsletter_box):
    _, fern42 = tenants
    email = addr("new")
    m = await _mail(db, fern42.id, subject(email), filled("Anna de Wet", email, "de"))
    await ni.ingest_pending(db)

    row = await _row(db, m.id)
    assert (row.kind, row.status, row.outcome) == ("signup", "done", "created")
    sub = await _sub(db, fern42.id, email)
    assert (sub.first_name, sub.last_name) == ("Anna", "de Wet")
    assert (sub.language, sub.language_source, sub.status) == ("de", "detected", "active")
    assert (sub.consent_source, sub.consent_at) == ("website_signup", datetime(2026, 10, 14, 8, 28, 12))
    assert sub.person_id is None, "a mailing list must not flood the CRM"
    # A row on EVERY channel, subscribed only to the magazine.
    assert await _channels(db, sub.id) == {
        "default": "unsubscribed", "magazine": "subscribed", "internal-test": "unsubscribed",
    }


@pytest.mark.asyncio
async def test_active_subscriber_gets_the_magazine_and_keeps_the_rest(client: AsyncClient, db, tenants,
                                                                       fern42_user, newsletter_box):
    """Manual language stays, names fill only gaps, other channels untouched."""
    _, fern42 = tenants
    email = addr("active")
    made = await client.post("/api/v1/marketing/subscribers", headers=auth_headers(fern42_user),
                             json={"email": email, "first_name": "Kept", "language": "en",
                                   "channel_keys": ["default", "internal-test"]})
    assert made.status_code == 201, made.text
    m = await _mail(db, fern42.id, subject(email), filled("Other Name", email, "de"))
    await ni.ingest_pending(db)

    assert (await _row(db, m.id)).outcome == "subscribed"
    sub = await _sub(db, fern42.id, email)
    await db.refresh(sub)
    assert (sub.first_name, sub.last_name) == ("Kept", "Name")
    assert (sub.language, sub.language_source) == ("en", "manual")
    assert await _channels(db, sub.id) == {
        "default": "subscribed", "magazine": "subscribed", "internal-test": "subscribed",
    }


@pytest.mark.asyncio
async def test_unknown_language_is_the_only_one_overwritten(client: AsyncClient, db, tenants,
                                                            fern42_user, newsletter_box):
    _, fern42 = tenants
    email = addr("unknown")
    await client.post("/api/v1/marketing/subscribers", headers=auth_headers(fern42_user), json={"email": email})
    m = await _mail(db, fern42.id, subject(email), filled("Lena", email, "de"))
    await ni.ingest_pending(db)
    assert (await _row(db, m.id)).outcome == "updated"   # already on the magazine (public default)
    sub = await _sub(db, fern42.id, email)
    await db.refresh(sub)
    assert (sub.language, sub.language_source) == ("de", "detected")


@pytest.mark.asyncio
async def test_unsubscribed_address_comes_back_on_the_magazine_only(client: AsyncClient, db, tenants,
                                                                    fern42_user, newsletter_box):
    _, fern42 = tenants
    email = addr("back")
    made = await client.post("/api/v1/marketing/subscribers", headers=auth_headers(fern42_user), json={"email": email})
    sid = made.json()["id"]
    r = await client.patch(f"/api/v1/marketing/subscribers/{sid}", headers=auth_headers(fern42_user),
                           json={"status": "bounced"})
    assert r.status_code == 200, r.text
    m = await _mail(db, fern42.id, subject(email), filled("Back Again", email))
    await ni.ingest_pending(db)

    assert (await _row(db, m.id)).outcome == "reactivated"
    sub = await _sub(db, fern42.id, email)
    await db.refresh(sub)
    assert (sub.status, sub.status_source, sub.consent_source) == ("active", "form", "website_signup")
    assert await _channels(db, sid) == {
        "default": "unsubscribed", "magazine": "subscribed", "internal-test": "unsubscribed",
    }


@pytest.mark.asyncio
async def test_each_mail_is_read_once_and_tests_create_nothing(db, tenants, newsletter_box):
    _, fern42 = tenants
    email = addr("test")
    m = await _mail(db, fern42.id, subject(email), filled("Tobias Hazel (TEST)", email))
    await ni.ingest_pending(db)
    await ni.ingest_pending(db)
    rows = (await db.exec(select(NewsletterIntake).where(NewsletterIntake.mail_id == m.id))).all()
    assert [r.status for r in rows] == ["test"]
    assert (await db.exec(select(NewsletterSubscriber).where(NewsletterSubscriber.email == email))).first() is None


@pytest.mark.asyncio
async def test_a_signup_in_another_mailbox_counts_but_other_mail_there_does_not(db, tenants, newsletter_box):
    """Mails 337/338 arrived in info@. A bounce or a stranger's mail there is the
    team's ordinary mail, read in the inbox, not by this module."""
    _, fern42 = tenants
    email = addr("info")
    signup = await _mail(db, fern42.id, subject(email), filled("Info Box", email), account="fern42")
    bounce = await _mail(db, fern42.id, "Mail delivery failed: returning message to sender", EXIM_BOUNCE,
                         sender="Mailer-Daemon@se-filter05.mx.example", account="fern42", text=True)
    await ni.ingest_pending(db)
    assert (await _row(db, signup.id)).outcome == "created"
    assert (await db.exec(select(NewsletterIntake).where(NewsletterIntake.mail_id == bounce.id))).first() is None


# ── Needs you: unreadable, bounces, Dismiss ──────────────────────


@pytest.mark.asyncio
async def test_unreadable_signup_is_a_case_until_dismissed(client: AsyncClient, db, tenants,
                                                          fern42_user, newsletter_box):
    _, fern42 = tenants
    m = await _mail(db, fern42.id, "[Ecoresort Riverbend] Newsletter – ", UNRENDERED)
    await ni.ingest_pending(db)
    row = await _row(db, m.id)
    assert row.status == "unreadable"
    keys = [c.key for c in await attention.open_cases(db, kinds=("newsletter_signup",))]
    assert f"newsletter_signup:{row.id}" in keys

    listed = await client.get("/api/v1/marketing/intake", headers=auth_headers(fern42_user))
    assert listed.status_code == 200, listed.text
    mine = next(i for i in listed.json() if i["id"] == row.id)
    assert mine["needs_action"] is True and mine["subject"].startswith("[Ecoresort")

    r = await client.post(f"/api/v1/marketing/intake/{row.id}/dismiss", headers=auth_headers(fern42_user))
    assert r.status_code == 200, r.text
    keys = [c.key for c in await attention.open_cases(db, kinds=("newsletter_signup",))]
    assert f"newsletter_signup:{row.id}" not in keys
    again = await client.post(f"/api/v1/marketing/intake/{row.id}/dismiss", headers=auth_headers(fern42_user))
    assert again.status_code == 422


@pytest.mark.asyncio
async def test_bounce_names_the_subscriber_and_settles_when_set_to_bounced(client: AsyncClient, db, tenants,
                                                                          fern42_user, admin_user,
                                                                          newsletter_box):
    _, fern42 = tenants
    email = addr("bounce")
    made = await client.post("/api/v1/marketing/subscribers", headers=auth_headers(fern42_user), json={"email": email})
    sid = made.json()["id"]
    m = await _mail(db, fern42.id, "Mail delivery failed: returning message to sender",
                    EXIM_BOUNCE.replace("qa@riverbend-lodge.example", email),
                    sender="Mailer-Daemon@se-filter05.mx.example", text=True)
    await ni.ingest_pending(db)
    row = await _row(db, m.id)
    assert (row.kind, row.status, row.subscriber_id, row.email) == ("bounce", "open", sid, email)
    case = next(c for c in await attention.open_cases(db) if c.key == f"newsletter_bounce:{row.id}")
    assert email in case.title and case.path == "/marketing?intake=1"

    # The bell carries it for a marketing holder, under its own source.
    feeds = await build_feed(db, admin_user, await load_permissions(db, admin_user))
    news = next(f for f in feeds if f.key == "newsletter")
    assert f"attention:newsletter_bounce:{row.id}" in [i.key for i in news.items]

    await client.patch(f"/api/v1/marketing/subscribers/{sid}", headers=auth_headers(fern42_user),
                       json={"status": "bounced"})
    keys = [c.key for c in await attention.open_cases(db)]
    assert f"newsletter_bounce:{row.id}" not in keys


@pytest.mark.asyncio
async def test_other_mail_in_the_newsletter_box_is_listed_not_mailed(db, tenants, newsletter_box):
    _, fern42 = tenants
    m = await _mail(db, fern42.id, "Question about your magazine", "<p>Hello</p>", sender="reader@example.org")
    await ni.ingest_pending(db)
    row = await _row(db, m.id)
    assert (row.kind, row.status) == ("other", "open")
    assert not [c for c in await attention.open_cases(db) if c.key.endswith(f":{row.id}") and "newsletter" in c.kind]


# ── The Mail module ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_inbox_hides_the_machine_mailbox_but_the_mail_still_opens(client: AsyncClient, db, tenants,
                                                                        admin_user, newsletter_box):
    _, fern42 = tenants
    marker = f"nlweb-hidden-{uuid.uuid4().hex[:6]}"
    m = await _mail(db, fern42.id, f"{marker} bounce", "<p>x</p>", sender="reader@example.org")
    h = auth_headers(admin_user)
    listed = await client.get("/api/v1/mail/inbox", headers=h, params={"search": marker})
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []
    opened = await client.get(f"/api/v1/mail/{m.id}", headers=h)
    assert opened.status_code == 200, opened.text


class BackfillFakeIMAP(FakeIMAP):
    """First contact of a mailbox: UIDNEXT 200, SINCE finds 150 and 151."""

    def uid(self, cmd, *args):
        self.calls.append((cmd, args))
        if cmd == "search":
            assert args[1].startswith("SINCE "), args
            return ("OK", [b"150 151"])
        if cmd == "fetch":
            raw = make_raw(subject=f"backfill-{args[0]}", message_id=f"<bf-{args[0]}-{self.tag}@x.example>")
            return ("OK", [(b"1 (RFC822 {1}", raw), b")"])
        raise AssertionError(cmd)


@pytest.mark.asyncio
async def test_machine_mailbox_reads_its_last_week_on_first_contact(db, tenants, monkeypatch,
                                                                    allow_mail_outbound):
    from app.services import mail_transport

    tag = uuid.uuid4().hex[:6]
    BackfillFakeIMAP.tag = tag
    key = f"nlweb-bf-{tag}"
    monkeypatch.setattr(mail_transport.imaplib, "IMAP4_SSL", BackfillFakeIMAP)
    summary = await mail_imap.poll_account(
        farm_account(tenants[1].id, key=key, hidden_in_mail_module=True), db
    )
    assert summary == {"account": key, "new": 2, "baselined": True}
    assert await mail_imap._get_state(db, key, "INBOX") == {"uidvalidity": 7, "last_uid": 199}
    got = (await db.exec(select(Mail.uid).where(Mail.account_key == key).order_by(Mail.uid))).all()
    assert got == [150, 151]
    # A person's mailbox still starts "from now": test_mail.py's
    # test_first_contact_baselines_without_ingesting holds that side.


# ── Hand entry (Ziel 2) ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_post_files_under_the_marketing_company_with_chosen_channels(client: AsyncClient, db,
                                                                           tenants, admin_user,
                                                                           monkeypatch):
    """the operator: "immer Fern42, umber macht kein marketing". The admin's active
    company is Umber; the instance value decides."""
    umber, fern42 = tenants
    monkeypatch.setattr(settings, "marketing_tenant_key", "fern42")
    await db.exec(delete(AppSetting).where(AppSetting.key == "marketing_tenant_key"))
    await db.commit()
    assert admin_user.default_tenant_id == umber.id
    r = await client.post("/api/v1/marketing/subscribers", headers=auth_headers(admin_user),
                          json={"email": addr("hand"), "language": "de", "channel_keys": ["magazine"]})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["tenant_id"] == fern42.id
    assert body["consent_source"] == "manual" and body["consent_at"] is None
    assert {c["key"]: c["subscribed"] for c in body["channels"]} == {
        "default": False, "magazine": True, "internal-test": False,
    }
    bad = await client.post("/api/v1/marketing/subscribers", headers=auth_headers(admin_user),
                            json={"email": addr("hand"), "channel_keys": ["nope"]})
    assert bad.status_code == 422 and "nope" in bad.text


@pytest.mark.asyncio
async def test_erasure_blanks_the_intake_rows(client: AsyncClient, db, tenants, fern42_user, newsletter_box):
    _, fern42 = tenants
    email = addr("erase")
    m = await _mail(db, fern42.id, subject(email), filled("Erase Me", email))
    await ni.ingest_pending(db)
    row = await _row(db, m.id)
    r = await client.delete(f"/api/v1/marketing/subscribers/{row.subscriber_id}", headers=auth_headers(fern42_user))
    assert r.status_code == 204, r.text
    await db.refresh(row)
    assert (row.email, row.name, row.subscriber_id) == (None, None, None)


# ── Tenant isolation (Pflicht) ───────────────────────────────────


@pytest.mark.asyncio
async def test_tenant_isolation_of_the_intake(client: AsyncClient, db, tenants, admin_user, newsletter_box):
    umber, fern42 = tenants
    m = await _mail(db, fern42.id, "Question for Fern42", "<p>x</p>", sender="reader@example.org")
    await ni.ingest_pending(db)
    row = await _row(db, m.id)

    email = f"nlweb-umber-only-{uuid.uuid4().hex[:6]}@example.com"
    created = await create_user_via_api(client, auth_headers(admin_user), umber.id, email, full_access=False)
    r = await client.put(f"/api/v1/users/{created['id']}/permissions", headers=auth_headers(admin_user),
                         json={"role_preset": None, "modules": {"marketing": "manage"}, "tenant_ids": [umber.id]})
    assert r.status_code == 200, r.text
    login = await client.post("/api/v1/auth/login", data={"username": email, "password": "TestPass123"})
    h = {"Authorization": f"Bearer {login.json()['access_token']}"}

    listed = await client.get("/api/v1/marketing/intake", headers=h)
    assert listed.status_code == 200, listed.text
    assert row.id not in [i["id"] for i in listed.json()]
    assert (await client.post(f"/api/v1/marketing/intake/{row.id}/dismiss", headers=h)).status_code == 404
    feeds = await build_feed(db, (await db.get(type(admin_user), created["id"])),
                             await load_permissions(db, await db.get(type(admin_user), created["id"])))
    news = next(f for f in feeds if f.key == "newsletter")
    assert all(i.tenant_id == umber.id for i in news.items)


@pytest.mark.asyncio
async def test_intake_needs_the_marketing_module(client: AsyncClient, tenants, admin_user):
    umber, _ = tenants
    email = f"nlweb-nomk-{uuid.uuid4().hex[:6]}@example.com"
    created = await create_user_via_api(client, auth_headers(admin_user), umber.id, email, full_access=False)
    await client.put(f"/api/v1/users/{created['id']}/permissions", headers=auth_headers(admin_user),
                     json={"role_preset": None, "modules": {"contacts": "manage"}, "tenant_ids": [umber.id]})
    login = await client.post("/api/v1/auth/login", data={"username": email, "password": "TestPass123"})
    h = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert (await client.get("/api/v1/marketing/intake", headers=h)).status_code == 403


# ── NL-WEB-1b: what the first real day of the mailbox showed ─────

#: Mail 344 on the box, the recipient replaced by an example address.
DELAY = (FIXTURES / "delay_warning_exim_mail_344.txt").read_text(encoding="utf-8")
DELAY_SUBJECT = "Warning: message 1aBcDe-000000-A1 delayed 24 hours"


def test_delay_warning_is_told_apart_from_a_failure():
    assert ni.is_delay_warning(DELAY_SUBJECT, DELAY)
    assert ni.is_delay_warning("Mail delivery failed", DELAY)   # body alone is enough
    assert not ni.is_delay_warning("Mail delivery failed: returning message to sender", EXIM_BOUNCE)


@pytest.mark.asyncio
async def test_delay_warning_is_recorded_but_never_a_case(client: AsyncClient, db, tenants,
                                                         fern42_user, newsletter_box):
    _, fern42 = tenants
    email = addr("delay")
    await client.post("/api/v1/marketing/subscribers", headers=auth_headers(fern42_user), json={"email": email})
    m = await _mail(db, fern42.id, DELAY_SUBJECT, DELAY.replace("reader@example.org", email),
                    sender="Mailer-Daemon@se-filter03.mx.example", text=True)
    await ni.ingest_pending(db)
    row = await _row(db, m.id)
    assert (row.kind, row.status, row.email, row.error) == ("bounce", "dismissed", email, ni.DELAY_NOTE)
    assert f"newsletter_bounce:{row.id}" not in [c.key for c in await attention.open_cases(db)]


@pytest.mark.asyncio
async def test_unchanged_signup_leaves_updated_at_alone(client: AsyncClient, db, tenants,
                                                       fern42_user, newsletter_box):
    _, fern42 = tenants
    email = addr("same")
    made = await client.post("/api/v1/marketing/subscribers", headers=auth_headers(fern42_user),
                             json={"email": email, "first_name": "Same", "last_name": "Person", "language": "en"})
    sub = await _sub(db, fern42.id, email)
    before = sub.updated_at
    m = await _mail(db, fern42.id, subject(email), filled("Same Person", email))
    await ni.ingest_pending(db)
    assert (await _row(db, m.id)).outcome == "unchanged"
    await db.refresh(sub)
    assert sub.updated_at == before, made.text
