"""INTERVIEW-1: from a recorded interview to an article.

Revision ID: f3a8c1d6e9b2
Revises: d7b2e5a9c3f1
Create Date: 2026-10-17

Scope sync with the operator, 2026-10-17 (`docs/SESSION-PROMPT-INTERVIEW-1.md`).

`meeting_recordings` gets three columns:
  `is_interview`     — ticked at the start, never afterwards
  `consent_text`     — the exact consent sentence shown when it was ticked
  `off_record_json`  — stretches marked "off the record"
Existing rows are ordinary meetings: false, NULL (they showed the one sentence
that existed then), and no ranges.

`content_voice_specs` gets `target` ('blog' | 'magazine'). Every existing row
becomes `blog`, which is what it was, and the version uniqueness moves from
(tenant, version) to (tenant, target, version) so the magazine starts at 1.

Two new tables, `content_interviews` and `content_interview_quotes`
(`models/content_interview.py` says why each column exists). No new
`content_items` column: an interview article is a row of kind `interview`,
source `meeting`, keyed by the recording's public id in the existing
`uq_content_item_source`.
"""
import sqlalchemy as sa
from alembic import op

revision = "f3a8c1d6e9b2"
down_revision = "d7b2e5a9c3f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meeting_recordings",
        sa.Column("is_interview", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column("meeting_recordings", sa.Column("consent_text", sa.Text(), nullable=True))
    op.add_column(
        "meeting_recordings",
        sa.Column("off_record_json", sa.Text(), nullable=False, server_default="[]"),
    )

    op.add_column(
        "content_voice_specs",
        sa.Column("target", sa.String(length=16), nullable=False, server_default="blog"),
    )
    op.drop_constraint("uq_content_voice_spec_version", "content_voice_specs", type_="unique")
    op.drop_index("ix_content_voice_spec_tenant_version", table_name="content_voice_specs")
    op.create_unique_constraint(
        "uq_content_voice_spec_target_version",
        "content_voice_specs",
        ["tenant_id", "target", "version"],
    )
    op.create_index(
        "ix_content_voice_spec_tenant_target_version",
        "content_voice_specs",
        ["tenant_id", "target", "version"],
    )

    op.create_table(
        "content_interviews",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("content_items.id"), nullable=False),
        sa.Column("recording_id", sa.Integer(), nullable=False),
        sa.Column("form", sa.String(length=16), nullable=False, server_default="portrait"),
        sa.Column("target", sa.String(length=16), nullable=False, server_default="blog"),
        sa.Column("interviewee_speaker", sa.Integer(), nullable=False),
        sa.Column("interviewee_name", sa.String(length=60), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("generated_at", sa.DateTime(), nullable=True),
        sa.Column("generated_by_user_id", sa.Integer(), nullable=True),
        sa.Column("generated_model", sa.String(length=200), nullable=True),
        sa.Column("off_record_signature", sa.String(length=64), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("sent_by_user_id", sa.Integer(), nullable=True),
        sa.Column("approved_at", sa.DateTime(), nullable=True),
        sa.Column("approved_by_user_id", sa.Integer(), nullable=True),
        sa.Column("approved_hash", sa.String(length=64), nullable=True),
        sa.Column("magazine_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("german_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("item_id", name="uq_content_interview_item"),
    )
    op.create_index("ix_content_interviews_tenant_id", "content_interviews", ["tenant_id"])
    op.create_index("ix_content_interviews_item_id", "content_interviews", ["item_id"])
    op.create_index("ix_content_interviews_recording_id", "content_interviews", ["recording_id"])

    op.create_table(
        "content_interview_quotes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "interview_id", sa.Integer(), sa.ForeignKey("content_interviews.id"), nullable=False
        ),
        sa.Column("article_key", sa.String(length=64), nullable=False),
        sa.Column("article_text", sa.Text(), nullable=False),
        sa.Column("original_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("hint_seconds", sa.Integer(), nullable=True),
        sa.Column("confirmed_kind", sa.String(length=16), nullable=True),
        sa.Column("confirmed_by_user_id", sa.Integer(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("confirmed_hash", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("interview_id", "article_key", name="uq_content_interview_quote_key"),
    )
    op.create_index(
        "ix_content_interview_quotes_interview_id", "content_interview_quotes", ["interview_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_content_interview_quotes_interview_id", table_name="content_interview_quotes")
    op.drop_table("content_interview_quotes")
    op.drop_index("ix_content_interviews_recording_id", table_name="content_interviews")
    op.drop_index("ix_content_interviews_item_id", table_name="content_interviews")
    op.drop_index("ix_content_interviews_tenant_id", table_name="content_interviews")
    op.drop_table("content_interviews")

    # A magazine spec cannot survive the old uniqueness (its version 1 would
    # collide with the blog's version 1), so the downgrade drops those rows.
    op.execute("DELETE FROM content_voice_specs WHERE target <> 'blog'")
    op.drop_index("ix_content_voice_spec_tenant_target_version", table_name="content_voice_specs")
    op.drop_constraint(
        "uq_content_voice_spec_target_version", "content_voice_specs", type_="unique"
    )
    op.create_index(
        "ix_content_voice_spec_tenant_version", "content_voice_specs", ["tenant_id", "version"]
    )
    op.create_unique_constraint(
        "uq_content_voice_spec_version", "content_voice_specs", ["tenant_id", "version"]
    )
    op.drop_column("content_voice_specs", "target")

    op.drop_column("meeting_recordings", "off_record_json")
    op.drop_column("meeting_recordings", "consent_text")
    op.drop_column("meeting_recordings", "is_interview")
