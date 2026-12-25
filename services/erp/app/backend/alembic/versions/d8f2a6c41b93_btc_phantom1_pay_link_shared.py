"""BTC-PHANTOM-1: a stay's Bitcoin link records when it went to the guest.

Revision ID: d8f2a6c41b93
Revises: c4e8a2d6f1b7
Create Date: 2026-10-24

Every render of a guest mail used to make a link and commit it: the booking's
status screen, the preview, and every send, Bitcoin placeholder or not. 14 days
later the bell said "Bitcoin link expired, unpaid ... Cancel the booking" for
ordinary platform stays whose guests never saw one (#33, #47, #48 on the bot,
2026-10-24; #45, #44, #9, #50, #53 would have followed).

Schema:
  * booking_pay_links.shared_at — when the link first went out. Only such a
    link rings the bell from now on.

Data (the operator, scope sync 2026-10-24: "mark + revoke"), by evidence, not by a
list of booking numbers:
  * shared = a person made it (`created_by_user_id`), it was opened
    (`last_opened_at`), or its address is in a stored mail. The address is
    derived from SECRET_KEY like the token itself (a frozen copy of
    `booking_bitcoin.token_for` below, so a later change there cannot change
    what this migration did).
  * Every link that is neither shared nor revoked is revoked. It never left
    the system; the next mail that carries {{bitcoin_pay_url}} makes a fresh one.

Downgrade drops the column. The revocations stay: a revoked link that nobody
ever had is no loss, and bringing it back would bring the false bell back.
"""
import base64
import hashlib
import hmac
import logging

import sqlalchemy as sa
from alembic import op

revision = "d8f2a6c41b93"
down_revision = "c4e8a2d6f1b7"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")


def _token(secret_key: str, link_id: int, nonce: str) -> str:
    """booking_bitcoin.token_for as of 2026-10-24."""
    mac = hmac.new(secret_key.encode(), f"booking-pay:{link_id}:{nonce}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def upgrade() -> None:
    op.add_column("booking_pay_links", sa.Column("shared_at", sa.DateTime(), nullable=True))
    bind = op.get_bind()

    bind.execute(sa.text(
        "UPDATE booking_pay_links SET shared_at = created_at WHERE created_by_user_id IS NOT NULL"
    ))
    bind.execute(sa.text(
        "UPDATE booking_pay_links SET shared_at = last_opened_at "
        "WHERE shared_at IS NULL AND last_opened_at IS NOT NULL"
    ))

    from app.core.config import settings

    rows = bind.execute(sa.text(
        "SELECT id, nonce, token_hash FROM booking_pay_links WHERE shared_at IS NULL"
    )).mappings().all()
    for row in rows:
        token = _token(settings.secret_key, row["id"], row["nonce"])
        if hashlib.sha256(token.encode()).hexdigest() != row["token_hash"]:
            # Made under another SECRET_KEY: no address leads to it any more,
            # so it cannot be in a mail that still works. Revoked below.
            continue
        first = bind.execute(
            sa.text(
                "SELECT min(received_at) FROM mails "
                "WHERE body_html LIKE :pattern OR body_text LIKE :pattern"
            ),
            {"pattern": f"%/pay/{token}%"},
        ).scalar()
        if first is not None:
            bind.execute(
                sa.text("UPDATE booking_pay_links SET shared_at = :at WHERE id = :id"),
                {"at": first, "id": row["id"]},
            )

    revoked = bind.execute(sa.text(
        "UPDATE booking_pay_links SET revoked_at = now() AT TIME ZONE 'utc' "
        "WHERE revoked_at IS NULL AND shared_at IS NULL "
        "RETURNING booking_id"
    )).scalars().all()
    logger.info("BTC-PHANTOM-1: revoked %d never-shared link(s), bookings %s", len(revoked), sorted(revoked))


def downgrade() -> None:
    op.drop_column("booking_pay_links", "shared_at")
