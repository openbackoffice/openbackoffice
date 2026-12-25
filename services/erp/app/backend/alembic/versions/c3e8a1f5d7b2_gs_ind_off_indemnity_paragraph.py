"""GS-IND-OFF: the booking confirmation no longer asks for the online indemnity.

Revision ID: c3e8a1f5d7b2
Revises: a9e3f5c1b7d2
Create Date: 2026-10-10

the operator, 2026-10-10: the indemnity is signed on paper at check-in again. The
`on_booking` templates in the database (the global one and any per-unit or
per-building override) lose exactly ONE paragraph, "Before you arrive, please
confirm our indemnity online ..." in English and "Bitte bestätige vor Deiner
Anreise unsere Haftungserklärung online ..." in German. Every other byte of the
template stays as it is: he edited these texts himself on 2026-10-08.

Guarded like GS-2: a paragraph is removed only where it occurs EXACTLY ONCE in
one of its known spellings (as the defaults have it, or as the rich-text editor
writes a link: target="_blank" rel="noopener noreferrer nofollow"). A text
somebody reworded keeps its paragraph, and the log says which row and which
language were left alone, so it can be removed by hand in the editor.

No schema change, and no switch row: an installation without an
`indemnity_online` row reads it as off, which is what the bot should do now.

Downgrade leaves the data as it is (it is data, the GS-2 rule). The removed
paragraph lives on as `rental_templates.INDEMNITY_PARAGRAPH`; the texts as they
stood before are in the dated dump taken before the deploy (SESSION-OUTCOMES,
GS-IND-OFF).

Self-contained on purpose: a migration must not import app code that keeps
changing after it. `test_gs_ind_off.py` holds these strings equal to the
constant, so the two cannot drift apart unnoticed.
"""
import logging

import sqlalchemy as sa
from alembic import op

revision = "c3e8a1f5d7b2"
down_revision = "a9e3f5c1b7d2"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_EDITOR_ATTRS = 'target="_blank" rel="noopener noreferrer nofollow" '

#: The paragraph as the defaults and the bot had it, per language.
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


def spellings(lang: str) -> list[str]:
    """The paragraph with and without the editor's link attributes."""
    base = PARAGRAPH[lang]
    plain = base.replace(_EDITOR_ATTRS, "")
    attributed = plain.replace('<a href="', f'<a {_EDITOR_ATTRS}href="')
    return list(dict.fromkeys([base, plain, attributed]))


def strip_paragraph(body: str | None, lang: str) -> str | None:
    """`body` without the paragraph, or None when it does not occur exactly
    once in one known spelling (then the text is left alone)."""
    if not body:
        return None
    for spelling in spellings(lang):
        if body.count(spelling) == 1:
            return body.replace(spelling, "")
    return None


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, property_id, body_html, body_html_de FROM guest_message_templates "
            "WHERE touchpoint = 'on_booking' ORDER BY id"
        )
    ).all()
    for tpl_id, property_id, body, body_de in rows:
        scope = "global" if property_id is None else f"property {property_id}"
        for column, lang, text in (("body_html", "en", body), ("body_html_de", "de", body_de)):
            new = strip_paragraph(text, lang)
            if new is not None:
                conn.execute(
                    sa.text(f"UPDATE guest_message_templates SET {column} = :b, updated_at = now() WHERE id = :id"),
                    {"b": new, "id": tpl_id},
                )
                logger.info("GS-IND-OFF: on_booking #%s (%s) %s: indemnity paragraph removed", tpl_id, scope, lang)
            elif text and "{{indemnity_url}}" in text:
                logger.warning(
                    "GS-IND-OFF: on_booking #%s (%s) %s still links {{indemnity_url}} in a wording "
                    "this migration does not know; left as it is, remove it in the template editor",
                    tpl_id, scope, lang,
                )


def downgrade() -> None:
    pass
