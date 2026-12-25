"""Session 22-C: pinned KB branches and their embedded chunks

Adds the indexing state a `kb_branch` resource carries, and the table that holds
the derived chunks. No backfill: `kb_branch` is a new kind, so there is nothing
to convert — existing `kb` resources keep pinning single files and keep working
exactly as before.

`channel_kb_chunks.resource_id` is ON DELETE CASCADE. That is the guarantee
behind "unpinning purges the content" (D148); the endpoint also deletes
explicitly, so the count can be reported, but the constraint is what makes the
promise true regardless of which code path removes the row. Declared on the
MODEL as well as here — a rule that lives only in a migration is never exercised
by the test suite, which builds its schema from `SQLModel.metadata` (the lesson
from 15-B).

Revision ID: d9b3f6a24c71
Revises: c7a4e91f2b58
Create Date: 2026-08-01
"""
from alembic import op
import sqlalchemy as sa


revision = "d9b3f6a24c71"
down_revision = "c7a4e91f2b58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("channel_resources", sa.Column("index_state", sa.String(), nullable=True))
    op.add_column("channel_resources", sa.Column("index_files_total", sa.Integer(), nullable=True))
    op.add_column("channel_resources", sa.Column("index_files_done", sa.Integer(), nullable=True))
    op.add_column("channel_resources", sa.Column("index_chunks", sa.Integer(), nullable=True))
    op.add_column("channel_resources", sa.Column("index_error", sa.Text(), nullable=True))
    op.add_column("channel_resources", sa.Column("indexed_at", sa.DateTime(), nullable=True))
    op.add_column("channel_resources", sa.Column("index_started_at", sa.DateTime(), nullable=True))
    op.create_index(
        "ix_channel_resources_index_state", "channel_resources", ["index_state"]
    )

    op.create_table(
        "channel_kb_chunks",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        # The scope, denormalised on purpose: retrieval filters on this column
        # directly so the channel boundary cannot be lost in a join.
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("resource_id", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.String(), nullable=False),
        sa.Column("file_mtime", sa.Float(), nullable=False),
        sa.Column("file_size", sa.Integer(), nullable=False),
        sa.Column("file_title", sa.String(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("heading", sa.String(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        # Normalised little-endian float32. Not pgvector: that would mean a
        # different Postgres image on the box for a gain this volume does not
        # need (see services/kb_retrieval.py).
        sa.Column("embedding", sa.LargeBinary(), nullable=False),
        sa.Column("dim", sa.Integer(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"]),
        sa.ForeignKeyConstraint(["resource_id"], ["channel_resources.id"], ondelete="CASCADE"),
        # What makes a second indexing pass a no-op instead of a duplicate.
        sa.UniqueConstraint(
            "resource_id", "file_path", "chunk_index", name="uq_channel_kb_chunk"
        ),
    )
    op.create_index("ix_channel_kb_chunks_channel_id", "channel_kb_chunks", ["channel_id"])
    op.create_index("ix_channel_kb_chunks_resource_id", "channel_kb_chunks", ["resource_id"])
    op.create_index("ix_channel_kb_chunks_file_path", "channel_kb_chunks", ["file_path"])


def downgrade() -> None:
    op.drop_index("ix_channel_kb_chunks_file_path", table_name="channel_kb_chunks")
    op.drop_index("ix_channel_kb_chunks_resource_id", table_name="channel_kb_chunks")
    op.drop_index("ix_channel_kb_chunks_channel_id", table_name="channel_kb_chunks")
    op.drop_table("channel_kb_chunks")
    op.drop_index("ix_channel_resources_index_state", table_name="channel_resources")
    for column in (
        "index_started_at", "indexed_at", "index_error",
        "index_chunks", "index_files_done", "index_files_total", "index_state",
    ):
        op.drop_column("channel_resources", column)
