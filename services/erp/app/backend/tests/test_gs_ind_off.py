"""GS-IND-OFF (2026-10-10): the online indemnity is switched off, not removed.

the operator: the indemnity is signed on paper at check-in. Off takes away what ASKS
for the online form (the confirmation's paragraph, the reminder mail, the bell,
the copyable link); it keeps what READS (ingest, matching, "confirmed ✓").
On brings the GS-1 behaviour back — the GS-1/GS-2 tests run with it on through
the `indemnity_online_on` fixture.
"""
import importlib.util
from datetime import date, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import delete

from app.core.timezone import business_today
from app.models.app_setting import AppSetting
from app.services import rental_templates
from app.services.notifications_feed import build_feed
from app.services.permission_loading import load_permissions
from tests.conftest import auth_headers
from tests.test_gs1_guest_site import (  # noqa: F401  (fixtures)
    _add_mail,
    _booking,
    _guest_mail,
    db,
    smtp_capture,
)
from tests.test_properties import make_property

_MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic" / "versions" / "c3e8a1f5d7b2_gs_ind_off_indemnity_paragraph.py"
)


@pytest.fixture(autouse=True)
async def no_switch_row(session_factory):
    """The suite shares one database: a switch row left behind here would turn
    the online indemnity on or off for every file that runs after this one."""
    async def _clear():
        async with session_factory() as s:
            await s.exec(delete(AppSetting).where(AppSetting.key == "indemnity_online"))
            await s.commit()

    await _clear()
    yield
    await _clear()


def _migration():
    spec = importlib.util.spec_from_file_location("gs_ind_off_migration", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _on_booking():
    return rental_templates.guest_template_by_touchpoint("on_booking")


def _without_paragraph(lang: str) -> str:
    """The on_booking text as GS-IND-OFF left it: today's default minus the
    paragraph that GS-IND-BACK put back in. That is the text this migration was
    written against, so it is what its guard has to be measured on."""
    tpl = _on_booking()
    body = tpl.body_html if lang == "en" else tpl.body_html_de
    return rental_templates.without_indemnity_paragraph(body)


def _with_paragraph(body: str, lang: str) -> str:
    """The on_booking text as it stood before GS-IND-OFF: the paragraph sat
    right after the "thank you for booking" paragraph (second </p>)."""
    first = body.index("</p>") + 4
    second = body.index("</p>", first) + 4
    return body[:second] + rental_templates.INDEMNITY_PARAGRAPH[lang] + body[second:]


async def _bell_keys(session_factory, user) -> set[str]:
    async with session_factory() as s:
        perms = await load_permissions(s, user)
        feeds = await build_feed(s, user, perms)
    return {i.key for f in feeds if f.key == "bookings" for i in f.items}


# ── Texts ────────────────────────────────────────────────────────


def test_the_default_confirmation_asks_again_but_off_takes_it_back_out():
    """Changed by GS-IND-BACK (the operator, 2026-12-20): the default text carries the
    paragraph again, so "off" is no longer a property of the TEXT — it is the
    switch taking the ask out of whatever text is about to be sent. The
    end-to-end proof is `test_off_confirmation_mail_carries_no_indemnity_*`
    below, which sends the default and reads the mail.
    """
    tpl = _on_booking()
    assert rental_templates.INDEMNITY_PARAGRAPH["en"] in tpl.body_html
    assert rental_templates.INDEMNITY_PARAGRAPH["de"] in tpl.body_html_de
    assert "{{indemnity_url}}" not in rental_templates.without_indemnity_paragraph(tpl.body_html)
    assert "{{indemnity_url}}" not in rental_templates.without_indemnity_paragraph(tpl.body_html_de)
    # The reminder keeps its text: switching back must not need a rewrite.
    assert "{{indemnity_url}}" in rental_templates.guest_template_by_touchpoint(
        "indemnity_reminder").body_html


def test_migration_strings_are_the_kept_constant():
    """The migration is self-contained; this holds it to the code's copy."""
    assert _migration().PARAGRAPH == rental_templates.INDEMNITY_PARAGRAPH


def test_migration_removes_only_the_paragraph_byte_exact():
    m = _migration()
    for lang, now in (("en", _without_paragraph("en")), ("de", _without_paragraph("de"))):
        before = _with_paragraph(now, lang)
        assert before != now
        assert m.strip_paragraph(before, lang) == now
        # The editor's spelling of the link (it adds target/rel) is found too.
        other = m.spellings(lang)[1]
        assert other != m.PARAGRAPH[lang]
        assert m.strip_paragraph(now.replace("</p>", "</p>" + other, 1), lang) is not None


def test_migration_leaves_a_reworded_or_doubled_text_alone():
    m = _migration()
    reworded = "<p>Hi</p><p>Please <a href=\"{{indemnity_url}}\">sign online</a>.</p>"
    assert m.strip_paragraph(reworded, "en") is None
    doubled = "<p>Hi</p>" + m.PARAGRAPH["en"] * 2
    assert m.strip_paragraph(doubled, "en") is None
    assert m.strip_paragraph(None, "de") is None
    assert m.strip_paragraph(_without_paragraph("en"), "en") is None  # already clean


# ── Switch ───────────────────────────────────────────────────────


async def test_switch_is_off_by_default_and_refuses_a_guessed_value(
    client: AsyncClient, admin_user
):
    headers = auth_headers(admin_user)
    r = await client.get("/api/v1/indemnity/settings", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"online": False}

    r = await client.put("/api/v1/settings/indemnity_online", headers=headers, json={"value": "yes"})
    assert r.status_code == 422
    r = await client.put("/api/v1/settings/indemnity_online", headers=headers, json={"value": "true"})
    assert r.status_code == 200, r.text
    assert (await client.get("/api/v1/indemnity/settings", headers=headers)).json() == {"online": True}
    r = await client.put("/api/v1/settings/indemnity_online", headers=headers, json={"value": ""})
    assert r.status_code == 200
    assert (await client.get("/api/v1/indemnity/settings", headers=headers)).json() == {"online": False}


async def test_a_row_saying_false_beats_an_environment_saying_on(
    client: AsyncClient, admin_user, indemnity_online_on
):
    headers = auth_headers(admin_user)
    assert (await client.get("/api/v1/indemnity/settings", headers=headers)).json() == {"online": True}
    await client.put("/api/v1/settings/indemnity_online", headers=headers, json={"value": "false"})
    assert (await client.get("/api/v1/indemnity/settings", headers=headers)).json() == {"online": False}


# ── Off: nothing asks for the online form ────────────────────────


async def test_off_confirmation_mail_carries_no_indemnity_en_and_de(
    client: AsyncClient, admin_user, tenants, smtp_capture
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="IndOff Mail Unit", tenant_id=fern42.id,
                               guest_slug="indoff-mail-unit")
    tpl = _on_booking()
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": tpl.subject, "body_html": tpl.body_html,
        "subject_de": tpl.subject_de, "body_html_de": tpl.body_html_de,
    })
    assert r.status_code == 200, r.text

    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Dora", "last_name": "Deutsch", "primary_email": "indoff.dora@example.com",
        "tenant_id": fern42.id, "language": "de",
    })
    assert r.status_code in (200, 201), r.text
    en = await _booking(client, headers, prop["id"], date(2031, 9, 1),
                        guest_name="Ed English", guest_email="indoff.ed@example.com")
    de = await _booking(client, headers, prop["id"], date(2031, 9, 10),
                        guest_name="Dora Deutsch", guest_email="indoff.dora@example.com")

    for booking, marker in ((en, "indemnity"), (de, "Haftungserkl")):
        r = await client.post(
            f"/api/v1/bookings/{booking['id']}/automation/send/on_booking", headers=headers, json={})
        assert r.status_code == 200, r.text
        body = smtp_capture[-1].get_body(("html",)).get_content()
        assert "guest folder" in body.lower() or "Gästemappe" in body
        assert marker.lower() not in body.lower()
        assert "/guest/indemnity" not in body


async def test_off_template_with_indemnity_url_still_renders(
    client: AsyncClient, admin_user, tenants
):
    """A template of one's own that still carries {{indemnity_url}} is no
    error: the placeholder stays known and filled."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="IndOff Own Unit", tenant_id=fern42.id,
                               guest_slug="indoff-own-unit")
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "on_booking",
        "subject": "Own", "body_html": "<p>Form: {{indemnity_url}}</p>",
    })
    assert r.status_code == 200, r.text
    booking = await _booking(client, headers, prop["id"], date(2031, 10, 1),
                             guest_name="Own Guest", guest_email="indoff.own@example.com")
    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/on_booking", headers=headers)
    assert r.status_code == 200, r.text
    assert "/guest/indemnity?unit=indoff-own-unit" in r.json()["body_html"]


async def test_off_reminder_is_not_offered_and_not_sendable(
    client: AsyncClient, admin_user, tenants, smtp_capture
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="IndOff Reminder Unit", tenant_id=fern42.id,
                               guest_slug="indoff-reminder-unit")
    booking = await _booking(client, headers, prop["id"], business_today() + timedelta(days=2),
                             guest_name="Rita Reminder", guest_email="indoff.rita@example.com")

    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    assert r.status_code == 200, r.text
    listed = {t["touchpoint"] for t in r.json()["touchpoints"]}
    assert "indemnity_reminder" not in listed
    assert {"on_booking", "bitcoin_payment"} <= listed

    r = await client.post(
        f"/api/v1/bookings/{booking['id']}/automation/send/indemnity_reminder",
        headers=headers, json={},
    )
    assert r.status_code == 422
    assert "paper" in r.json()["detail"]
    assert smtp_capture == []

    # The template itself stays editable and listed: it comes back with the switch.
    r = await client.get("/api/v1/guest-templates", headers=headers)
    assert "indemnity_reminder" in r.json()["touchpoints"]


async def test_off_no_bell_no_badge_but_a_matched_form_still_shows(
    client: AsyncClient, admin_user, tenants, db, session_factory
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="IndOff Bell Unit", tenant_id=fern42.id,
                               guest_slug="indoff-bell-unit")
    arrival = business_today() + timedelta(days=2)
    soon = await _booking(client, headers, prop["id"], arrival, guest_name="Bea Bell")

    assert f"booking:{soon['id']}:indemnity" not in await _bell_keys(session_factory, admin_user)
    r = await client.get(f"/api/v1/bookings/{soon['id']}/guest-site", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["indemnity_online"] is False
    assert r.json()["reminder_due"] is False
    assert r.json()["indemnity"] is None

    # A guest who still fills the form (old mail, QR card) is read and matched.
    subject, body = _guest_mail("Bea Bell", "indoff.bea@example.com", "indoff-bell-unit", arrival)
    await _add_mail(db, fern42.id, subject, body)
    r = await client.get(f"/api/v1/bookings/{soon['id']}/guest-site", headers=headers)
    assert r.json()["indemnity"] is not None


# ── On: today's behaviour ────────────────────────────────────────


async def test_on_reminder_offered_and_bell_rings(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """Switched on through the ROW, as Settings -> Instance does it."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/settings/indemnity_online", headers=headers, json={"value": "true"})
    assert r.status_code == 200, r.text
    prop = await make_property(client, headers, name="IndOn Unit", tenant_id=fern42.id,
                               guest_slug="indon-unit")
    booking = await _booking(client, headers, prop["id"], business_today() + timedelta(days=2),
                             guest_name="Otto Online")

    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    assert "indemnity_reminder" in {t["touchpoint"] for t in r.json()["touchpoints"]}
    r = await client.get(f"/api/v1/bookings/{booking['id']}/guest-site", headers=headers)
    assert r.json()["indemnity_online"] is True
    assert r.json()["reminder_due"] is True
    assert f"booking:{booking['id']}:indemnity" in await _bell_keys(session_factory, admin_user)
