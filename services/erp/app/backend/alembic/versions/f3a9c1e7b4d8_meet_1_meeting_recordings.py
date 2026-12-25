"""MEET-1: meeting recordings at a contact.

Revision ID: f3a9c1e7b4d8
Revises: e7c3a9f1b5d2
Create Date: 2026-10-15

Two tables: `meeting_recordings` (one row per meeting, the status machine,
transcript and minutes) and `meeting_recording_chunks` (one receipt per uploaded
piece of audio, unique on recording + seq, which is what makes a chunk sent
twice a chunk stored once). The audio itself lives on disk under
/app/data/meetings and is not part of the backup.

No AI config row is seeded for the new task `meeting_minutes`: like
`content_draft` it inherits `default` and from there the catalog lane
`chat.cloud.default`, which is the lane the operator chose (scope sync 2026-10-15).

Data: the bot's whisper vocabulary as the instance value `meeting_vocabulary`
(places, company and product names; step 0 measured a place and Kaaimans wrong
in every model). Written ONLY where a tenant named `tenant B` exists, the NI-1
marker of `d1f4a2c7e9b3`: on a fresh installation the migrations run before any
tenant exists, so nothing is written and the code carries no place names.
An existing row is never overwritten. Downgrade removes the row only while it
still holds exactly the seeded value.
"""
import sqlalchemy as sa
from alembic import op

revision = "f3a9c1e7b4d8"
down_revision = "e7c3a9f1b5d2"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"
INSTANCE_A_VOCABULARY = (
    "the town, a place, Kaaimans, Touw River, Swartvlei, Sedgefield, Knysna, the town, "
    "Victoria Bay, Garden Route, Western Cape, tenant B, tenant A, OpenBackoffice"
)


def upgrade() -> None:
    op.create_table(
        "meeting_recordings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("public_id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("target_type", sa.String(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False, server_default=""),
        sa.Column("participants", sa.Text(), nullable=False, server_default=""),
        sa.Column("consent_confirmed_at", sa.DateTime(), nullable=False),
        sa.Column("consent_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("recorded_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("client_duration_seconds", sa.Integer(), nullable=True),
        sa.Column("mime_type", sa.String(), nullable=False, server_default=""),
        sa.Column("gaps_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(), nullable=False, server_default="recorded"),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stage_started_at", sa.DateTime(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column("segment_count", sa.Integer(), nullable=True),
        sa.Column("audio_bytes", sa.Integer(), nullable=True),
        sa.Column("manifest_sha256", sa.String(), nullable=True),
        sa.Column("upload_confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("audio_deleted_at", sa.DateTime(), nullable=True),
        sa.Column("transcript", sa.Text(), nullable=True),
        sa.Column("transcript_language", sa.String(), nullable=True),
        sa.Column("audio_duration_seconds", sa.Integer(), nullable=True),
        sa.Column("stt_model", sa.String(), nullable=True),
        sa.Column("stt_seconds", sa.Integer(), nullable=True),
        sa.Column("minutes_md", sa.Text(), nullable=True),
        sa.Column("minutes_model", sa.String(), nullable=True),
        sa.Column("analysis_seconds", sa.Integer(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("notified_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_meeting_recordings_public_id", "meeting_recordings", ["public_id"], unique=True)
    op.create_index("ix_meeting_recordings_tenant_id", "meeting_recordings", ["tenant_id"])
    op.create_index("ix_meeting_recordings_target_id", "meeting_recordings", ["target_id"])
    op.create_index("ix_meeting_recordings_status", "meeting_recordings", ["status"])
    op.create_index(
        "ix_meeting_recordings_recorded_by_user_id", "meeting_recordings", ["recorded_by_user_id"]
    )

    op.create_table(
        "meeting_recording_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "recording_id", sa.Integer(),
            sa.ForeignKey("meeting_recordings.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("segment", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("recording_id", "seq", name="uq_meeting_chunk_seq"),
    )
    op.create_index(
        "ix_meeting_recording_chunks_recording_id", "meeting_recording_chunks", ["recording_id"]
    )
    op.get_bind().execute(
        sa.text(
            "INSERT INTO app_settings (key, value, updated_at) "
            f"SELECT 'meeting_vocabulary', :value, now() WHERE {MARKER} "
            "ON CONFLICT (key) DO NOTHING"
        ),
        {"value": INSTANCE_A_VOCABULARY},
    )


def downgrade() -> None:
    op.get_bind().execute(
        sa.text("DELETE FROM app_settings WHERE key = 'meeting_vocabulary' AND value = :value"),
        {"value": INSTANCE_A_VOCABULARY},
    )
    op.drop_index("ix_meeting_recording_chunks_recording_id", table_name="meeting_recording_chunks")
    op.drop_table("meeting_recording_chunks")
    op.drop_index("ix_meeting_recordings_recorded_by_user_id", table_name="meeting_recordings")
    op.drop_index("ix_meeting_recordings_status", table_name="meeting_recordings")
    op.drop_index("ix_meeting_recordings_target_id", table_name="meeting_recordings")
    op.drop_index("ix_meeting_recordings_tenant_id", table_name="meeting_recordings")
    op.drop_index("ix_meeting_recordings_public_id", table_name="meeting_recordings")
    op.drop_table("meeting_recordings")
