"""NI-4: jurisdiction package per company, VAT rate per company and per document.

Revision ID: a4c8e2f1d7b9
Revises: f3a8c1d6b2e4
Create Date: 2026-09-26

WHY
---
South African labour and tax law was written into the code (leave holidays,
BCEA leave types, UIF/SARS, 15 % VAT). `app/jurisdictions` now holds it as a
package, and a company names the package it follows in `tenants.jurisdiction`
(NULL = none: no country's rules). VAT gets a rate per company
(`tenants.vat_rate`, NULL = the jurisdiction's default) and the rate is stored
with every invoice and sale, so a re-rendered document names the rate of its
day rather than today's.

THE CONDITION
-------------
Same marker as `d1f4a2c7e9b3` and `f3a8c1d6b2e4`: a tenant named `tenant B`
exists. On the bot and its dev copy every company gets `ZA` — exactly the rules
the code applied until now, so leave balances, PDFs and VAT read as before. On a
fresh installation there are no tenants yet; `/setup` proposes the package.

THE BACKFILL IS UNCONDITIONAL
-----------------------------
Every VAT amount ever written by this code was computed at the 15 % literal —
on any installation. `vat_rate = 0.15` where `vat_amount <> 0` is therefore a
fact about the row, not about the bot. Rows without VAT stay NULL.
"""
from alembic import op
import sqlalchemy as sa

revision = "a4c8e2f1d7b9"
down_revision = "f3a8c1d6b2e4"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"


def upgrade() -> None:
    op.add_column("tenants", sa.Column("jurisdiction", sa.String(length=8), nullable=True))
    op.add_column("tenants", sa.Column("vat_rate", sa.Numeric(6, 4), nullable=True))
    op.add_column("invoices", sa.Column("vat_rate", sa.Numeric(6, 4), nullable=True))
    op.add_column("sales", sa.Column("vat_rate", sa.Numeric(6, 4), nullable=True))

    conn = op.get_bind()
    conn.execute(sa.text(f"UPDATE tenants SET jurisdiction = 'ZA' WHERE {MARKER}"))
    conn.execute(sa.text("UPDATE invoices SET vat_rate = 0.15 WHERE vat_amount <> 0"))
    conn.execute(sa.text("UPDATE sales SET vat_rate = 0.15 WHERE vat_amount <> 0"))


def downgrade() -> None:
    op.drop_column("sales", "vat_rate")
    op.drop_column("invoices", "vat_rate")
    op.drop_column("tenants", "vat_rate")
    op.drop_column("tenants", "jurisdiction")
