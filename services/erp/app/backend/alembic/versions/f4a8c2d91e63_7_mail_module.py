"""Session 7: mail module — mails, mail_attachments, mail_contact_links
plus users.job_title/phone (signature sources).

Revision ID: f4a8c2d91e63
Revises: e5c7a9d2b148
Create Date: 2026-07-23 10:00:00.000000

Locally-cached IMAP inbox + app-sent mail records for the tenant B account
(multi-account-ready via account_key — see services/mail_accounts.py).
Dedup: UNIQUE (account_key, uid, imap_folder); locally-created Sent records
carry uid NULL, which Postgres keeps outside the constraint.

Two partial unique indexes stop duplicate CRM links per mail without making
(person_id, company_id) NULLs fight a single composite constraint.

Written by hand — 4e showed autogenerate is not trustworthy against this DB.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel
from sqlalchemy.dialects.postgresql import JSONB


revision: str = 'f4a8c2d91e63'
down_revision: Union[str, None] = 'e5c7a9d2b148'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'mails',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tenant_id', sa.Integer(), nullable=False),
        sa.Column('account_key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('uid', sa.Integer(), nullable=True),
        sa.Column('imap_folder', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('message_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('in_reply_to', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('references_header', sa.Text(), nullable=True),
        sa.Column('thread_id', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('subject', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('from_addr', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('from_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('to_addrs', JSONB(), nullable=False),
        sa.Column('cc_addrs', JSONB(), nullable=False),
        sa.Column('body_html', sa.Text(), nullable=True),
        sa.Column('body_text', sa.Text(), nullable=True),
        sa.Column('attachment_count', sa.Integer(), nullable=False),
        sa.Column('received_at', sa.DateTime(), nullable=False),
        sa.Column('read_at', sa.DateTime(), nullable=True),
        sa.Column('replied_at', sa.DateTime(), nullable=True),
        sa.Column('starred', sa.Boolean(), nullable=False),
        sa.Column('soft_deleted', sa.Boolean(), nullable=False),
        sa.Column('sent_by_user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id']),
        sa.ForeignKeyConstraint(['sent_by_user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('account_key', 'uid', 'imap_folder', name='uq_mails_account_uid_folder'),
    )
    op.create_index(op.f('ix_mails_tenant_id'), 'mails', ['tenant_id'])
    op.create_index(op.f('ix_mails_account_key'), 'mails', ['account_key'])
    op.create_index(op.f('ix_mails_imap_folder'), 'mails', ['imap_folder'])
    op.create_index(op.f('ix_mails_message_id'), 'mails', ['message_id'])
    op.create_index(op.f('ix_mails_thread_id'), 'mails', ['thread_id'])
    op.create_index(op.f('ix_mails_from_addr'), 'mails', ['from_addr'])
    op.create_index(op.f('ix_mails_received_at'), 'mails', ['received_at'])

    op.create_table(
        'mail_attachments',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('mail_id', sa.Integer(), nullable=False),
        sa.Column('file_path', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('filename', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('mime_type', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('content_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.ForeignKeyConstraint(['mail_id'], ['mails.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_mail_attachments_mail_id'), 'mail_attachments', ['mail_id'])

    op.create_table(
        'mail_contact_links',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('mail_id', sa.Integer(), nullable=False),
        sa.Column('person_id', sa.Integer(), nullable=True),
        sa.Column('company_id', sa.Integer(), nullable=True),
        sa.Column('match_type', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['mail_id'], ['mails.id']),
        sa.ForeignKeyConstraint(['person_id'], ['persons.id']),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_mail_contact_links_mail_id'), 'mail_contact_links', ['mail_id'])
    op.create_index(op.f('ix_mail_contact_links_person_id'), 'mail_contact_links', ['person_id'])
    op.create_index(op.f('ix_mail_contact_links_company_id'), 'mail_contact_links', ['company_id'])
    # One link per (mail, person) / (mail, company) — partial so the NULL half
    # of each row never blocks the other kind.
    op.create_index(
        'uq_mail_link_person', 'mail_contact_links', ['mail_id', 'person_id'],
        unique=True, postgresql_where=sa.text('person_id IS NOT NULL'),
    )
    op.create_index(
        'uq_mail_link_company', 'mail_contact_links', ['mail_id', 'company_id'],
        unique=True, postgresql_where=sa.text('company_id IS NOT NULL'),
    )

    op.add_column('users', sa.Column('job_title', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    op.add_column('users', sa.Column('phone', sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    op.drop_column('users', 'phone')
    op.drop_column('users', 'job_title')
    op.drop_index('uq_mail_link_company', table_name='mail_contact_links')
    op.drop_index('uq_mail_link_person', table_name='mail_contact_links')
    op.drop_index(op.f('ix_mail_contact_links_company_id'), table_name='mail_contact_links')
    op.drop_index(op.f('ix_mail_contact_links_person_id'), table_name='mail_contact_links')
    op.drop_index(op.f('ix_mail_contact_links_mail_id'), table_name='mail_contact_links')
    op.drop_table('mail_contact_links')
    op.drop_index(op.f('ix_mail_attachments_mail_id'), table_name='mail_attachments')
    op.drop_table('mail_attachments')
    op.drop_index(op.f('ix_mails_received_at'), table_name='mails')
    op.drop_index(op.f('ix_mails_from_addr'), table_name='mails')
    op.drop_index(op.f('ix_mails_thread_id'), table_name='mails')
    op.drop_index(op.f('ix_mails_message_id'), table_name='mails')
    op.drop_index(op.f('ix_mails_imap_folder'), table_name='mails')
    op.drop_index(op.f('ix_mails_account_key'), table_name='mails')
    op.drop_index(op.f('ix_mails_tenant_id'), table_name='mails')
    op.drop_table('mails')
