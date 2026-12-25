"""GUEST-COMM-2: a guest message can be marked as sent by hand.

Revision ID: c5d8e2f4a1b7
Revises: e7a1c4b9d2f6
Create Date: 2026-10-14

Airbnb no longer passes on guest emails (the operator, 2026-10-14), so the
confirmation and the guest-folder link go out through the Airbnb chat: copied
from the ERP, pasted by a person. `guest_message_sends` learns how a `sent`
row came about — `channel` 'email' (this system) or 'manual' (somebody said so)
— and who said it, because a manual send leaves no Sent mail behind.

Existing rows are all mails this system sent; the server default says so, no
data step needed.

Downgrade drops both columns. A manual row then reads as an emailed one,
which is the safe direction: the runner still treats it as sent.
"""
import sqlalchemy as sa
from alembic import op

revision = "c5d8e2f4a1b7"
down_revision = "e7a1c4b9d2f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "guest_message_sends",
        sa.Column("channel", sa.String(), server_default="email", nullable=False),
    )
    op.add_column(
        "guest_message_sends",
        sa.Column(
            "marked_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True
        ),
    )


def downgrade() -> None:
    op.drop_column("guest_message_sends", "marked_by_user_id")
    op.drop_column("guest_message_sends", "channel")
