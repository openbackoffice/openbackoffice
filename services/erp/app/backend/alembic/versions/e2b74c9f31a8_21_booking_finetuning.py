"""Session 21: booking finetuning — booklet link, POS favourites, seeded templates

Three schema columns and one data seed.

The data seed OVERWRITES the DEFAULT template set (the operator chose that explicitly
in the scope sync: "alles überschreiben"). Two boundaries were kept anyway, and
they are the difference between honouring the decision and over-reaching it:

- **Property-specific overrides are not touched.** A per-property template is a
  deliberate statement that THIS house differs; the default set is the shared
  text, and that is what "the templates" means here. Every scope keeps a
  one-click "use the suggested text" button, so overwriting an override stays
  possible, it just stays a decision.
- **Standalone checklists are matched by NAME.** A list somebody wrote and named
  themselves is their work, not a slot to be filled.

The pre-migration contents of both tables were dumped before this ran.

Revision ID: e2b74c9f31a8
Revises: d4a71f8e3c26
"""
from alembic import op
import sqlalchemy as sa

revision = "e2b74c9f31a8"
down_revision = "d4a71f8e3c26"
branch_labels = None
depends_on = None


def _seed_guest_templates(conn) -> None:
    from app.services.rental_templates import GUEST_TEMPLATES

    for tpl in GUEST_TEMPLATES:
        existing = conn.execute(
            sa.text(
                "SELECT id FROM guest_message_templates "
                "WHERE property_id IS NULL AND touchpoint = :tp"
            ),
            {"tp": tpl.touchpoint},
        ).first()
        if existing:
            conn.execute(
                sa.text(
                    "UPDATE guest_message_templates "
                    "SET subject = :s, body_html = :b, updated_at = now() WHERE id = :id"
                ),
                {"s": tpl.subject, "b": tpl.body_html, "id": existing[0]},
            )
        else:
            conn.execute(
                sa.text(
                    "INSERT INTO guest_message_templates "
                    "(property_id, touchpoint, subject, body_html, created_at, updated_at) "
                    "VALUES (NULL, :tp, :s, :b, now(), now())"
                ),
                {"tp": tpl.touchpoint, "s": tpl.subject, "b": tpl.body_html},
            )


def _replace_items(conn, template_id: int, items) -> None:
    """Swap a template's items out, preserving already-instantiated live items.

    `checklist_items.template_item_id` is provenance only and the app nulls it
    when items are replaced (api/v1/checklists.py). The same has to happen here
    or the delete below hits a foreign key — and a checklist a guest stay is
    already working through must not vanish because its template was rewritten.
    """
    conn.execute(
        sa.text(
            "UPDATE checklist_items SET template_item_id = NULL WHERE template_item_id IN "
            "(SELECT id FROM checklist_template_items WHERE template_id = :tid)"
        ),
        {"tid": template_id},
    )
    conn.execute(
        sa.text("DELETE FROM checklist_template_items WHERE template_id = :tid"),
        {"tid": template_id},
    )
    for order, item in enumerate(items):
        conn.execute(
            sa.text(
                "INSERT INTO checklist_template_items "
                "(template_id, title, kind, anchor, offset_days, sort_order) "
                "VALUES (:tid, :title, :kind, :anchor, :offset, :order)"
            ),
            {
                "tid": template_id,
                "title": item.title,
                "kind": item.kind,
                "anchor": item.anchor,
                "offset": item.offset_days,
                "order": order,
            },
        )


def _seed_checklists(conn) -> None:
    from app.services.rental_templates import BOOKING_CHECKLIST, STANDALONE_CHECKLISTS

    # The default booking template: exactly one row may hold that slot.
    row = conn.execute(
        sa.text(
            "SELECT id FROM checklist_templates "
            "WHERE property_id IS NULL AND kind = 'booking' ORDER BY id LIMIT 1"
        )
    ).first()
    if row:
        template_id = row[0]
        conn.execute(
            sa.text("UPDATE checklist_templates SET name = :n, updated_at = now() WHERE id = :id"),
            {"n": BOOKING_CHECKLIST.name, "id": template_id},
        )
    else:
        template_id = conn.execute(
            sa.text(
                "INSERT INTO checklist_templates "
                "(property_id, name, kind, recurrence_months, created_at, updated_at) "
                "VALUES (NULL, :n, 'booking', NULL, now(), now()) RETURNING id"
            ),
            {"n": BOOKING_CHECKLIST.name},
        ).scalar_one()
    _replace_items(conn, template_id, BOOKING_CHECKLIST.items)

    for suggested in STANDALONE_CHECKLISTS:
        row = conn.execute(
            sa.text(
                "SELECT id FROM checklist_templates "
                "WHERE property_id IS NULL AND kind = 'standalone' AND name = :n"
            ),
            {"n": suggested.name},
        ).first()
        if row:
            template_id = row[0]
            conn.execute(
                sa.text(
                    "UPDATE checklist_templates SET recurrence_months = :r, updated_at = now() "
                    "WHERE id = :id"
                ),
                {"r": suggested.recurrence_months, "id": template_id},
            )
        else:
            template_id = conn.execute(
                sa.text(
                    "INSERT INTO checklist_templates "
                    "(property_id, name, kind, recurrence_months, created_at, updated_at) "
                    "VALUES (NULL, :n, 'standalone', :r, now(), now()) RETURNING id"
                ),
                {"n": suggested.name, "r": suggested.recurrence_months},
            ).scalar_one()
        _replace_items(conn, template_id, suggested.items)


def upgrade() -> None:
    op.add_column(
        "properties", sa.Column("guest_booklet_url", sa.String(), nullable=True)
    )
    op.add_column(
        "products",
        sa.Column(
            "is_favourite", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    # The server default did its job on the existing rows; drop it so the model
    # stays the single source of truth for what a new product looks like.
    op.alter_column("products", "is_favourite", server_default=None)

    conn = op.get_bind()
    _seed_guest_templates(conn)
    _seed_checklists(conn)


def downgrade() -> None:
    # The columns come back out; the seeded texts deliberately do not. Restoring
    # them would mean carrying the pre-Session-21 wording in this file forever,
    # and a template is content — the dump taken before this migration is the
    # honest way back, not a downgrade path that pretends to know what was there.
    op.drop_column("products", "is_favourite")
    op.drop_column("properties", "guest_booklet_url")
