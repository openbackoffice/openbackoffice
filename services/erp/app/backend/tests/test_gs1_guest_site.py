"""
GS-1 (2026-10-07) — the ERP joins the guest site:

  * links to the guest folder, "before booking" and the online indemnity are
    BUILT from the unit's guest slug and the guest's language,
  * guest templates carry a German version, chosen by the CRM person's language,
  * the website's indemnity mails become submissions, matched to a CRM person
    and to the stay (unit + arrival ±1 day), with review states for the rest,
  * the bell asks 3 days before arrival when nothing is on file,
  * the company's standard number reaches signatures and placeholders,
  * a unit's inventory list can be edited, copied and printed.

The two mail fixtures are the REAL test submissions of 2026-10-07 from the box
(two mails), IP replaced by a documentation address. A parser tested
only against a fixture somebody wrote from the spec proves the spec, not the
mail (memory: "Selbstgebaute Fixtur prüft die eigene Annahme").

Shared test DB: every test uses its own slug, guest address and far-future
month, so other tests' rows never satisfy an assertion by accident.
"""
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import select

from app.core.timezone import business_today
from app.models.checklist import ChecklistItem
from app.models.indemnity import IndemnitySubmission
from app.models.mail import Mail
from app.models.person import Person
from app.models.tenant import Tenant
from app.services import guest_automation, guest_site, indemnity, mail_smtp
from app.services.notifications_feed import build_feed
from app.services.permission_loading import load_permissions
from app.services.mail_accounts import MailAccount
from tests.conftest import auth_headers, create_user_via_api
from tests.test_properties import make_property

FIXTURES = Path(__file__).parent / "fixtures"
DE_MAIL = (FIXTURES / "indemnity_mail_de.html").read_text(encoding="utf-8")
EN_MAIL = (FIXTURES / "indemnity_mail_en.html").read_text(encoding="utf-8")
DE_SUBJECT = (
    "[Ecoresort Riverbend] Indemnity – Tobias Hazel (TEST 2 DE) – "
    "meadow-view-studio from 2026-10-20"
)


@pytest.fixture
async def db(session_factory):
    async with session_factory() as s:
        yield s


def _guest_mail(name: str, email: str, slug: str, arrival: date) -> tuple[str, str]:
    """The real EN mail with its guest swapped out — structure untouched."""
    body = (
        EN_MAIL.replace("Tobias Hazel (TEST)", name)
        .replace("tobias@umberworks.example", email)
        .replace("2026-10-20", arrival.isoformat())
        .replace("2026-10-22", (arrival + timedelta(days=2)).isoformat())
    )
    subject = f"[Ecoresort Riverbend] Indemnity – {name} – {slug} from {arrival.isoformat()}"
    return subject, body


async def _add_mail(db, tenant_id: int, subject: str, body: str, sender="website@fern42.example") -> Mail:
    mail = Mail(
        tenant_id=tenant_id, account_key="fern42", imap_folder="INBOX",
        thread_id=f"t-{datetime.utcnow().timestamp()}-{subject[-20:]}",
        subject=subject, from_addr=sender, to_addrs=["info@fern42.example"],
        body_html=body, received_at=datetime.utcnow(),
    )
    db.add(mail)
    await db.commit()
    await db.refresh(mail)
    return mail


async def _booking(client, headers, property_id: int, check_in: date, nights=2, **extra) -> dict:
    payload = {
        "property_id": property_id,
        "check_in": check_in.isoformat(),
        "check_out": (check_in + timedelta(days=nights)).isoformat(),
        **extra,
    }
    r = await client.post("/api/v1/bookings", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def _submission_for(db, mail_id: int) -> IndemnitySubmission:
    # Other sessions (the API's) may have changed the row: re-read it rather
    # than trusting this session's identity map (memory: session.get() and
    # friends answer from the map).
    row = (await db.exec(
        select(IndemnitySubmission).where(IndemnitySubmission.mail_id == mail_id)
    )).one()
    await db.refresh(row)
    return row


# ── Links (pure) ─────────────────────────────────────────────────


SITE = "https://guest-site.example"


def test_links_follow_slug_and_language():
    en = guest_site.links_for("meadow-view-studio", "en", base=SITE)
    de = guest_site.links_for("meadow-view-studio", "de", base=SITE + "/")
    assert en.guest_folder == "https://guest-site.example/guest/meadow-view-studio"
    # "before booking" is deliberately not linked (review round 2026-10-08).
    assert not hasattr(en, "before_booking")
    assert en.indemnity == (
        "https://guest-site.example/guest/indemnity?unit=meadow-view-studio"
    )
    assert de.guest_folder == "https://guest-site.example/de/guest/meadow-view-studio"
    assert de.indemnity == (
        "https://guest-site.example/de/guest/indemnity?unit=meadow-view-studio"
    )
    assert guest_site.links_for(None, base=SITE) is None
    assert guest_site.links_for("", base=SITE) is None


def test_no_guest_site_means_no_links():
    """NI-1: an installation without a guest site must not link guests into
    somebody else's — GS-1 shipped the bot's site as the code default."""
    assert guest_site.links_for("meadow-view-studio", "en", base="") is None
    assert guest_site.links_for("meadow-view-studio", "de", base="  ") is None


@pytest.mark.asyncio
async def test_the_guest_site_is_an_instance_value(db, monkeypatch):
    """Row before environment, an emptied row is off — and a fresh
    installation (no row, no environment) has no guest site at all."""
    from app.core.config import settings
    from app.models.app_setting import AppSetting
    from app.services import instance_values as iv

    key = iv.GUEST_SITE_BASE_URL
    assert (await db.get(AppSetting, key)) is None
    assert await guest_site.base_url(db) == SITE            # conftest: environment layer
    monkeypatch.setattr(settings, "guest_site_base_url", "")
    assert await guest_site.base_url(db) == ""              # fresh installation
    db.add(AppSetting(key=key, value="https://guests.example.org/"))
    await db.commit()
    try:
        assert await guest_site.base_url(db) == "https://guests.example.org"
        row = await db.get(AppSetting, key)
        row.value = ""
        await db.commit()
        monkeypatch.setattr(settings, "guest_site_base_url", SITE)
        assert await guest_site.base_url(db) == ""          # cleared = off, env ignored
    finally:
        await db.delete(await db.get(AppSetting, key))
        await db.commit()


@pytest.mark.parametrize(
    "stamp, utc",
    [
        # The real mail's form, and the zone the site states.
        ("2026-10-07 12:35:41 SAST", datetime(2026, 10, 7, 10, 35, 41)),
        ("2026-10-07 12:35:41 +02:00", datetime(2026, 10, 7, 10, 35, 41)),
        ("2026-10-07 12:35 -0130", datetime(2026, 10, 7, 14, 5)),
        ("2026-10-07 12:35:41 CEST", datetime(2026, 10, 7, 10, 35, 41)),
        ("2026-10-07 12:35:41 UTC", datetime(2026, 10, 7, 12, 35, 41)),
    ],
)
def test_submission_time_reads_the_zone_from_the_stamp(stamp, utc):
    """NI-1: the zone came from a constant naming the bot's city. The stamp
    says which zone it is in; that is read, not assumed."""
    assert indemnity._parse_submitted(stamp) == utc


def test_submission_time_without_a_zone_is_the_installations(regional_as_instance_a):
    from app.core import regional

    # conftest: the bot (UTC+2). No suffix, or one that names no single offset.
    assert indemnity._parse_submitted("2026-10-07 12:35:41") == datetime(2026, 10, 7, 10, 35, 41)
    assert indemnity._parse_submitted("2026-10-07 12:35:41 IST") == datetime(2026, 10, 7, 10, 35, 41)
    regional.set_current(regional.Regional(
        time_zone="Europe/Zurich", currency="CHF", locale="en-GB",
        holiday_country=None, holiday_region=None,
    ))
    assert indemnity._parse_submitted("2026-01-07 12:00") == datetime(2026, 1, 7, 11, 0)


@pytest.mark.asyncio
async def test_no_indemnity_sender_reads_nothing(db, monkeypatch, tenants):
    """NI-1: without the installation's sender no mail is read as an indemnity,
    however much its subject looks like one."""
    from app.core.config import settings

    _, fern42 = tenants
    subject, body = _guest_mail("Nils Sender", "ni1-no-sender@example.com", "ni1-no-sender", date(2031, 3, 4))
    mail = await _add_mail(db, fern42.id, subject, body)
    try:
        assert mail.id in {m.id for m in await indemnity._new_mails(db)}
        monkeypatch.setattr(settings, "indemnity_sender", "")
        assert await indemnity._new_mails(db) == []
    finally:
        await db.delete(mail)
        await db.commit()


def test_language_defaults_to_english():
    assert guest_site.guest_language(None) == "en"
    assert guest_site.guest_language(Person(first_name="A", last_name="B", tenant_id=1)) == "en"
    assert guest_site.guest_language(
        Person(first_name="A", last_name="B", tenant_id=1, language="de")
    ) == "de"


def test_german_mail_gets_a_german_date():
    """Found in the browser: the German confirmation said "vom Fri, 09 Oct 2026"."""
    d = date(2026, 10, 9)
    assert guest_automation.format_guest_date(d, "de") == "Fr., 09. Okt. 2026"
    assert guest_automation.format_guest_date(date(2027, 3, 1), "de") == "Mo., 01. März 2027"
    assert guest_automation.format_guest_date(d, "en") == "Fri, 09 Oct 2026"


# ── Parsing the real mails ───────────────────────────────────────


def test_parse_real_german_mail():
    p = indemnity.parse_mail(DE_SUBJECT, DE_MAIL)
    assert p.text_version == "2026-10-07"
    assert p.text_language == "de"
    # The slug lives only in the subject; the body names the unit for humans.
    assert p.unit_slug == "meadow-view-studio"
    assert p.place == "Meadow Side Studio"
    assert p.arrival == date(2026, 10, 20)
    assert p.departure == date(2026, 10, 22)
    assert p.email == "tobias@umberworks.example"
    assert p.adults == 1
    assert p.other_adults == "TEST 2 – bitte ignorieren"
    # "Ja", not "1": the yes/no fields are translated on the German form.
    assert p.indemnity_accepted and p.privacy_accepted
    assert p.signature == "Tobias Hazel"
    # 12:35:41 SAST is 10:35:41 UTC — and the box stored the mail at 10:35:41.
    assert p.submitted_at == datetime(2026, 10, 7, 10, 35, 41)
    assert p.is_test


def test_parse_real_english_mail():
    p = indemnity.parse_mail(
        "[Ecoresort Riverbend] Indemnity – Tobias Hazel (TEST) – lake-view-studio from 2026-10-20",
        EN_MAIL,
    )
    assert p.unit_slug == "lake-view-studio"
    assert p.text_language == "en"
    assert p.indemnity_accepted and p.privacy_accepted
    assert p.is_test


def test_unreadable_mail_names_what_is_missing():
    with pytest.raises(indemnity.UnreadableSubmission, match="arrival"):
        indemnity.parse_mail("Indemnity", "<div><strong>Name</strong>: Somebody</div>")


def test_test_marker_is_not_triggered_by_ordinary_names():
    for name in ("Anna Testa", "test person", "Tobias (Tester)"):
        p = indemnity.build_fields({"name": name, "arrival": "2027-01-01", "place": "x"})
        assert not p.is_test, name


# ── Ingest and matching ──────────────────────────────────────────


async def test_submission_matches_stay_and_fills_the_gaps(client: AsyncClient, admin_user, tenants, db):
    """The iCal case: the stay arrives with no guest at all, the form brings
    one. Arrival one day off still matches (±1)."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 Match Unit", tenant_id=fern42.id,
                               guest_slug="gs1-match-unit")
    # A list with the self-ticking item, attached by hand (no automatic lists
    # since the review round of 2026-10-08).
    r = await client.post("/api/v1/checklists/templates", headers=headers, json={
        "name": "GS1 match flow", "property_id": prop["id"], "kind": "booking",
        "items": [{"title": "Indemnity confirmed online", "kind": "indemnity",
                   "anchor": "check_in", "offset_days": -3}],
    })
    assert r.status_code in (200, 201), r.text
    template_id = r.json()["id"]
    booking = await _booking(client, headers, prop["id"], date(2031, 3, 11))
    r = await client.post(f"/api/v1/bookings/{booking['id']}/checklists", headers=headers,
                          json={"template_id": template_id})
    assert r.status_code == 201, r.text

    subject, body = _guest_mail("Lerato Mokoena", "gs1.lerato@example.com",
                                "gs1-match-unit", date(2031, 3, 10))
    mail = await _add_mail(db, fern42.id, subject, body)
    report = await indemnity.ingest_pending(db)
    assert report["new"] >= 1

    sub = await _submission_for(db, mail.id)
    assert sub.status == "matched"
    assert sub.booking_id == booking["id"]
    assert sub.text_version == "2026-10-07"

    r = await client.get(f"/api/v1/bookings/{booking['id']}", headers=headers)
    b = r.json()
    assert b["guest_email"] == "gs1.lerato@example.com"
    assert b["guest_name"] == "Lerato Mokoena"
    assert b["crm_person_id"] == sub.person_id
    assert b["indemnity_confirmed_at"] is not None

    person = await db.get(Person, sub.person_id)
    assert person.primary_email == "gs1.lerato@example.com"

    items = (await db.exec(select(ChecklistItem).where(
        ChecklistItem.booking_id == booking["id"], ChecklistItem.kind == "indemnity"
    ))).all()
    assert items and all(i.completed_at is not None for i in items)


async def test_existing_crm_person_is_reused_by_email(client: AsyncClient, admin_user, tenants, db):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Pieter", "last_name": "Known", "primary_email": "gs1.pieter@example.com",
        "tenant_id": fern42.id,
    })
    known_id = r.json()["id"]
    await make_property(client, headers, name="GS1 Reuse Unit", tenant_id=fern42.id,
                        guest_slug="gs1-reuse-unit")
    subject, body = _guest_mail("Pieter Different-Spelling", "GS1.Pieter@example.com",
                                "gs1-reuse-unit", date(2031, 4, 2))
    mail = await _add_mail(db, fern42.id, subject, body)
    await indemnity.ingest_pending(db)
    sub = await _submission_for(db, mail.id)
    assert sub.person_id == known_id
    assert sub.status == "unmatched"          # no stay yet — and that is fine


async def test_unmatched_is_matched_once_the_stay_exists(client: AsyncClient, admin_user, tenants, db):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 Later Unit", tenant_id=fern42.id,
                               guest_slug="gs1-later-unit")
    subject, body = _guest_mail("Sipho Later", "gs1.sipho@example.com",
                                "gs1-later-unit", date(2031, 5, 5))
    mail = await _add_mail(db, fern42.id, subject, body)
    await indemnity.ingest_pending(db)
    assert (await _submission_for(db, mail.id)).status == "unmatched"

    booking = await _booking(client, headers, prop["id"], date(2031, 5, 5))
    r = await client.get(f"/api/v1/bookings/{booking['id']}/guest-site", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["indemnity"]["guest_name"] == "Sipho Later"
    assert (await _submission_for(db, mail.id)).status == "matched"


async def test_two_stays_in_the_window_go_to_review(client: AsyncClient, admin_user, tenants, db):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 Twin Unit", tenant_id=fern42.id,
                               guest_slug="gs1-twin-unit")
    first = await _booking(client, headers, prop["id"], date(2031, 6, 1), nights=1)
    second = await _booking(client, headers, prop["id"], date(2031, 6, 2), nights=1)
    subject, body = _guest_mail("Naledi Twin", "gs1.naledi@example.com",
                                "gs1-twin-unit", date(2031, 6, 1))
    mail = await _add_mail(db, fern42.id, subject, body)

    r = await client.get("/api/v1/indemnities", headers=headers)
    assert r.status_code == 200
    row = next(x for x in r.json() if x["mail_id"] == mail.id)
    assert row["status"] == "ambiguous"
    assert {c["id"] for c in row["candidates"]} == {first["id"], second["id"]}

    r = await client.patch(f"/api/v1/indemnities/{row['id']}", headers=headers,
                           json={"booking_id": second["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "matched"
    assert r.json()["matched_manually"] is True

    # A later automatic pass never overrides a human's choice.
    await indemnity.ingest_pending(db)
    sub = await _submission_for(db, mail.id)
    assert sub.booking_id == second["id"]


async def test_test_submissions_and_foreign_senders_are_left_alone(
    client: AsyncClient, admin_user, tenants, db
):
    _, fern42 = tenants
    mail = await _add_mail(db, fern42.id, DE_SUBJECT, DE_MAIL)
    spoof = await _add_mail(db, fern42.id, DE_SUBJECT.replace("TEST 2 DE", "Spoof"),
                            DE_MAIL.replace("(TEST 2 DE)", ""), sender="someone@example.com")
    persons_before = len((await db.exec(select(Person.id))).all())
    await indemnity.ingest_pending(db)
    assert (await _submission_for(db, mail.id)).status == "test"
    # A subject is not a credential: only the configured sender counts.
    assert (await db.exec(select(IndemnitySubmission).where(
        IndemnitySubmission.mail_id == spoof.id
    ))).first() is None
    assert len((await db.exec(select(Person.id))).all()) == persons_before


async def test_indemnity_list_is_scoped_to_held_companies(client: AsyncClient, admin_user, tenants, db):
    umber, fern42 = tenants
    admin_headers = auth_headers(admin_user)
    subject, body = _guest_mail("Scoped Guest", "gs1.scoped@example.com",
                                "gs1-nowhere", date(2031, 7, 7))
    mail = await _add_mail(db, fern42.id, subject, body)
    await create_user_via_api(client, admin_headers, umber.id, "gs1_umber_only@example.com",
                              tenant_ids=[umber.id])
    login = await client.post("/api/v1/auth/login", data={
        "username": "gs1_umber_only@example.com", "password": "TestPass123"})
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}
    r = await client.get("/api/v1/indemnities?status=all", headers=limited)
    assert r.status_code == 200
    assert mail.id not in {x["mail_id"] for x in r.json()}
    sub = await _submission_for(db, mail.id)
    r = await client.patch(f"/api/v1/indemnities/{sub.id}", headers=limited,
                           json={"booking_id": None})
    assert r.status_code in (403, 404)


# ── Templates, language, placeholders ────────────────────────────


@pytest.fixture
def smtp_capture(monkeypatch):
    sent: list = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: sent.append(msg))
    account = MailAccount(
        key="fern42", tenant_name="fern42", address="info@fern42.example", display_name="Fern42",
        imap_host="imap.test", imap_port=993, imap_user="info@fern42.example", imap_password="x",
        smtp_host="smtp.test", smtp_port=465, smtp_user="info@fern42.example", smtp_password="x",
    )

    async def _company_account(session, tenant_id):  # noqa: ARG001
        return account

    monkeypatch.setattr(guest_automation, "get_company_account_for_tenant", _company_account)
    return sent


async def test_german_guest_gets_german_text_and_links(
    client: AsyncClient, admin_user, tenants, smtp_capture, indemnity_online_on
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 Lang Unit", tenant_id=fern42.id,
                               guest_slug="gs1-lang-unit")
    # Template override for this unit, EN + DE, using the new placeholders.
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "indemnity_reminder",
        "subject": "EN {{property_name}}",
        "body_html": "<p>EN {{indemnity_url}} {{booklet_url}}</p>",
        "subject_de": "DE {{property_name}}",
        "body_html_de": "<p>DE {{indemnity_url}} {{booklet_url}}</p>",
    })
    assert r.status_code == 200, r.text
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Heidi", "last_name": "Deutsch", "primary_email": "gs1.heidi@example.com",
        "tenant_id": fern42.id, "language": "de",
    })
    person_id = r.json()["id"]
    booking = await _booking(client, headers, prop["id"], date(2031, 8, 8),
                             guest_name="Heidi Deutsch", guest_email="gs1.heidi@example.com")
    # Link the person explicitly (the email match did it already, but say so).
    assert booking["crm_person_id"] == person_id

    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/indemnity_reminder", headers=headers)
    assert r.status_code == 200, r.text
    preview = r.json()
    assert preview["language"] == "de"
    assert preview["subject"] == "DE GS1 Lang Unit"
    assert "https://guest-site.example/de/guest/indemnity?unit=gs1-lang-unit" in preview["body_html"]
    assert "https://guest-site.example/de/guest/gs1-lang-unit<" in preview["body_html"]
    # Review round: paragraphs carry spacing, links are visibly links.
    assert '<p style="margin:0 0 14px 0">' in preview["body_html"]

    r = await client.post(
        f"/api/v1/bookings/{booking['id']}/automation/send/indemnity_reminder",
        headers=headers, json={},
    )
    assert r.status_code == 200, r.text
    assert smtp_capture and smtp_capture[-1]["Subject"] == "DE GS1 Lang Unit"

    # Switch the guest to English: same booking, English text and links.
    r = await client.put(f"/api/v1/persons/{person_id}", headers=headers, json={"language": "en"})
    assert r.status_code == 200, r.text
    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/indemnity_reminder", headers=headers)
    assert r.json()["subject"] == "EN GS1 Lang Unit"
    assert "https://guest-site.example/guest/indemnity?unit=gs1-lang-unit" in r.json()["body_html"]
    # The guest-site booklet wins over a stored PDF link once a slug exists.
    assert "https://guest-site.example/guest/gs1-lang-unit" in r.json()["body_html"]


async def test_empty_german_fields_fall_back_to_english(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 Fallback Unit", tenant_id=fern42.id)
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "EN only", "body_html": "<p>EN body</p>",
        "subject_de": "", "body_html_de": "<p></p>",
    })
    assert r.status_code == 200
    assert r.json()["subject_de"] is None and r.json()["body_html_de"] is None
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Klaus", "last_name": "Fallback", "primary_email": "gs1.klaus@example.com",
        "tenant_id": fern42.id, "language": "de",
    })
    booking = await _booking(client, headers, prop["id"], date(2031, 9, 9),
                             guest_name="Klaus Fallback", guest_email="gs1.klaus@example.com")
    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/on_booking", headers=headers)
    assert r.json()["subject"] == "EN only"


async def test_unknown_placeholder_in_german_text_is_refused(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": None, "touchpoint": "during_stay",
        "subject": "ok", "body_html": "<p>ok</p>",
        "subject_de": "{{gast_name}}", "body_html_de": "<p>x</p>",
    })
    assert r.status_code == 422
    assert "gast_name" in r.text


def test_suggested_templates_only_use_known_placeholders():
    from app.services import rental_templates
    for t in rental_templates.GUEST_TEMPLATES:
        assert t.subject_de and t.body_html_de, t.touchpoint
        assert not guest_automation.unknown_placeholders(
            t.subject, t.body_html, t.subject_de, t.body_html_de
        ), t.touchpoint
    texts = {t.touchpoint: t for t in rental_templates.GUEST_TEMPLATES}
    # Who asks for the form has changed twice since GS-1 and is now settled in
    # GS-IND-BACK (the operator, 2026-12-20): the confirmation and both pre-arrival
    # mails ask again, the four mails after arrival do not, and the manual
    # reminder keeps its own wording. `test_gs_ind_back.py` owns that decision
    # in full, including where in the text the paragraph sits; here it is only
    # pinned so GS-1's own list cannot quietly disagree with it.
    assert "{{indemnity_url}}" in texts["indemnity_reminder"].body_html
    assert "{{indemnity_url}}" in texts["indemnity_reminder"].body_html_de
    asking = {t for t in texts if "{{indemnity_url}}" in texts[t].body_html}
    assert asking == {"on_booking", "before_7d", "before_7d_beds",
                      "indemnity_reminder"}, sorted(asking)
    # House rule: no typographic dashes in guest-facing texts.
    for t in rental_templates.GUEST_TEMPLATES:
        for text in (t.subject, t.body_html, t.subject_de, t.body_html_de):
            assert "—" not in text and "–" not in text, t.touchpoint


# ── Company contact ──────────────────────────────────────────────


async def test_contact_reaches_team_and_personal_signatures(
    client: AsyncClient, admin_user, tenants, db
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    r = await client.put(f"/api/v1/tenants/{fern42.id}", headers=headers, json={
        "contact_phone": "+27 72 000 0776", "contact_whatsapp": True,
        "contact_fallback": "Person A (on site): +27 00 000 0001\nPerson B: +27 00 000 0002",
    })
    assert r.status_code == 200, r.text
    assert r.json()["contact_phone"] == "+27 72 000 0776"
    assert r.json()["contact_whatsapp"] is True

    tenant = await db.get(Tenant, fern42.id)
    await db.refresh(tenant)
    account = MailAccount(
        key="fern42", tenant_name="fern42", address="info@fern42.example", display_name="Fern42",
        imap_host="i", imap_port=993, imap_user="u", imap_password="x",
        smtp_host="s", smtp_port=465, smtp_user="u", smtp_password="x",
    )
    team_html, team_text = guest_automation.render_team_signature(tenant, account)
    assert "+27 72 000 0776 (WhatsApp &amp; call)" in team_html
    assert 'href="https://wa.me/27720000776"' in team_html
    assert "If nobody answers" in team_html and "Person B: +27 00 000 0002" in team_text

    contact = guest_site.contact_of(tenant)
    admin_user.phone = "+27 76 000 0000"
    html, text = mail_smtp.render_signature(admin_user, account, contact)
    lines = text.splitlines()
    assert lines.index("Main line: +27 72 000 0776 (WhatsApp & call) · https://wa.me/27720000776") \
        < lines.index("Direct: +27 76 000 0000")
    # Without a configured number the Session 7 layout is untouched.
    html_old, _ = mail_smtp.render_signature(admin_user, account, None)
    assert "Main line" not in html_old and "+27 76 000 0000" in html_old

    # Clearing the number clears it, and does not store False as the number.
    r = await client.put(f"/api/v1/tenants/{fern42.id}", headers=headers,
                         json={"contact_phone": None})
    assert r.json()["contact_phone"] is None


# ── Bell ─────────────────────────────────────────────────────────


async def test_bell_asks_three_days_before_arrival(
    client: AsyncClient, admin_user, tenants, db, session_factory, indemnity_online_on
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 Bell Unit", tenant_id=fern42.id,
                               guest_slug="gs1-bell-unit")
    soon = await _booking(client, headers, prop["id"], business_today() + timedelta(days=2),
                          guest_name="Bell Guest")
    later = await _booking(client, headers, prop["id"], business_today() + timedelta(days=6),
                           guest_name="Later Guest")

    async def keys() -> set[str]:
        # The UNCAPPED feed: the endpoint shows five per source, and by the
        # end of a full run other files' stays fill those (test_notifications
        # explains the trap).
        async with session_factory() as s:
            perms = await load_permissions(s, admin_user)
            feeds = await build_feed(s, admin_user, perms)
        return {i.key for f in feeds if f.key == "bookings" for i in f.items}

    r = await client.get("/api/v1/notifications", headers=headers)
    assert r.status_code == 200, r.text
    assert f"booking:{soon['id']}:indemnity" in await keys()
    assert f"booking:{later['id']}:indemnity" not in await keys()

    r = await client.get(f"/api/v1/bookings/{soon['id']}/guest-site", headers=headers)
    assert r.json()["reminder_due"] is True

    subject, body = _guest_mail("Bell Guest", "gs1.bell@example.com", "gs1-bell-unit",
                                business_today() + timedelta(days=2))
    mail = await _add_mail(db, fern42.id, subject, body)
    # The bell reads, it never ingests: the form is still "missing" there…
    assert f"booking:{soon['id']}:indemnity" in await keys()
    assert (await db.exec(select(IndemnitySubmission).where(
        IndemnitySubmission.mail_id == mail.id))).first() is None
    # …until the hourly pass (or opening the booking) has read it.
    await indemnity.ingest_pending(db)
    assert f"booking:{soon['id']}:indemnity" not in await keys()


# ── Units: slug and inventory ────────────────────────────────────


async def test_guest_slug_is_validated_and_unique(client: AsyncClient, admin_user, tenants):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    a = await make_property(client, headers, name="GS1 Slug A", tenant_id=fern42.id,
                            guest_slug="  GS1-Slug-A ")
    assert a["guest_slug"] == "gs1-slug-a"
    assert a["guest_links"]["indemnity"].endswith("/guest/indemnity?unit=gs1-slug-a")
    r = await client.post("/api/v1/properties", headers=headers, json={
        "name": "GS1 Slug B", "tenant_id": fern42.id, "guest_slug": "gs1-slug-a"})
    assert r.status_code == 409
    r = await client.post("/api/v1/properties", headers=headers, json={
        "name": "GS1 Slug C", "tenant_id": fern42.id, "guest_slug": "has space"})
    assert r.status_code == 422
    r = await client.put(f"/api/v1/properties/{a['id']}", headers=headers, json={"guest_slug": ""})
    assert r.status_code == 200
    assert r.json()["guest_slug"] is None and r.json()["guest_links"] is None


async def test_inventory_edit_copy_and_isolation(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    a = await make_property(client, headers, name="GS1 Inv A", tenant_id=fern42.id)
    b = await make_property(client, headers, name="GS1 Inv B", tenant_id=fern42.id)

    r = await client.get(f"/api/v1/properties/{a['id']}/inventory", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["items"] == []
    # The Mountain View guide, one object per line, with its counts.
    plates = next(i for i in data["suggestion"] if i["name"] == "Plates")
    assert plates == {"section": "Kitchen", "name": "Plates", "quantity": "6"}
    assert {i["section"] for i in data["suggestion"]} >= {"Kitchen", "Bathroom", "Safety"}

    r = await client.put(f"/api/v1/properties/{a['id']}/inventory", headers=headers, json={
        "items": [
            {"section": "Kitchen", "name": "Plates", "quantity": " 6 "},
            {"section": "Kitchen", "name": "Kettle", "quantity": ""},
            {"section": "Safety", "name": "Fire extinguisher"},
        ]})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["name"] for i in items] == ["Plates", "Kettle", "Fire extinguisher"]
    assert items[0]["quantity"] == "6" and items[1]["quantity"] is None

    r = await client.post(f"/api/v1/properties/{b['id']}/inventory/copy", headers=headers,
                          json={"from_property_id": a["id"]})
    assert r.status_code == 200
    assert [i["name"] for i in r.json()["items"]] == ["Plates", "Kettle", "Fire extinguisher"]

    await create_user_via_api(client, headers, umber.id, "gs1_inv_umber@example.com",
                              tenant_ids=[umber.id])
    login = await client.post("/api/v1/auth/login", data={
        "username": "gs1_inv_umber@example.com", "password": "TestPass123"})
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}
    r = await client.get(f"/api/v1/properties/{a['id']}/inventory", headers=limited)
    assert r.status_code in (403, 404)

    # Deleting a unit takes its inventory with it (no FK error).
    r = await client.delete(f"/api/v1/properties/{b['id']}", headers=headers)
    assert r.status_code == 204, r.text


# ── Review round 2026-10-08 ──────────────────────────────────────


def test_email_html_gets_spacing_and_visible_links():
    out = guest_automation.email_ready_html(
        '<p>Hi</p><p style="x">kept</p><pre>raw</pre><a href="https://x.test">link</a>'
    )
    assert out.startswith('<p style="margin:0 0 14px 0">Hi</p>')
    assert '<p style="x">kept</p>' in out          # an author's own style wins
    assert "<pre>raw</pre>" in out                  # <pre> is not a <p>
    assert '<a style="color:#1a5fb4;text-decoration:underline" href="https://x.test">' in out


def test_templates_link_text_never_the_bare_url():
    """the operator: links as linked text, not the URL in full length."""
    import re
    from app.services import rental_templates
    for t in rental_templates.GUEST_TEMPLATES:
        for body in (t.body_html, t.body_html_de):
            assert not re.search(r">\s*\{\{\w+_url\}\}\s*</a>", body), t.touchpoint
            assert "{{before_booking_url}}" not in body
    on_booking = rental_templates.guest_template_by_touchpoint("on_booking")
    assert "day before" not in on_booking.body_html      # arrival is in the folder
    assert "Tag vor" not in on_booking.body_html_de


async def test_indemnity_is_anonymized_after_three_years(client: AsyncClient, tenants, db):
    _, fern42 = tenants
    subject, body = _guest_mail("Old Guest", "gs1.old@example.com", "gs1-old-unit",
                                date(2031, 1, 1))
    mail = await _add_mail(db, fern42.id, subject, body)
    await indemnity.ingest_pending(db)
    sub = await _submission_for(db, mail.id)
    assert sub.guest_email == "gs1.old@example.com"

    # 3 years and a day after the submission: blanked, the fact stays.
    later = sub.submitted_at.replace(year=sub.submitted_at.year + 3) + timedelta(days=1)
    assert await indemnity.anonymize_expired(db, now=later) >= 1
    await db.commit()
    sub = await _submission_for(db, mail.id)
    assert sub.anonymized_at is not None
    assert (sub.guest_name, sub.guest_email, sub.guest_phone, sub.signature,
            sub.ip_address, sub.person_id) == (None,) * 6
    assert sub.text_version == "2026-10-07" and sub.unit_slug == "gs1-old-unit"
    # A day short of three years: untouched.
    assert indemnity.retention_cutoff(datetime(2029, 2, 28)) == datetime(2026, 2, 28)


# ── NightsBridge booking mails ───────────────────────────────────

NB_BOOKING = (FIXTURES / "nightsbridge_booking.html").read_text(encoding="utf-8")
NB_CANCEL = (FIXTURES / "nightsbridge_cancel.html").read_text(encoding="utf-8")


def _nb_new(ref: str, room: str, arrive: date, leave: date, email: str) -> tuple[str, str]:
    """The real (anonymised) booking mail with its key fields swapped."""
    def long(d: date) -> str:
        return d.strftime("%A, ") + str(d.day) + d.strftime(" %B %Y")
    body = (NB_BOOKING.replace("NB-120000001", ref)
            .replace("Saturday, 11 December 2027", long(arrive))
            .replace("Thursday, 16 December 2027", long(leave))
            .replace("Lake Side Studio", room)
            .replace("aexamp.100001@guest.booking.com", email))
    return f"Booking for Fern42 (10001) - Booking.com, {long(arrive)}", body


def _nb_cancel(ref: str, room: str) -> tuple[str, str]:
    # The real mail writes the hyphen as an entity: "NB&#45;120000002".
    body = (NB_CANCEL.replace("NB&#45;120000002", ref).replace("NB-120000002", ref)
            .replace("Lake Side Studio", room))
    return f"Cancellation of Booking ID - {ref.removeprefix('NB-')}", body


def test_unit_names_ignore_a_trailing_bracket():
    from app.services.nightsbridge_mail import unit_key
    assert unit_key("Garden Retreat (Cottage)") == unit_key("Garden Retreat") == "garden retreat"
    assert unit_key("  Lake  Side Studio ") == "lake side studio"
    assert unit_key("Meadow Side Studio") != unit_key("Lake Side Studio")


def test_parse_real_nightsbridge_mails():
    from app.services import nightsbridge_mail as nb
    p = nb.parse_mail("Booking for Fern42 (10001) - Booking.com, Saturday, 11 December 2027",
                      NB_BOOKING)
    assert (p.kind, p.nb_ref, p.source_label, p.room_name) == (
        "new", "NB-120000001", "Booking.com", "Lake Side Studio")
    assert (p.arrival, p.departure) == (date(2027, 12, 11), date(2027, 12, 16))
    assert p.guest_name == "Anna Example"
    assert p.guest_email == "aexamp.100001@guest.booking.com"
    assert p.guest_phone == "+49 1500 0000001"
    assert p.adults == 2 and str(p.total_amount) == "13000.00"   # Total, not Deposit
    assert p.ota_ref == "6800000001"

    c = nb.parse_mail("Cancellation of Booking ID - 120000002", NB_CANCEL)
    assert (c.kind, c.nb_ref, c.room_name) == ("cancel", "NB-120000002", "Lake Side Studio")
    assert (c.arrival, c.departure) == (date(2027, 12, 4), date(2027, 12, 11))
    assert nb.classify("NightsBridge - Statement of Account for Fern42") is None


async def test_nightsbridge_creates_updates_and_cancels(client: AsyncClient, admin_user, tenants, db):
    from app.services import nightsbridge_mail as nb
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 NB Studio", tenant_id=fern42.id)

    subject, body = _nb_new("NB-130000001", "GS1 NB Studio", date(2032, 2, 1),
                            date(2032, 2, 4), "nb.one@guest.booking.com")
    await _add_mail(db, fern42.id, subject, body, sender="booking@nightsbridge.co.za")
    await nb.ingest_pending(db)
    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    [b] = r.json()
    assert b["platform_ref"] == "NB-130000001" and b["source"] == "nightsbridge_mail"
    assert (b["check_in"], b["check_out"], b["status"]) == ("2032-02-01", "2032-02-04", "confirmed")
    assert b["channel"] == "booking_com" and b["guests_count"] == 2
    assert b["booking_value"] == "13000.00"
    assert b["crm_person_id"] is not None            # guest is a CRM contact
    r = await client.get(f"/api/v1/bookings/{b['id']}/checklist", headers=headers)
    assert r.json() == []                            # no automatic list (review round)

    # The same NB booking again with new dates → the SAME row moves.
    subject, body = _nb_new("NB-130000001", "GS1 NB Studio", date(2032, 2, 2),
                            date(2032, 2, 5), "nb.one@guest.booking.com")
    await _add_mail(db, fern42.id, subject, body, sender="booking@nightsbridge.co.za")
    await nb.ingest_pending(db)
    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    [b2] = r.json()
    assert b2["id"] == b["id"] and b2["check_in"] == "2032-02-02"

    # Cancellation by NB id.
    subject, body = _nb_cancel("NB-130000001", "GS1 NB Studio")
    await _add_mail(db, fern42.id, subject, body, sender="noreply@nightsbridge.co.za")
    await nb.ingest_pending(db)
    r = await client.get(f"/api/v1/bookings/{b['id']}", headers=headers)
    assert r.json()["status"] == "cancelled"


async def test_nightsbridge_completes_a_matching_block_instead_of_doubling(
    client: AsyncClient, admin_user, tenants, db
):
    """The iCal ghost case: a block on the same unit and the SAME dates is the
    booking, so it is completed, not duplicated. A partial overlap is not."""
    from app.services import nightsbridge_mail as nb
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 NB Twin", tenant_id=fern42.id)
    block = await _booking(client, headers, prop["id"], date(2032, 3, 10), nights=3,
                           status="blocked")
    other = await _booking(client, headers, prop["id"], date(2032, 3, 20), nights=3,
                           guest_name="Typed By Hand")

    subject, body = _nb_new("NB-130000002", "GS1 NB Twin", date(2032, 3, 10),
                            date(2032, 3, 13), "nb.two@guest.booking.com")
    await _add_mail(db, fern42.id, subject, body, sender="booking@nightsbridge.co.za")
    subject, body = _nb_new("NB-130000003", "GS1 NB Twin", date(2032, 3, 21),
                            date(2032, 3, 23), "nb.three@guest.booking.com")
    await _add_mail(db, fern42.id, subject, body, sender="booking@nightsbridge.co.za")
    await nb.ingest_pending(db)

    r = await client.get(f"/api/v1/bookings?property_id={prop['id']}", headers=headers)
    rows = {b["id"]: b for b in r.json()}
    assert rows[block["id"]]["status"] == "confirmed"
    assert rows[block["id"]]["platform_ref"] == "NB-130000002"
    assert rows[block["id"]]["guest_email"] == "nb.two@guest.booking.com"
    assert len(rows) == 3                            # partial overlap → its own row
    assert rows[other["id"]]["guest_name"] == "Typed By Hand"
    assert rows[other["id"]]["platform_ref"] is None


async def test_nightsbridge_unknown_unit_waits_for_a_human(
    client: AsyncClient, admin_user, tenants, db
):
    from app.services import nightsbridge_mail as nb
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    subject, body = _nb_new("NB-130000004", "GS1 Not Yet Renamed", date(2032, 4, 1),
                            date(2032, 4, 3), "nb.four@guest.booking.com")
    mail = await _add_mail(db, fern42.id, subject, body, sender="booking@nightsbridge.co.za")
    # A cancellation of a stay the ERP never saw: review, never a guess.
    subject, body = _nb_cancel("NB-139999999", "GS1 NB Studio")
    cancel = await _add_mail(db, fern42.id, subject, body, sender="noreply@nightsbridge.co.za")

    r = await client.get("/api/v1/booking-imports", headers=headers)
    assert r.status_code == 200, r.text
    rows = {x["mail_id"]: x for x in r.json()}
    assert rows[mail.id]["status"] == "unmatched" and "GS1 Not Yet Renamed" in rows[mail.id]["error"]
    assert rows[cancel.id]["status"] == "unmatched"

    # Renaming the unit settles it on the next pass, nobody touches the mail.
    prop = await make_property(client, headers, name="GS1 Not Yet Renamed", tenant_id=fern42.id)
    await nb.ingest_pending(db)
    r = await client.get("/api/v1/booking-imports?status=all", headers=headers)
    row = next(x for x in r.json() if x["mail_id"] == mail.id)
    assert row["status"] == "created" and row["property_id"] == prop["id"]

    r = await client.patch(f"/api/v1/booking-imports/{rows[cancel.id]['id']}", headers=headers,
                           json={"dismiss": True})
    assert r.status_code == 200 and r.json()["status"] == "dismissed"

    # Company scope: a user without Fern42 sees none of it.
    await create_user_via_api(client, headers, umber.id, "gs1_nb_umber@example.com",
                              tenant_ids=[umber.id])
    login = await client.post("/api/v1/auth/login", data={
        "username": "gs1_nb_umber@example.com", "password": "TestPass123"})
    limited = {"Authorization": f"Bearer {login.json()['access_token']}"}
    r = await client.get("/api/v1/booking-imports?status=all", headers=limited)
    assert mail.id not in {x["mail_id"] for x in r.json()}


async def test_nightsbridge_unit_chosen_by_hand(client: AsyncClient, admin_user, tenants, db):
    from app.services import nightsbridge_mail as nb
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="GS1 NB Other Name", tenant_id=fern42.id)
    subject, body = _nb_new("NB-130000005", "Some NightsBridge Name", date(2032, 5, 1),
                            date(2032, 5, 3), "nb.five@guest.booking.com")
    mail = await _add_mail(db, fern42.id, subject, body, sender="booking@nightsbridge.co.za")
    await nb.ingest_pending(db)
    r = await client.get("/api/v1/booking-imports", headers=headers)
    row = next(x for x in r.json() if x["mail_id"] == mail.id)
    r = await client.patch(f"/api/v1/booking-imports/{row['id']}", headers=headers,
                           json={"property_id": prop["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "created" and r.json()["booking_id"]


# ── Found at the first deploy (2026-10-08) ───────────────────────


async def test_other_website_forms_are_not_indemnities(client: AsyncClient, tenants, db):
    """website@fern42 also sends the booking-request form and others. The
    first pass on the box filed three of them as "unreadable" submissions.
    Subjects below are the real ones from the box."""
    _, fern42 = tenants
    request = await _add_mail(
        db, fern42.id, "[Ecoresort Riverbend] Booking request – Test Person (Claude test)",
        "<p>Booking request</p><div><strong>Name</strong>: Test Person</div>",
    )
    other = await _add_mail(
        db, fern42.id, "[Ecoresort Riverbend] Willow – Dana and Yorick Marlow", "<p>x</p>",
    )
    await indemnity.ingest_pending(db)
    for mail in (request, other):
        assert (await db.exec(select(IndemnitySubmission).where(
            IndemnitySubmission.mail_id == mail.id))).first() is None

    # Self-heal: a row the old code made from such a mail disappears.
    db.add(IndemnitySubmission(tenant_id=fern42.id, mail_id=request.id, status="unreadable",
                               error="Missing in the mail: arrival, unit"))
    await db.commit()
    report = await indemnity.ingest_pending(db)
    assert report["dropped"] >= 1
    assert (await db.exec(select(IndemnitySubmission).where(
        IndemnitySubmission.mail_id == request.id))).first() is None
    assert indemnity.is_indemnity_subject(
        "[Ecoresort Riverbend] Indemnity – Tobias Hazel (TEST) – lake-view-studio from 2026-10-20")
