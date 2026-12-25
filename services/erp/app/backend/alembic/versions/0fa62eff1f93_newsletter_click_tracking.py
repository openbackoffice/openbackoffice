"""newsletter click tracking: campaign links and link fetches

Revision ID: 0fa62eff1f93
Revises: b7e4c2a90f61
Create Date: 2026-09-09

⚠️ **Hand-trimmed from the autogenerate output, and that was not cosmetic.**
`alembic revision --autogenerate` produced about fifty further operations
against tables this change does not touch, several of them destructive:
dropping `uq_invoice_revision`, `uq_mail_link_person`, `uq_mail_link_company`,
`uq_guest_template_global_touchpoint` and the unique constraint on
`user_dashboard_configs.user_id`.

Those are PARTIAL indexes (`postgresql_where=…`), which autogenerate does not
reconstruct from the database — it sees an index it cannot match to the model
metadata and proposes removing it. Applied unreviewed on production this
migration would have quietly removed the uniqueness guards on invoice revisions
and mail-to-contact links. Written down because the next person to run
autogenerate in this repo will get the same list, and it looks authoritative.

Kept: only the two new tables and their indexes.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0fa62eff1f93'
down_revision: Union[str, None] = 'b7e4c2a90f61'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'newsletter_campaign_links',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('url', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id'], ['newsletter_campaigns.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('campaign_id', 'url', name='uq_newsletter_campaign_link'),
    )
    op.create_index(
        op.f('ix_newsletter_campaign_links_campaign_id'),
        'newsletter_campaign_links', ['campaign_id'], unique=False,
    )
    op.create_table(
        'newsletter_link_clicks',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('link_id', sa.Integer(), nullable=False),
        sa.Column('send_id', sa.Integer(), nullable=False),
        sa.Column('fetched_at', sa.DateTime(), nullable=False),
        sa.Column('user_agent', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['link_id'], ['newsletter_campaign_links.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['send_id'], ['newsletter_campaign_sends.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_newsletter_link_clicks_link', 'newsletter_link_clicks', ['link_id'], unique=False,
    )
    op.create_index(
        'ix_newsletter_link_clicks_send', 'newsletter_link_clicks', ['send_id'], unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_newsletter_link_clicks_send', table_name='newsletter_link_clicks')
    op.drop_index('ix_newsletter_link_clicks_link', table_name='newsletter_link_clicks')
    op.drop_table('newsletter_link_clicks')
    op.drop_index(
        op.f('ix_newsletter_campaign_links_campaign_id'),
        table_name='newsletter_campaign_links',
    )
    op.drop_table('newsletter_campaign_links')
