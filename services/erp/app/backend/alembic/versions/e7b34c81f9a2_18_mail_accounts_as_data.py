"""Session 18: mail accounts as data + personal-mailbox visibility

Revision ID: e7b34c81f9a2
Revises: a3e6b90c7d15
Create Date: 2026-07-29

Written by hand (4e lesson). Two changes, one session decision each:

  mail_accounts        Mailboxes stop being environment variables and become
                       rows an admin edits in Company Settings → Integrations
                       (and every user in their own profile). Passwords are
                       encrypted, not hashed — IMAP needs the plaintext on every
                       poll; see app/core/secrets.py for the key derivation.

  mails.owner_user_id  D94: a personal mailbox is private to its owner. NULL
                       means "shared company mailbox", which is what every row
                       written before this session is.

No backfill, deliberately. The tenant B credentials stay in .env and keep working
through the registry's fallback path, so this migration never copies a secret
from the environment into the database — that is the operator’s call to make in the UI,
once, and the account he creates for tenant B generates the key `tenant B` from the
tenant name and re-adopts the existing mail history and poll state.

`key` is unique across BOTH scopes on purpose. It is what mails.account_key and
the IMAP high-water-mark state point at; two rows sharing one key would merge
two mailboxes' history and their UID sequences.
"""
from alembic import op
import sqlalchemy as sa


revision = "e7b34c81f9a2"
down_revision = "a3e6b90c7d15"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mail_accounts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False, server_default="company"),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        # NULL on company mailboxes. On personal ones this row dies with the
        # user account (user_purge OWNED_TABLES) — the credential is not a stamp
        # on someone else's record, it belongs to the account being removed.
        sa.Column("owner_user_id", sa.Integer(), nullable=True),
        sa.Column("address", sa.String(), nullable=False),
        sa.Column("display_name", sa.String(), nullable=False, server_default=""),
        sa.Column("imap_host", sa.String(), nullable=False, server_default=""),
        sa.Column("imap_port", sa.Integer(), nullable=False, server_default="993"),
        sa.Column("imap_user", sa.String(), nullable=False, server_default=""),
        # Fernet ciphertext (app/core/secrets.py), not a hash: the poll has to
        # replay this credential against the mail server every five minutes.
        sa.Column("imap_password_enc", sa.Text(), nullable=False, server_default=""),
        sa.Column("smtp_host", sa.String(), nullable=False, server_default=""),
        sa.Column("smtp_port", sa.Integer(), nullable=False, server_default="465"),
        sa.Column("smtp_user", sa.String(), nullable=False, server_default=""),
        sa.Column("smtp_password_enc", sa.Text(), nullable=False, server_default=""),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_mail_accounts_key"),
    )
    op.create_index("ix_mail_accounts_key", "mail_accounts", ["key"])
    op.create_index("ix_mail_accounts_tenant_id", "mail_accounts", ["tenant_id"])
    op.create_index("ix_mail_accounts_owner_user_id", "mail_accounts", ["owner_user_id"])

    op.add_column("mails", sa.Column("owner_user_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_mails_owner_user_id", "mails", "users", ["owner_user_id"], ["id"]
    )
    # Indexed because it is now part of EVERY inbox filter: the visibility term
    # is "owner is me OR owner is null and the company is mine".
    op.create_index("ix_mails_owner_user_id", "mails", ["owner_user_id"])


def downgrade() -> None:
    op.drop_index("ix_mails_owner_user_id", table_name="mails")
    op.drop_constraint("fk_mails_owner_user_id", "mails", type_="foreignkey")
    op.drop_column("mails", "owner_user_id")
    op.drop_table("mail_accounts")
