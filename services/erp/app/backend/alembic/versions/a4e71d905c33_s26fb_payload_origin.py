"""S26 feedback: onboarding_submissions.payload_origin

Revision ID: a4e71d905c33
Revises: c92f4b1ad3e0
Create Date: 2026-08-12

WHY
---
Three writers fill one onboarding draft: the office pre-fills a few fields when
the link is minted, a document scan reads others, and the person types the rest.
Without provenance the reviewer sees only "they entered X" — and cannot tell a
deliberate correction from something OCR guessed off a blurry photo. That was
the operator’s finding in the click-through, phrased as "three sources of truth".

There is still exactly ONE source of truth (the personnel record, written only by
HR at the transfer step). What was missing is who put a value into the PROPOSAL,
which is what this column records.

Nullable and informational: nothing branches on it. Existing drafts simply have
no provenance, which reads correctly — nobody recorded it for them.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "a4e71d905c33"
down_revision = "c92f4b1ad3e0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "onboarding_submissions",
        sa.Column("payload_origin", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("onboarding_submissions", "payload_origin")
