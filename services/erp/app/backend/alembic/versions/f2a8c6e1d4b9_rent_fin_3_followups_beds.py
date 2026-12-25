"""RENT-FIN-3: payment follow-ups and the bed setup of the studios.

Revision ID: f2a8c6e1d4b9
Revises: e5c9a2f4b7d1
Create Date: 2026-12-03

Schema only, no data (the rule for new migrations since ID-3). The two new
guest texts (`balance_reminder`, `before_7d_beds`) are NOT seeded: until
somebody saves them in the editor, the suggested text in
`services/rental_templates.py` is what goes out. Which units can split their
bed is a tick a person sets, never a name in a migration.
"""
from alembic import op
import sqlalchemy as sa

revision = "f2a8c6e1d4b9"
down_revision = "e5c9a2f4b7d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("properties", sa.Column(
        "bed_can_be_split", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("bookings", sa.Column("bed_setup", sa.String(), nullable=True))
    op.add_column("bookings", sa.Column(
        "auto_followups_off", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "rental_followups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("booking_id", sa.Integer(),
                  sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=False),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("task_made", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("booking_id", "kind", name="uq_rental_followups_booking_kind"),
    )
    for col in ("tenant_id", "booking_id", "task_id"):
        op.create_index(f"ix_rental_followups_{col}", "rental_followups", [col])


def downgrade() -> None:
    op.drop_table("rental_followups")
    op.drop_column("bookings", "auto_followups_off")
    op.drop_column("bookings", "bed_setup")
    op.drop_column("properties", "bed_can_be_split")
