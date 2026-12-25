"""WA-FWD-1: WhatsApp Business messages forwarded from the tenant B phone.

Revision ID: e3b7a9c51d24
Revises: d8f2a6c41b93
Create Date: 2026-10-25

One new table, no data. What arrives and why it looks the way it does is in
`app/models/whatsapp_message.py`. The new `whatsapp` token scope needs no
schema change: `api_tokens.scope` is a value, not an enum (Session 27).

`person_id` is a plain nullable FK with no ON DELETE rule, like the newsletter
subscriber's: deleting a contact unlinks its messages in `delete_person`, it
does not delete them. Same as a guest mail, which stays in the mailbox.

Downgrade drops the table and with it every forwarded message.
"""
import sqlalchemy as sa
from alembic import op

revision = "e3b7a9c51d24"
down_revision = "d8f2a6c41b93"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("device_code", sa.String(length=80), nullable=True),
        sa.Column("message_type", sa.String(length=20), nullable=False),
        sa.Column("sender_label", sa.String(length=200), nullable=False),
        sa.Column("sender_phone", sa.String(length=20), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("had_images", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("received_at", sa.DateTime(), nullable=False),
        sa.Column("api_token_id", sa.Integer(), sa.ForeignKey("api_tokens.id"), nullable=True),
        sa.Column("person_id", sa.Integer(), sa.ForeignKey("persons.id"), nullable=True),
        sa.Column("match_type", sa.String(length=20), nullable=True),
        sa.Column("linked_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("notified_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_whatsapp_messages_tenant_id", "whatsapp_messages", ["tenant_id"])
    op.create_index("ix_whatsapp_messages_event_id", "whatsapp_messages", ["event_id"], unique=True)
    op.create_index("ix_whatsapp_messages_sender_phone", "whatsapp_messages", ["sender_phone"])
    op.create_index("ix_whatsapp_messages_occurred_at", "whatsapp_messages", ["occurred_at"])
    op.create_index("ix_whatsapp_messages_person_id", "whatsapp_messages", ["person_id"])


def downgrade() -> None:
    op.drop_table("whatsapp_messages")
