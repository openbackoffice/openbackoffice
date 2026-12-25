"""Session 19: manual topic assignments for knowledge-base files

Revision ID: f1a92c47b3d8
Revises: e7b34c81f9a2
Create Date: 2026-07-29

Written by hand (4e lesson). One table, one decision (D102).

Topics are derived — from the generated wiki/00_Topic_Index.md first, from the
folder path second — so this table starts EMPTY and stays small. It holds only
the corrections: the files where the operator overrules the derivation. That is the
"lernend" part of the structure; a row here also introduces a topic name that
exists nowhere in the corpus yet.

No backfill and nothing to migrate: before this session the ERP had no notion of
a topic at all. No `tenant_id` either — a topic belongs to a document, not to a
company (which company a file belongs to is derived from its folder, D103).

`kb_path` is unique so a file cannot end up in two topics; re-assigning updates
the row in place.
"""
from alembic import op
import sqlalchemy as sa


revision = "f1a92c47b3d8"
down_revision = "e7b34c81f9a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kb_topic_overrides",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kb_path", sa.String(), nullable=False),
        sa.Column("topic", sa.String(), nullable=False),
        sa.Column("assigned_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["assigned_by_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_kb_topic_overrides_kb_path",
        "kb_topic_overrides",
        ["kb_path"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_kb_topic_overrides_kb_path", table_name="kb_topic_overrides")
    op.drop_table("kb_topic_overrides")
