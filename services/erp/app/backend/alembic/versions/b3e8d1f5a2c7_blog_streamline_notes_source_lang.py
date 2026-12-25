"""BLOG-STREAMLINE: a blog article's notes and its original language.

Revision ID: b3e8d1f5a2c7
Revises: a7f2c9e4b1d6
Create Date: 2026-11-19

Scope sync 2026-11-19 (the operator):

* `content_items.notes`: the author's notes, anecdotes and pulled-in ideas,
  kept apart from the article text. "Write" and "Rewrite" read them and never
  overwrite them.
* `content_items.source_lang`: 'en' or 'de', which side of the article is the
  original. Every existing row was written English first, so 'en' is the true
  value for all of them, not merely a default.
"""
from alembic import op
import sqlalchemy as sa

revision = "b3e8d1f5a2c7"
down_revision = "a7f2c9e4b1d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "content_items",
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "content_items",
        sa.Column("source_lang", sa.String(length=2), nullable=False, server_default="en"),
    )
    op.create_check_constraint(
        "ck_content_items_source_lang", "content_items", "source_lang IN ('en', 'de')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_content_items_source_lang", "content_items", type_="check")
    op.drop_column("content_items", "source_lang")
    op.drop_column("content_items", "notes")
