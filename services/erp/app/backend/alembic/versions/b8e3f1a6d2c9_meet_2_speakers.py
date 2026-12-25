"""MEET-2: speaker separation on meeting recordings.

Revision ID: b8e3f1a6d2c9
Revises: a7d2e9c4f1b6
Create Date: 2026-10-16

Five columns on `meeting_recordings`, all from the MEET-2 scope sync with
the operator (2026-10-16: sherpa-onnx, "count + rename"):

`expected_speakers` — the optional "How many people will speak?" at the start.
`speaker_count` — how many the separation found; NULL = no labels.
`speaker_names_json` — names given afterwards ({"1": "a colleague"}).
`speaker_note` — why a transcript has no labels, in a sentence.
`diarization_seconds` — how long the separation took (the cost, measured).

Existing rows were transcribed without separation: NULL count, empty names.
"""
import sqlalchemy as sa
from alembic import op

revision = "b8e3f1a6d2c9"
down_revision = "a7d2e9c4f1b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("meeting_recordings", sa.Column("expected_speakers", sa.Integer(), nullable=True))
    op.add_column("meeting_recordings", sa.Column("speaker_count", sa.Integer(), nullable=True))
    op.add_column(
        "meeting_recordings",
        sa.Column("speaker_names_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.add_column("meeting_recordings", sa.Column("speaker_note", sa.Text(), nullable=True))
    op.add_column("meeting_recordings", sa.Column("diarization_seconds", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("meeting_recordings", "diarization_seconds")
    op.drop_column("meeting_recordings", "speaker_note")
    op.drop_column("meeting_recordings", "speaker_names_json")
    op.drop_column("meeting_recordings", "speaker_count")
    op.drop_column("meeting_recordings", "expected_speakers")
