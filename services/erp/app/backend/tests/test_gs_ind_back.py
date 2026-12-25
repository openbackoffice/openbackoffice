"""GS-IND-BACK (2026-12-20): the online indemnity is asked for again, in the
three guest mails that reach a guest before arrival, and in no new mail.

the operator: "ich möchte die indemnity mail wieder in die standard mails mit
reinnehmen ... ohne dass die leute zu viele mails bekommen." So the ask rides
along in `on_booking`, `before_7d` and `before_7d_beds`. The pair at the end is
the point: a unit with a splittable bed gets the beds mail INSTEAD of
`before_7d`, and the beds mail has no seeded row anywhere, so it is the mail
most easily forgotten and the one this file watches hardest.

What "off" means has moved with it: it is no longer a property of the TEXT (the
defaults ask), it is the switch taking the ask out of whatever is about to be
sent. `test_gs_ind_off.py` keeps the off side; this file keeps both sides of
the new arrangement.
"""
import importlib.util
from datetime import date
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlmodel import delete, select

from app.models.app_setting import AppSetting
from app.models.guest_message import GuestMessageTemplate
from app.services import guest_automation, rental_templates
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
    / "alembic" / "versions" / "e4c9b2a7f315_gs_ind_back_indemnity_in_guest_mails.py"
)

#: The three that ask, and the four that deliberately do not.
ASKING = ("on_booking", "before_7d", "before_7d_beds")
SILENT = ("before_1d", "during_stay", "after_3d", "review_7d")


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
    spec = importlib.util.spec_from_file_location("gs_ind_back_migration", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tpl(touchpoint: str):
    return rental_templates.guest_template_by_touchpoint(touchpoint)


def _bodies(touchpoint: str) -> list[tuple[str, str]]:
    tpl = _tpl(touchpoint)
    return [("en", tpl.body_html), ("de", tpl.body_html_de)]


# ── The texts ────────────────────────────────────────────────────


def test_three_mails_ask_and_the_others_do_not():
    """No new mail was added, and the ask did not spread into every mail: four
    of the scheduled texts stay as they were."""
    for touchpoint in ASKING:
        for lang, body in _bodies(touchpoint):
            assert rental_templates.INDEMNITY_PARAGRAPH[lang] in body, (touchpoint, lang)
            assert body.count("{{indemnity_url}}") == 1, (touchpoint, lang)
    for touchpoint in SILENT:
        for lang, body in _bodies(touchpoint):
            assert "{{indemnity_url}}" not in body, (touchpoint, lang)
    # The manual reminder is unchanged: it is still the last resort, not one of
    # the three, and nothing here added a touchpoint.
    assert "{{indemnity_url}}" in _tpl("indemnity_reminder").body_html
    assert guest_automation.MANUAL_TOUCHPOINTS == [
        "on_booking", "indemnity_reminder", "bitcoin_payment"]


def test_the_ask_sits_before_the_guest_folder_line():
    """Placement is the decision, not an accident: the asks together, the
    reading matter after them. A paragraph that drifts behind the sign-off
    would still be "in the mail" and read as an afterthought."""
    for touchpoint in ASKING:
        for lang, body in _bodies(touchpoint):
            folder = "{{booklet_url}}"
            assert body.index("{{indemnity_url}}") < body.index(folder), (touchpoint, lang)
            # and it is the LAST thing before that line, not somewhere above
            between = body[body.index(rental_templates.INDEMNITY_PARAGRAPH[lang]):body.index(folder)]
            assert between.count("<p>") == 2, (touchpoint, lang)


def test_the_two_pre_arrival_mails_ask_with_the_very_same_words():
    """`before_7d` and `before_7d_beds` are one mail for different units. Two
    wordings of one ask would drift, and nobody would see it: no guest ever
    gets both."""
    for lang in ("en", "de"):
        week = dict(_bodies("before_7d"))[lang]
        beds = dict(_bodies("before_7d_beds"))[lang]
        para = rental_templates.INDEMNITY_PARAGRAPH[lang]
        assert para in week and para in beds


def test_without_indemnity_paragraph_is_byte_exact():
    for touchpoint in ASKING:
        for lang, body in _bodies(touchpoint):
            out = rental_templates.without_indemnity_paragraph(body)
            assert out is not None and "{{indemnity_url}}" not in out
            # Nothing else was touched: the text minus exactly that paragraph.
            assert out == body.replace(rental_templates.INDEMNITY_PARAGRAPH[lang], "")
    # A sentence somebody wrote themselves is left alone, and so is a text that
    # never asked.
    own = '<p>Please sign here: <a href="{{indemnity_url}}">form</a></p>'
    assert rental_templates.without_indemnity_paragraph(own) is None
    assert rental_templates.without_indemnity_paragraph(_tpl("before_1d").body_html) is None
    assert rental_templates.without_indemnity_paragraph(None) is None
    # The spelling the rich-text editor saves is recognised as the same thing.
    editor = rental_templates.indemnity_spellings("en")[-1]
    assert editor != rental_templates.INDEMNITY_PARAGRAPH["en"]
    assert rental_templates.without_indemnity_paragraph(f"<p>Hi</p>{editor}") == "<p>Hi</p>"


# ── The migration ────────────────────────────────────────────────


def test_migration_strings_are_the_shipped_texts():
    """Self-contained migration, held to the code's copy: the paragraph it
    pastes and the anchor it pastes in front of."""
    m = _migration()
    assert m.PARAGRAPH == rental_templates.INDEMNITY_PARAGRAPH
    assert set(m.TOUCHPOINTS) == set(ASKING)
    for touchpoint in ASKING:
        for lang, body in _bodies(touchpoint):
            assert m.ANCHOR[(touchpoint, lang)] in body, (touchpoint, lang)


def test_migration_puts_the_paragraph_where_the_defaults_have_it():
    m = _migration()
    for touchpoint in ASKING:
        for lang, body in _bodies(touchpoint):
            before = rental_templates.without_indemnity_paragraph(body)
            assert m.add_paragraph(before, touchpoint, lang) == body, (touchpoint, lang)
            # The editor's spelling of the anchor is found too.
            other = m.spellings(m.ANCHOR[(touchpoint, lang)])[1]
            if other != m.ANCHOR[(touchpoint, lang)]:
                swapped = before.replace(m.ANCHOR[(touchpoint, lang)], other)
                assert m.add_paragraph(swapped, touchpoint, lang) is not None


def test_migration_runs_twice_without_asking_twice():
    """`deploy.sh` can run a migration twice over (ROADMAP: DEPLOY-MIG), and a
    second pass must change nothing AND say so as "already asks", not as the
    warning that tells the operator to paste a paragraph he already has."""
    m = _migration()
    for touchpoint in ASKING:
        for lang, body in _bodies(touchpoint):
            assert m.add_paragraph(body, touchpoint, lang) is None, (touchpoint, lang)
            assert m.already_asks(body, lang) is True, (touchpoint, lang)
            editor = rental_templates.indemnity_spellings(lang)[-1]
            already = rental_templates.without_indemnity_paragraph(body) + editor
            assert m.add_paragraph(already, touchpoint, lang) is None
            assert m.already_asks(already, lang) is True
    # A reworded text is the other case, and must not be mistaken for it.
    assert m.already_asks('<p>Sign here: {{indemnity_url}}</p>', "en") is False
    assert m.already_asks(None, "de") is False


def test_migration_leaves_a_reworded_text_alone():
    m = _migration()
    assert m.add_paragraph("<p>Hi</p><p>See the folder.</p>", "before_7d", "en") is None
    assert m.add_paragraph(None, "on_booking", "de") is None
    # An own sentence about the form: not ours to add a second one next to.
    own = '<p>Hi</p><p>Form: {{indemnity_url}}</p>' + m.ANCHOR[("before_7d", "en")]
    assert m.add_paragraph(own, "before_7d", "en") is None
    # The anchor twice over: which of the two is "the" guest-folder line is not
    # for a migration to guess.
    doubled = m.ANCHOR[("before_7d", "en")] * 2
    assert m.add_paragraph(doubled, "before_7d", "en") is None


def test_migration_skips_an_installation_without_a_guest_site():
    """Without a guest site {{indemnity_url}} renders empty, so the paragraph
    would be a dead link in three mails. The NI-1 row is the measure."""
    m = _migration()

    class _Conn:
        def __init__(self, value):
            self.value = value

        def execute(self, *_args, **_kwargs):
            conn = self

            class _R:
                def scalar(self):
                    return conn.value

            return _R()

    assert m.has_guest_site(_Conn("https://example.test")) is True
    assert m.has_guest_site(_Conn(None)) is False
    assert m.has_guest_site(_Conn("")) is False
    assert m.has_guest_site(_Conn("   ")) is False


# ── On: the guest is asked, in all three ─────────────────────────


async def _unit_and_booking(client, headers, tenant_id, name, slug, *, split=False,
                            templates=()):
    """A unit with a guest slug, the shipped default text saved on the UNIT for
    each touchpoint asked for (never globally: the suite shares one database),
    and one stay on it."""
    prop = await make_property(client, headers, name=name, tenant_id=tenant_id,
                               guest_slug=slug, bed_can_be_split=split)
    for touchpoint in templates:
        tpl = _tpl(touchpoint)
        r = await client.put("/api/v1/guest-templates", headers=headers, json={
            "property_id": prop["id"], "touchpoint": touchpoint,
            "subject": tpl.subject, "body_html": tpl.body_html,
            "subject_de": tpl.subject_de, "body_html_de": tpl.body_html_de,
        })
        assert r.status_code == 200, (touchpoint, r.text)
    booking = await _booking(client, headers, prop["id"], date(2032, 3, 1),
                             guest_name="Ina Indemnity", guest_email="ind.back@example.com")
    return prop, booking


async def test_on_all_three_mails_carry_the_prefilled_link(
    client: AsyncClient, admin_user, tenants, indemnity_online_on
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop, booking = await _unit_and_booking(
        client, headers, fern42.id, "IndBack Unit", "indback-unit",
        templates=("on_booking", "before_7d"))
    for touchpoint in ("on_booking", "before_7d"):
        r = await client.get(
            f"/api/v1/bookings/{booking['id']}/automation/preview/{touchpoint}", headers=headers)
        assert r.status_code == 200, (touchpoint, r.text)
        body = r.json()["body_html"]
        assert "/guest/indemnity?unit=indback-unit" in body, touchpoint
        # GS-2: the form opens prefilled, so the ask costs the guest two minutes.
        assert "arrival=2032-03-01" in body and "first_name=Ina" in body
        assert "guest folder" in body.lower()


async def test_on_the_beds_mail_asks_too_although_it_has_no_row(
    client: AsyncClient, admin_user, tenants, indemnity_online_on
):
    """The one that would have been missed: on a splittable unit the beds mail
    takes the place of `before_7d`, and it is served from the suggested text,
    not from a row anybody seeded."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop, booking = await _unit_and_booking(client, headers, fern42.id,
                                            "IndBack Beds Unit", "indback-beds", split=True)
    r = await client.get(f"/api/v1/bookings/{booking['id']}/automation", headers=headers)
    assert r.status_code == 200, r.text
    listed = {t["touchpoint"] for t in r.json()["touchpoints"]}
    assert "before_7d_beds" in listed and "before_7d" not in listed

    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/before_7d_beds", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()["body_html"]
    assert "/guest/indemnity?unit=indback-beds" in body
    assert "two single beds" in body


# ── Already answered: the ask drops, the mail stays ──────────────


async def test_the_beds_mail_keeps_its_question_and_only_loses_the_ask(
    client: AsyncClient, admin_user, tenants, db, indemnity_online_on
):
    """the operator, 2026-12-20: "die betten mail bleibt aber, wird einfach um
    indemnity ergänzt, sofern nicht schon beantwortet". Both halves measured on
    the same booking: the bed question is untouched throughout, and the ask goes
    once the stay's indemnity is in."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    arrival = date(2032, 4, 4)
    prop = await make_property(client, headers, name="IndBack Answered Unit",
                               tenant_id=fern42.id, guest_slug="indback-answered",
                               bed_can_be_split=True)
    booking = await _booking(client, headers, prop["id"], arrival,
                             guest_name="Ada Answered", guest_email="ind.answered@example.com")

    async def _preview() -> str:
        r = await client.get(
            f"/api/v1/bookings/{booking['id']}/automation/preview/before_7d_beds", headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["body_html"]

    before = await _preview()
    assert "/guest/indemnity?unit=indback-answered" in before
    assert "two single beds" in before

    # The guest confirms online; the website's mail is read and matched.
    subject, body = _guest_mail("Ada Answered", "ind.answered@example.com",
                               "indback-answered", arrival)
    await _add_mail(db, fern42.id, subject, body)
    r = await client.get(f"/api/v1/bookings/{booking['id']}/guest-site", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["indemnity"] is not None

    after = await _preview()
    assert "/guest/indemnity" not in after
    assert "confirm our indemnity" not in after.lower()
    # Everything else about the mail is the same, down to the guest folder link
    # that GS-2 marks as done.
    assert "two single beds" in after
    assert "indemnity=done" in after
    assert "Safe travels" in after and "{{" not in after


async def test_an_answered_stay_is_not_asked_by_the_other_two_either(
    client: AsyncClient, admin_user, tenants, db, indemnity_online_on
):
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    arrival = date(2032, 5, 5)
    prop = await make_property(client, headers, name="IndBack Answered Two",
                               tenant_id=fern42.id, guest_slug="indback-answered-two")
    for touchpoint in ("on_booking", "before_7d"):
        tpl = _tpl(touchpoint)
        r = await client.put("/api/v1/guest-templates", headers=headers, json={
            "property_id": prop["id"], "touchpoint": touchpoint,
            "subject": tpl.subject, "body_html": tpl.body_html,
            "subject_de": tpl.subject_de, "body_html_de": tpl.body_html_de,
        })
        assert r.status_code == 200, r.text
    booking = await _booking(client, headers, prop["id"], arrival,
                             guest_name="Bob Booked", guest_email="ind.bob@example.com")
    subject, body = _guest_mail("Bob Booked", "ind.bob@example.com",
                               "indback-answered-two", arrival)
    await _add_mail(db, fern42.id, subject, body)
    r = await client.get(f"/api/v1/bookings/{booking['id']}/guest-site", headers=headers)
    assert r.json()["indemnity"] is not None

    for touchpoint in ("on_booking", "before_7d"):
        r = await client.get(
            f"/api/v1/bookings/{booking['id']}/automation/preview/{touchpoint}", headers=headers)
        assert r.status_code == 200, (touchpoint, r.text)
        assert "/guest/indemnity" not in r.json()["body_html"], touchpoint
        assert "guest folder" in r.json()["body_html"].lower(), touchpoint


async def test_a_stay_that_has_not_answered_is_still_asked(
    client: AsyncClient, admin_user, tenants, db, indemnity_online_on
):
    """The neighbour's submission is not this stay's. Without this the strip
    could key on "any indemnity at all" and nobody would notice."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    arrival = date(2032, 6, 6)
    mine = await make_property(client, headers, name="IndBack Mine", tenant_id=fern42.id,
                               guest_slug="indback-mine", bed_can_be_split=True)
    theirs = await make_property(client, headers, name="IndBack Theirs", tenant_id=fern42.id,
                                 guest_slug="indback-theirs", bed_can_be_split=True)
    mine_booking = await _booking(client, headers, mine["id"], arrival,
                                  guest_name="Carl Clean", guest_email="ind.carl@example.com")
    theirs_booking = await _booking(client, headers, theirs["id"], arrival,
                                    guest_name="Dina Done", guest_email="ind.dina@example.com")
    subject, body = _guest_mail("Dina Done", "ind.dina@example.com", "indback-theirs", arrival)
    await _add_mail(db, fern42.id, subject, body)
    r = await client.get(f"/api/v1/bookings/{theirs_booking['id']}/guest-site", headers=headers)
    assert r.json()["indemnity"] is not None

    r = await client.get(
        f"/api/v1/bookings/{mine_booking['id']}/automation/preview/before_7d_beds", headers=headers)
    assert "/guest/indemnity?unit=indback-mine" in r.json()["body_html"]


# ── Off: the same three say nothing ──────────────────────────────


async def test_off_the_beds_mail_does_not_ask(client: AsyncClient, admin_user, tenants):
    """Off is the default, and it has to reach the text that has no row."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop, booking = await _unit_and_booking(client, headers, fern42.id,
                                            "IndOff Beds Unit", "indoff-beds", split=True)
    r = await client.get(
        f"/api/v1/bookings/{booking['id']}/automation/preview/before_7d_beds", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()["body_html"]
    assert "indemnity" not in body.lower() and "/guest/indemnity" not in body
    assert "two single beds" in body          # the rest of the mail is untouched


async def test_off_does_not_rewrite_the_stored_template(
    client: AsyncClient, admin_user, tenants, session_factory
):
    """The off path hands out a DETACHED copy. If it shortened the row from the
    session instead, the next flush would silently save a template nobody asked
    to change, and turning the switch back on would find the ask gone."""
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    prop = await make_property(client, headers, name="IndOff Keep Unit", tenant_id=fern42.id,
                               guest_slug="indoff-keep")
    tpl = _tpl("before_7d")
    r = await client.put("/api/v1/guest-templates", headers=headers, json={
        "property_id": prop["id"], "touchpoint": "before_7d",
        "subject": tpl.subject, "body_html": tpl.body_html,
        "subject_de": tpl.subject_de, "body_html_de": tpl.body_html_de,
    })
    assert r.status_code == 200, r.text
    row_id = r.json()["id"]

    async with session_factory() as s:
        resolved = await guest_automation.resolve_template(s, prop["id"], "before_7d")
        assert resolved is not None and resolved.property_id == prop["id"]
        assert "{{indemnity_url}}" not in resolved.body_html
        assert resolved.id is None                       # a copy, not the row
        await s.commit()                                 # the flush that would have done it

    async with session_factory() as s:
        stored = (await s.exec(
            select(GuestMessageTemplate).where(GuestMessageTemplate.id == row_id)
            .execution_options(populate_existing=True)
        )).one()
        assert rental_templates.INDEMNITY_PARAGRAPH["en"] in stored.body_html
        assert rental_templates.INDEMNITY_PARAGRAPH["de"] in stored.body_html_de
