"""GS-1: guest site links, German templates, inventory, indemnity, NightsBridge mails.

Revision ID: d5e1a7c3b9f2
Revises: c2f5a8d14e76
Create Date: 2026-10-07

Schema:
  * properties.guest_slug           — the unit's slug on guest-site.example
  * persons.language                — 'en' | 'de', default 'en'
  * guest_message_templates.subject_de / body_html_de
  * property_inventory_items        — the printable inventory list per unit
  * indemnity_submissions           — one row per website indemnity mail
                                      (with anonymized_at for the 3-year rule)
  * booking_mail_imports            — one row per NightsBridge booking or
                                      cancellation mail (review round 2026-10-08)

Data, guarded so it cannot overwrite somebody's own work:
  The DEFAULT guest templates (property_id NULL) get the new English text
     ONLY where subject+body are still byte-identical to the Session 21
     starting text — compared by hash, the six hashes frozen below. Measured
     before writing this: all six rows on the box are unchanged, so all six
     are updated. Their German version is filled where it is empty, and the
     new manual touchpoint `indemnity_reminder` gets its default row.
     Property overrides are never touched (the Session 21 boundary).

The first draft of this migration also appended two items to the default
booking checklist and backfilled open stays. Dropped before it ever reached the
box: the review round of 2026-10-08 ended automatic per-stay lists altogether.

The texts are imported from app.services.rental_templates like the Session 21
seed did. If that module changes later, this migration on a FRESH database
writes the later text — which is the text a fresh install should have.

Downgrade drops the schema; it does not restore the old template texts (the
Session 21 seed is the record of those).
"""
import hashlib

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d5e1a7c3b9f2"
down_revision = "c2f5a8d14e76"
branch_labels = None
depends_on = None

#: sha256(subject + "\x1f" + body_html) of the Session 21 starting texts.
_SESSION21_HASHES = {
    "on_booking": "8601bf10fa3d5da50f8d41a9613decdb9693ff5d40a9f6c84c009ef82920b264",
    "before_7d": "63a22b643ce4cc4ed9f5c9ca96476f916e9ac5d572c97c18e57766e4798e2930",
    "before_1d": "74299207d6818fbf487ea0fe35a9a787d5f8d9f0288f37c4854795da095c5371",
    "during_stay": "f4c85c9fd5e60175ec38ceb845fff35a01820cef51b43d00ac066af5273dcf72",
    "after_3d": "8f3620069a6d00cfd8696f0ff9dd2a355e6df20c88369ad55a000f0002093155",
    "review_7d": "dc03024ee441d69548615465dff964d38af2f0cd7e285e8239c8938ff0906f5e",
}

def _fk(target: str, **kw) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete="SET NULL", **kw)


def upgrade() -> None:
    op.add_column("properties", sa.Column("guest_slug", sa.String(), nullable=True))
    op.create_index("ix_properties_guest_slug", "properties", ["guest_slug"])
    # Unique where set: two units cannot share one guest folder.
    op.create_index(
        "uq_properties_guest_slug", "properties", ["guest_slug"], unique=True,
        postgresql_where=sa.text("guest_slug IS NOT NULL"),
    )
    op.add_column(
        "persons",
        sa.Column("language", sa.String(), nullable=False, server_default="en"),
    )
    op.add_column("guest_message_templates", sa.Column("subject_de", sa.String(), nullable=True))
    op.add_column("guest_message_templates", sa.Column("body_html_de", sa.Text(), nullable=True))

    op.create_table(
        "property_inventory_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("property_id", sa.Integer(), sa.ForeignKey("properties.id"), nullable=False),
        sa.Column("section", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("quantity", sa.String(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_property_inventory_items_property_id", "property_inventory_items", ["property_id"]
    )

    op.create_table(
        "indemnity_submissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("mail_id", sa.Integer(), _fk("mails.id"), nullable=True, unique=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("matched_manually", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("text_version", sa.String(), nullable=True),
        sa.Column("text_language", sa.String(), nullable=True),
        sa.Column("unit_slug", sa.String(), nullable=True),
        sa.Column("property_id", sa.Integer(), _fk("properties.id"), nullable=True),
        sa.Column("arrival", sa.Date(), nullable=True),
        sa.Column("departure", sa.Date(), nullable=True),
        sa.Column("guest_name", sa.String(), nullable=True),
        sa.Column("guest_email", sa.String(), nullable=True),
        sa.Column("guest_phone", sa.String(), nullable=True),
        sa.Column("adults", sa.Integer(), nullable=True),
        sa.Column("children", sa.Integer(), nullable=True),
        sa.Column("other_adults", sa.Text(), nullable=True),
        sa.Column("indemnity_accepted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("privacy_accepted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("signature", sa.String(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column("ip_address", sa.String(), nullable=True),
        sa.Column("anonymized_at", sa.DateTime(), nullable=True),
        sa.Column("person_id", sa.Integer(), _fk("persons.id"), nullable=True),
        sa.Column("booking_id", sa.Integer(), _fk("bookings.id"), nullable=True),
        sa.Column(
            "candidate_booking_ids", postgresql.JSONB(), nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    for col in ("tenant_id", "status", "property_id", "guest_email", "submitted_at",
                "person_id", "booking_id"):
        op.create_index(f"ix_indemnity_submissions_{col}", "indemnity_submissions", [col])

    op.create_table(
        "booking_mail_imports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("mail_id", sa.Integer(), _fk("mails.id"), nullable=True, unique=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("resolved_manually", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("nb_ref", sa.String(), nullable=True),
        sa.Column("source_label", sa.String(), nullable=True),
        sa.Column("ota_ref", sa.String(), nullable=True),
        sa.Column("room_name", sa.String(), nullable=True),
        sa.Column("property_id", sa.Integer(), _fk("properties.id"), nullable=True),
        sa.Column("arrival", sa.Date(), nullable=True),
        sa.Column("departure", sa.Date(), nullable=True),
        sa.Column("guest_name", sa.String(), nullable=True),
        sa.Column("guest_email", sa.String(), nullable=True),
        sa.Column("guest_phone", sa.String(), nullable=True),
        sa.Column("adults", sa.Integer(), nullable=True),
        sa.Column("total_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("booking_id", sa.Integer(), _fk("bookings.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    for col in ("tenant_id", "status", "nb_ref", "property_id", "booking_id"):
        op.create_index(f"ix_booking_mail_imports_{col}", "booking_mail_imports", [col])

    _update_guest_templates(op.get_bind())


def _update_guest_templates(conn) -> None:
    from app.services.rental_templates import GUEST_TEMPLATES

    for tpl in GUEST_TEMPLATES:
        row = conn.execute(
            sa.text(
                "SELECT id, subject, body_html, subject_de, body_html_de "
                "FROM guest_message_templates WHERE property_id IS NULL AND touchpoint = :tp"
            ),
            {"tp": tpl.touchpoint},
        ).first()
        if row is None:
            conn.execute(
                sa.text(
                    "INSERT INTO guest_message_templates (property_id, touchpoint, subject, "
                    "body_html, subject_de, body_html_de, created_at, updated_at) "
                    "VALUES (NULL, :tp, :s, :b, :sd, :bd, now(), now())"
                ),
                {"tp": tpl.touchpoint, "s": tpl.subject, "b": tpl.body_html,
                 "sd": tpl.subject_de or None, "bd": tpl.body_html_de or None},
            )
            continue
        tpl_id, subject, body, subject_de, body_de = row
        digest = hashlib.sha256(f"{subject}\x1f{body}".encode()).hexdigest()
        if digest == _SESSION21_HASHES.get(tpl.touchpoint):
            conn.execute(
                sa.text(
                    "UPDATE guest_message_templates SET subject = :s, body_html = :b, "
                    "updated_at = now() WHERE id = :id"
                ),
                {"s": tpl.subject, "b": tpl.body_html, "id": tpl_id},
            )
        if not subject_de and not body_de and tpl.subject_de:
            conn.execute(
                sa.text(
                    "UPDATE guest_message_templates SET subject_de = :sd, body_html_de = :bd "
                    "WHERE id = :id"
                ),
                {"sd": tpl.subject_de, "bd": tpl.body_html_de, "id": tpl_id},
            )


def downgrade() -> None:
    op.drop_table("booking_mail_imports")
    op.drop_table("indemnity_submissions")
    op.drop_index("ix_property_inventory_items_property_id", table_name="property_inventory_items")
    op.drop_table("property_inventory_items")
    op.drop_column("guest_message_templates", "body_html_de")
    op.drop_column("guest_message_templates", "subject_de")
    op.drop_column("persons", "language")
    op.drop_index("uq_properties_guest_slug", table_name="properties")
    op.drop_index("ix_properties_guest_slug", table_name="properties")
    op.drop_column("properties", "guest_slug")
    # The template texts written by upgrade() stay: they are data.
