"""mail-safety A3/A4: per-account failure health on mail_accounts

Revision ID: b7d41e0c92af
Revises: 0fa62eff1f93
Create Date: 2026-09-10

Six columns, and they exist because of a measured incident rather than a
hypothesis. On 2026-09-09/10 a second bf2 stack on the developer notebook polled
two production mailboxes every five minutes with credentials that decrypted
cleanly but were no longer valid. Ten failed IMAP logins an hour crossed the
provider's csf/lfd threshold and blocked the whole line's IP — Outlook, websites
and mail for everyone on that connection, several times a day.

Nothing in the code was wrong. Nothing in the code counted either: a `535` and a
timeout were the same event, so a permanently wrong password was retried forever
at full speed. These columns are what makes the difference countable.

`disabled_reason` carries A4 as well: a credential that cannot be decrypted
disables the account permanently rather than being skipped silently on every
poll, which looks identical to "nothing to do" in the log.
"""
import sqlalchemy as sa
from alembic import op

revision = "b7d41e0c92af"
down_revision = "0fa62eff1f93"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mail_accounts",
        sa.Column(
            "consecutive_auth_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "mail_accounts",
        sa.Column(
            "consecutive_network_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    # When set and in the future, the poll skips this account. Only network
    # failures write it — an auth failure does not get a retry window, it gets
    # three strikes and then `active = false`.
    op.add_column(
        "mail_accounts", sa.Column("retry_after", sa.DateTime(), nullable=True)
    )
    op.add_column("mail_accounts", sa.Column("last_error", sa.Text(), nullable=True))
    op.add_column(
        "mail_accounts", sa.Column("last_error_at", sa.DateTime(), nullable=True)
    )
    # Why this mailbox was switched off, in a value code can branch on:
    # 'auth_failed' or 'decryption_failed'. NULL means a human did it, which is
    # the case the settings screen must not overwrite with a machine's reason.
    op.add_column(
        "mail_accounts", sa.Column("disabled_reason", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("mail_accounts", "disabled_reason")
    op.drop_column("mail_accounts", "last_error_at")
    op.drop_column("mail_accounts", "last_error")
    op.drop_column("mail_accounts", "retry_after")
    op.drop_column("mail_accounts", "consecutive_network_failures")
    op.drop_column("mail_accounts", "consecutive_auth_failures")
