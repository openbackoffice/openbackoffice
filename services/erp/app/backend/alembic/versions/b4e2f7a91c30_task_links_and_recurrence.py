"""tasks: links (JSONB) + structured recurrence fields

Revision ID: b4e2f7a91c30
Revises: a3c8e91d4b72
Create Date: 2026-07-14

Optimierungsrunde Tasks/Calendar (Test-Protokoll the operator, 2026-07-14):
- `links`: optional list of URLs attached to a task (Zeile 1, "zusätzliches
  Feld für Links"). JSONB list, same pattern as incoming_invoices.line_items.
- `recurrence` + `recurrence_interval`: structured recurrence (Zeile 13,
  "echte Folge-Tasks nötig"). Supersedes the free-text `recurring_pattern`,
  which stays for historical data. `recurrence_parent_id` links a spawned
  instance back to the one that produced it.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "b4e2f7a91c30"
down_revision = "a3c8e91d4b72"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("links", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column("tasks", sa.Column("recurrence", sa.String(), nullable=True))
    op.add_column(
        "tasks",
        sa.Column("recurrence_interval", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("tasks", sa.Column("recurrence_parent_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_tasks_recurrence_parent",
        "tasks",
        "tasks",
        ["recurrence_parent_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_tasks_recurrence_parent", "tasks", type_="foreignkey")
    op.drop_column("tasks", "recurrence_parent_id")
    op.drop_column("tasks", "recurrence_interval")
    op.drop_column("tasks", "recurrence")
    op.drop_column("tasks", "links")
