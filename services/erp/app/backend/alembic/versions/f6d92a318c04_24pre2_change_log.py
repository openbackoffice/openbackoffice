"""Change log for personnel PII, contract terms and rights (Session 24-PRE-2)

One table, one row per changed FIELD. No backfill is possible and none is
attempted: the point of the table is what happens from here on, and inventing
history for edits nobody observed would be the opposite of an audit trail.

`actor_user_id` is nullable so `services/user_purge.py` classifies it as an
ordinary audit stamp and clears it rather than blocking a purge — the entry
survives the account, and `actor_name` keeps it readable.

`employee_id` cascades: a hard-deleted personnel file takes its own change
history with it, the same way it takes its documents and contracts. That is the
correct direction for class-4 PII, and it also keeps `staff.delete_employee`
from hitting a foreign key the way it did before 4f. The FK is declared with the
cascade HERE and in the model, because the test suite builds its schema from
`SQLModel.metadata.create_all()` and would otherwise test a different schema
than production runs (the lesson from D120's `ON DELETE SET NULL`).

Revision ID: f6d92a318c04
Revises: e4c8a71b95d3
Create Date: 2026-08-02
"""
from alembic import op
import sqlalchemy as sa


revision = "f6d92a318c04"
down_revision = "e4c8a71b95d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "change_log_entries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("actor_name", sa.String(), nullable=False),
        sa.Column("entity_type", sa.String(), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.Integer(), nullable=True),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("old_value", sa.String(), nullable=True),
        sa.Column("masked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["employee_id"], ["employees.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_change_log_entries_occurred_at", "change_log_entries", ["occurred_at"]
    )
    op.create_index(
        "ix_change_log_entries_actor_user_id", "change_log_entries", ["actor_user_id"]
    )
    op.create_index(
        "ix_change_log_entries_entity_type", "change_log_entries", ["entity_type"]
    )
    op.create_index(
        "ix_change_log_entries_entity_id", "change_log_entries", ["entity_id"]
    )
    op.create_index(
        "ix_change_log_entries_employee_id", "change_log_entries", ["employee_id"]
    )
    op.create_index(
        "ix_change_log_entries_tenant_id", "change_log_entries", ["tenant_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_change_log_entries_tenant_id", table_name="change_log_entries")
    op.drop_index("ix_change_log_entries_employee_id", table_name="change_log_entries")
    op.drop_index("ix_change_log_entries_entity_id", table_name="change_log_entries")
    op.drop_index("ix_change_log_entries_entity_type", table_name="change_log_entries")
    op.drop_index("ix_change_log_entries_actor_user_id", table_name="change_log_entries")
    op.drop_index("ix_change_log_entries_occurred_at", table_name="change_log_entries")
    op.drop_table("change_log_entries")
