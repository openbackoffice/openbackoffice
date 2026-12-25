"""GS-IND-BACK: the online indemnity returns, in three guest mails.

Revision ID: e4c9b2a7f315
Revises: b7d4e2c8a916
Create Date: 2026-12-20

the operator, 2026-12-20: "ich möchte die indemnity mail wieder in die standard mails
mit reinnehmen ... ohne dass die leute zu viele mails bekommen". So: no new
mail. The paragraph that c3e8a1f5d7b2 took out of the confirmation on
2026-10-10 goes back in, and into the two pre-arrival mails as well —
`before_7d` and `before_7d_beds`, which are the SAME mail for different units
(`beds_mail_applies`): a unit with a splittable bed gets the beds mail INSTEAD
of `before_7d`, so putting the paragraph in only one of them would skip those
guests. The confirmation carries it too, because it is the only one of the
three that reaches a stay booked less than four days before arrival
(`before_7d`'s window closes at check_in - 4).

Two guards, both deliberate:

1. **Only on an installation that has a guest site** (a non-empty
   `guest_site_base_url` row, the NI-1 value). Without one `{{indemnity_url}}`
   renders empty and the paragraph would be a dead link in every guest mail.
   A fresh database gets nothing, the a9e3f5c1b7d2 rule.

2. **Only where the text is recognisable.** The paragraph is inserted directly
   before the guest-folder paragraph, and only where that paragraph occurs
   EXACTLY ONCE in one of its known spellings (as the defaults have it, or as
   the rich-text editor writes a link) and the body does not already carry
   `{{indemnity_url}}`. A text somebody reworded keeps its wording, and the log
   says which row and which language were left alone, so it can be pasted in by
   hand in the template editor. Running this twice changes nothing the second
   time.

The switch `indemnity_online` is set to "true" under the same first guard —
that is the value every gate asks (`indemnity.online`), so the reminder mail,
the bell at 3 days, the copyable link and the "no indemnity yet" badge come
back with it.

Downgrade leaves the data as it is (it is data, the GS-2 rule). The paragraph
lives on in `rental_templates.INDEMNITY_PARAGRAPH`; `test_gs_ind_back.py` holds
these strings equal to that constant and to the shipped defaults, so the two
cannot drift apart unnoticed. Self-contained on purpose: a migration must not
import app code that keeps changing after it.
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "e4c9b2a7f315"
down_revision = "b7d4e2c8a916"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_EDITOR_ATTRS = 'target="_blank" rel="noopener noreferrer nofollow" '

#: The paragraph, byte for byte as c3e8a1f5d7b2 removed it.
PARAGRAPH = {
    "en": (
        '<p>Before you arrive, please <a href="{{indemnity_url}}">confirm our indemnity online</a>'
        " (2 minutes). It replaces the paper form at check-in.</p>"
    ),
    "de": (
        '<p>Bitte bestätige vor Deiner Anreise <a target="_blank" rel="noopener noreferrer nofollow" '
        'href="{{indemnity_url}}">unsere Haftungserklärung online</a> (2 Minuten). '
        "Sie ersetzt das Papierformular beim Check-in.</p>"
    ),
}

#: The paragraph the indemnity goes BEFORE, per touchpoint and language: the
#: guest-folder line, which all three mails end on. The asks stay together and
#: the reading matter follows them.
ANCHOR = {
    ("on_booking", "en"): (
        "<p>Everything about your stay and the area, from arrival and the wifi to our favourite "
        'spots nearby, is in our <a href="{{booklet_url}}">guest folder</a>.</p>'
    ),
    ("on_booking", "de"): (
        "<p>Alles zu Deinem Aufenthalt und zur Umgebung, von der Anreise und dem WLAN bis zu "
        'unseren Lieblingsorten, findest Du in unserer <a target="_blank" '
        'rel="noopener noreferrer nofollow" href="{{booklet_url}}">Gästemappe</a>.</p>'
    ),
    ("before_7d", "en"): (
        '<p>To plan ahead, have a look at our <a target="_blank" '
        'rel="noopener noreferrer nofollow" href="{{booklet_url}}">guest folder</a>.</p>'
    ),
    ("before_7d", "de"): (
        '<p>Zum Vorausplanen wirf gern einen Blick in unsere <a target="_blank" '
        'rel="noopener noreferrer nofollow" href="{{booklet_url}}">Gästemappe</a>.</p>'
    ),
}
ANCHOR[("before_7d_beds", "en")] = ANCHOR[("before_7d", "en")]
ANCHOR[("before_7d_beds", "de")] = ANCHOR[("before_7d", "de")]

TOUCHPOINTS = ("on_booking", "before_7d", "before_7d_beds")


def spellings(text: str) -> list[str]:
    """`text` with and without the editor's link attributes."""
    plain = text.replace(_EDITOR_ATTRS, "")
    attributed = plain.replace('<a href="', f'<a {_EDITOR_ATTRS}href="')
    return list(dict.fromkeys([text, plain, attributed]))


def already_asks(body: str | None, lang: str) -> bool:
    """Does this text already carry the paragraph, in any known spelling?

    Told apart from "reworded" on purpose: the two are the same answer for the
    database (change nothing) and opposite answers for the person reading the
    log. `deploy.sh` can run this migration twice over (ROADMAP: DEPLOY-MIG),
    so the second pass must not tell the operator to paste five paragraphs that are
    already there.
    """
    return bool(body) and any(s in body for s in spellings(PARAGRAPH[lang]))


def add_paragraph(body: str | None, touchpoint: str, lang: str) -> str | None:
    """`body` with the paragraph before the guest-folder paragraph, or None when
    it must be left alone: no body, the paragraph already in it (any spelling),
    or no anchor occurring exactly once."""
    if not body:
        return None
    for spelling in spellings(PARAGRAPH[lang]):
        if spelling in body:
            return None
    if "{{indemnity_url}}" in body:
        return None
    for anchor in spellings(ANCHOR[(touchpoint, lang)]):
        if body.count(anchor) == 1:
            return body.replace(anchor, PARAGRAPH[lang] + anchor)
    return None


def has_guest_site(conn) -> bool:
    """Does this installation have a guest site at all (NI-1 value)? Without one
    {{indemnity_url}} is empty and the paragraph would be a dead link."""
    value = conn.execute(
        sa.text("SELECT value FROM app_settings WHERE key = 'guest_site_base_url'")
    ).scalar()
    return bool(value and value.strip())


def upgrade() -> None:
    conn = op.get_bind()
    if not has_guest_site(conn):
        logger.info(
            "GS-IND-BACK: no guest site on this installation (guest_site_base_url empty) "
            "- templates and switch left as they are"
        )
        return

    rows = conn.execute(
        sa.text(
            "SELECT id, touchpoint, property_id, body_html, body_html_de "
            "FROM guest_message_templates WHERE touchpoint IN :tps ORDER BY id"
        ).bindparams(sa.bindparam("tps", value=TOUCHPOINTS, expanding=True))
    ).all()
    for tpl_id, touchpoint, property_id, body, body_de in rows:
        scope = "global" if property_id is None else f"property {property_id}"
        for column, lang, text in (("body_html", "en", body), ("body_html_de", "de", body_de)):
            new = add_paragraph(text, touchpoint, lang)
            if new is not None:
                conn.execute(
                    sa.text(
                        f"UPDATE guest_message_templates SET {column} = :b, updated_at = now() "
                        "WHERE id = :id"
                    ),
                    {"b": new, "id": tpl_id},
                )
                logger.info(
                    "GS-IND-BACK: %s #%s (%s) %s: indemnity paragraph added",
                    touchpoint, tpl_id, scope, lang,
                )
            elif already_asks(text, lang):
                logger.info(
                    "GS-IND-BACK: %s #%s (%s) %s already asks for the indemnity, left as it is",
                    touchpoint, tpl_id, scope, lang,
                )
            elif text:
                logger.warning(
                    "GS-IND-BACK: %s #%s (%s) %s is worded differently and was left alone; if it "
                    "should ask for the indemnity, paste this before the guest-folder paragraph "
                    "in the template editor: %s",
                    touchpoint, tpl_id, scope, lang, PARAGRAPH[lang],
                )

    conn.execute(
        sa.text(
            "INSERT INTO app_settings (key, value, updated_at) "
            "VALUES ('indemnity_online', 'true', now()) "
            "ON CONFLICT (key) DO UPDATE SET value = 'true', updated_at = now()"
        )
    )
    logger.info("GS-IND-BACK: indemnity_online = true (reminder mail, bell, link and badge are back)")


def downgrade() -> None:
    pass
