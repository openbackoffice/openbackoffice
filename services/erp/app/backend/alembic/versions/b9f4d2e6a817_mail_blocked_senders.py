"""MAIL-BLOCK: senders blocked per mailbox.

Revision ID: b9f4d2e6a817
Revises: a3e7c1b5d940
Create Date: 2026-12-23
"""
import sqlalchemy as sa
from alembic import op

revision = "b9f4d2e6a817"
down_revision = "a3e7c1b5d940"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mail_blocked_senders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column(
            "mail_account_id", sa.Integer(),
            sa.ForeignKey("mail_accounts.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("server_state", sa.String(), nullable=False),
        sa.Column("server_error", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("mail_account_id", "kind", "value", name="uq_mail_blocked_senders"),
    )
    op.create_index("ix_mail_blocked_senders_tenant_id", "mail_blocked_senders", ["tenant_id"])
    op.create_index(
        "ix_mail_blocked_senders_mail_account_id", "mail_blocked_senders", ["mail_account_id"]
    )


def downgrade() -> None:
    op.drop_table("mail_blocked_senders")
