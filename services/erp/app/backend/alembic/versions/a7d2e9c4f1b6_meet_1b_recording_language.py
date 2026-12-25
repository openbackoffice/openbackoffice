"""MEET-1 feedback round: language chosen at the start, and a private option.

Revision ID: a7d2e9c4f1b6
Revises: f3a9c1e7b4d8
Create Date: 2026-10-16

Two columns on `meeting_recordings`, both from the operator’s feedback of 2026-10-16:

`language` — `en`, `de` or `mixed`. English by default, because whisper's
per-window detection read "guest cottage" as "Gestkottage" in an English
meeting (MEET-1 E2E). Rows that exist already were transcribed with per-window
detection, so they get `mixed` — the truth about how they were made — and only
then does the column default move to `en` for new rows.

`private_minutes` — "die Option des privaten Modells für sensible Meetings":
ticked at the start, the minutes go to the private (TEE) lane instead of the
ordinary one. Existing rows were not private.
"""
import sqlalchemy as sa
from alembic import op

revision = "a7d2e9c4f1b6"
down_revision = "f3a9c1e7b4d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meeting_recordings",
        sa.Column("language", sa.String(), nullable=False, server_default="mixed"),
    )
    op.alter_column("meeting_recordings", "language", server_default="en")
    op.add_column(
        "meeting_recordings",
        sa.Column("private_minutes", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("meeting_recordings", "private_minutes")
    op.drop_column("meeting_recordings", "language")
