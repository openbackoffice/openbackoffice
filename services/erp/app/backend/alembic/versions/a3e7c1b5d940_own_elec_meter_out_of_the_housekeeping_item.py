"""OWN-ELEC: the electricity meter leaves the housekeeping item.

Revision ID: a3e7c1b5d940
Revises: f6d2b4a9c713
Create Date: 2026-12-21

the operator’s studios draw their electricity through our own connection since
2026-12, so nothing is read off a prepaid meter per stay any more. The code
side of that is a switch (a unit with no `electricity_meter_number` gets no
reading reminders and no reading inputs, OWN-ELEC); this migration is the
DATA side, and only for the one sentence that names the meter.

The housekeeping turnover item was edited by hand on production into

    "Test wifi, geysers, electricity meter, outdoor lamps charged"

(the repository seeds "Test wifi and hot water", so the geysers and the lamps
are the operator’s own addition and stay). Three places carry that exact sentence:
the template item, and the per-stay copies that were already handed out.

Matched by the FULL title, never by `ilike '%meter%'`: a housekeeper's own
item that happens to mention a meter is not ours to rewrite. A database
without that sentence — tests, dev, every other instance — changes nothing.

Downgrade puts the sentence back, for symmetry; it is master data that
somebody may have edited again by then, which is why both directions match the
whole string and touch nothing else.
"""
import sqlalchemy as sa
from alembic import op

revision = "a3e7c1b5d940"
down_revision = "f6d2b4a9c713"
branch_labels = None
depends_on = None

OLD = "Test wifi, geysers, electricity meter, outdoor lamps charged"
NEW = "Test wifi, geysers, outdoor lamps charged"


def _retitle(old: str, new: str) -> None:
    for table in ("checklist_template_items", "checklist_items"):
        op.execute(
            sa.text(f"UPDATE {table} SET title = :new WHERE title = :old").bindparams(
                new=new, old=old
            )
        )


def upgrade() -> None:
    _retitle(OLD, NEW)


def downgrade() -> None:
    _retitle(NEW, OLD)
