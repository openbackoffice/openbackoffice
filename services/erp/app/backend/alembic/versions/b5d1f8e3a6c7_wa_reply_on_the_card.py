"""WA-FWD-1 follow-up: our pasted answer on the contact card.

Revision ID: b5d1f8e3a6c7
Revises: f3a9c7d1e2b4
Create Date: 2026-10-25

the operator, after the WA-FWD-1 acceptance: *"bei link a message im whatsapp block
wäre schön, wenn man auch die antwort reinkopieren könnte."* An answer is a
`whatsapp_messages` row of type `reply` that points at the message it answers.
It hangs on that message, never on a person, so link, unlink and a deleted
contact carry it along without a rule of their own.

Schema only: one nullable column and its index. No data — every existing row
came in from the phone. `message_type` is a plain varchar, so the new value
needs no constraint change.

Downgrade deletes the replies first (they would otherwise be rows of a type the
older code does not know), then the column.
"""
import sqlalchemy as sa
from alembic import op

revision = "b5d1f8e3a6c7"
down_revision = "f3a9c7d1e2b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "whatsapp_messages",
        sa.Column(
            "reply_to_id",
            sa.Integer(),
            sa.ForeignKey("whatsapp_messages.id", name="fk_whatsapp_messages_reply_to_id"),
            nullable=True,
        ),
    )
    op.create_index("ix_whatsapp_messages_reply_to_id", "whatsapp_messages", ["reply_to_id"])


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM whatsapp_messages WHERE message_type = 'reply'"))
    op.drop_index("ix_whatsapp_messages_reply_to_id", table_name="whatsapp_messages")
    op.drop_column("whatsapp_messages", "reply_to_id")
