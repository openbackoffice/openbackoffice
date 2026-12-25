"""Renumber invoice DRAFTS into the format without underscore

Revision ID: c7e2a9d41f58
Revises: c5d2e8a1f9b3
Create Date: 2026-11-25

WHAT THIS DOES
--------------
Customers reported that their eBanking refused the underscore in our invoice
numbers, so the format went from INV_U2026070187 to INVU2026112501: letters and
digits only, and the last two digits counted per company and issue date instead
of drawn (services/invoice_numbering.py has the reasoning and the bank limits).

The code produces the new format from now on. This migration is about the
drafts that already exist, including the ones a recurring run created months
ahead ("terminiert"). Every draft gets a new number built from its CURRENT
issue date, so a draft whose date was moved after it was numbered (the number
used to stay behind) now says the date it will go out on. Its "Send invoice X"
reminders are renamed with it: the old number is replaced inside the title,
which keeps a title someone edited by hand.

WHAT THIS DOES NOT TOUCH
------------------------
- Anything that is not a draft. A sent, overdue, reminded or paid invoice
  carries its number on a PDF the customer holds and may still be paying
  against; renaming it would make our books disagree with their bank
  statement. The database therefore holds both spellings from now on, and the
  search ignores underscores so either finds either (api/v1/search.py).
- Reminder DUE DATES. A reminder whose date differs from its draft's issue
  date may have been moved by a person on purpose, and nothing records which.
  From now on, moving a draft's issue date moves its open reminder too.
- Intercompany mirrors: only live statuses have one, never a draft.
- A Bitcoin payment opened from a previewed draft keeps the old number as its
  label in BTCPay. It is matched by row id, not by that label.

⚠️ THIS WRITES DATA. Take a named backup first (docs/known-context.md):

    ssh the bot@192.0.2.10 'bash ~/bf2/deploy/bf2-backup-db.sh'

Every rename is logged as `invoice-number: OLD -> NEW`, so the deploy log is
the record of which draft became which.

IDEMPOTENT, NO downgrade()
--------------------------
A draft already carrying the new format for its own issue date is skipped, so
a second run (the deploy can start the migration twice, see the memory note on
that race) changes nothing. There is no downgrade: the old two digits were
random and are not recorded anywhere but in the log line above, and handing a
draft a fresh old-format number would be a third name for the same invoice.
"""
import logging
import re
from collections import defaultdict

import sqlalchemy as sa
from alembic import op

revision = "c7e2a9d41f58"
down_revision = "c5d2e8a1f9b3"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")


def _prefix(invoice_prefix: str | None, name: str) -> str:
    # Mirrors invoices._tenant_prefix.
    return invoice_prefix or name[:1].upper()


def upgrade() -> None:
    bind = op.get_bind()

    tenants = {
        row.id: _prefix(row.invoice_prefix, row.name)
        for row in bind.execute(sa.text("SELECT id, name, invoice_prefix FROM tenants"))
    }
    drafts = bind.execute(sa.text(
        "SELECT id, tenant_id, invoice_number, issue_date FROM invoices "
        "WHERE status = 'draft' ORDER BY tenant_id, issue_date, id"
    )).all()
    taken = {row.invoice_number for row in bind.execute(sa.text("SELECT invoice_number FROM invoices"))}

    # Highest suffix already issued per day prefix, counted over EVERY invoice,
    # so a draft never takes a number something else already holds.
    highest: dict[str, int] = defaultdict(int)

    def _seed(day_prefix: str) -> None:
        if day_prefix in highest:
            return
        pattern = re.compile(rf"^{re.escape(day_prefix)}(\d+)$")
        highest[day_prefix] = max(
            (int(m.group(1)) for n in taken if (m := pattern.match(n))), default=0
        )

    renamed = 0
    for d in drafts:
        day_prefix = f"INV{tenants[d.tenant_id]}{d.issue_date.strftime('%Y%m%d')}"
        if re.fullmatch(rf"{re.escape(day_prefix)}\d+", d.invoice_number):
            continue  # already in the new format for its own date
        _seed(day_prefix)
        highest[day_prefix] += 1
        new = f"{day_prefix}{highest[day_prefix]:02d}"
        taken.add(new)

        bind.execute(
            sa.text("UPDATE invoices SET invoice_number = :new WHERE id = :id"),
            {"new": new, "id": d.id},
        )
        # Reminders are found by their link and the system-only module marker,
        # never by title (same rule as invoices._send_reminders_for).
        bind.execute(
            sa.text(
                "UPDATE tasks SET title = replace(title, :old, :new) "
                "WHERE module = 'finance' AND links @> CAST(:link AS jsonb)"
            ),
            {"old": d.invoice_number, "new": new, "link": f'["/finance/invoices/{d.id}"]'},
        )
        logger.info("invoice-number: %s -> %s", d.invoice_number, new)
        renamed += 1

    logger.info("invoice-number: %d draft(s) renumbered, other statuses untouched", renamed)


def downgrade() -> None:
    """Deliberately empty, see the module docstring.

    Not `raise`, so a downgrade past this point stays possible for the
    migrations around it; the numbers simply stay as they are.
    """
