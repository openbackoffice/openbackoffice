"""NL-WEB-1: what the ERP read in the newsletter mailbox.

Revision ID: d8b4e2f7a5c1
Revises: c5d8e2f4a1b7
Create Date: 2026-10-14

The guest website mails each newsletter sign-up to `newsletter@` (W3, live
2026-10-14), and bounces of our own mailings land there too. One row per mail
read, `services/newsletter_intake.py`. Schema only; no data is written — the
mailbox is not polled until somebody enters its IMAP credentials in Settings.

Downgrade drops the table (rows are a record of mails that stay in `mails`).
"""
import sqlalchemy as sa
from alembic import op

revision = "d8b4e2f7a5c1"
down_revision = "c5d8e2f4a1b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "newsletter_intake",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "mail_id", sa.Integer(),
            sa.ForeignKey("mails.id", ondelete="SET NULL"), nullable=True, unique=True,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=True),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.Column(
            "subscriber_id", sa.Integer(),
            sa.ForeignKey("newsletter_subscribers.id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(), nullable=True),
        sa.Column("dismissed_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_newsletter_intake_tenant_id", "newsletter_intake", ["tenant_id"])
    op.create_index("ix_newsletter_intake_kind", "newsletter_intake", ["kind"])
    op.create_index("ix_newsletter_intake_status", "newsletter_intake", ["status"])
    op.create_index("ix_newsletter_intake_email", "newsletter_intake", ["email"])
    op.create_index("ix_newsletter_intake_subscriber_id", "newsletter_intake", ["subscriber_id"])


def downgrade() -> None:
    op.drop_table("newsletter_intake")
