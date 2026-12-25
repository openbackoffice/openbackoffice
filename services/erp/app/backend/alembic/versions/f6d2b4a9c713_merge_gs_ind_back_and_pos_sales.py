"""Merge the two heads: GS-IND-BACK next to the POS sales migration.

Revision ID: f6d2b4a9c713
Revises: a7c3f1e95b28, e4c9b2a7f315
Create Date: 2026-12-21

Two sessions branched from `b7d4e2c8a916` on the same day and both landed on
main: `e5a1c8d3f702 -> a7c3f1e95b28` (FIN-PL-1, which sales belong in the
books) and `e4c9b2a7f315` (GS-IND-BACK). Each PR was green on its own, and
`main` had two heads the moment the second one merged.

What that cost, 2026-12-20: `docker-compose.prod.yml` starts the backend with
`alembic upgrade head && uvicorn`. With two heads `head` is ambiguous, alembic
exits non-zero, uvicorn never starts, and the container goes into a restart
loop. The production ERP was down until this merge reached main. The data was
never at risk: nothing had been applied, the question was only which head to
walk to.

This revision does nothing but join the two branches, which is the whole point
— neither chain is rewritten, so every history already recorded stays valid.
The box sits at `a7c3f1e95b28`, so `upgrade head` now walks `e4c9b2a7f315`
(data only, the indemnity paragraph) and then arrives here.

`test_alembic_single_head.py` makes the next one of these fail in the suite
instead of on the box. the operator’s own note said it once already: measure
`alembic heads` against merged main BEFORE the push, not after.
"""

revision = "f6d2b4a9c713"
down_revision = ("a7c3f1e95b28", "e4c9b2a7f315")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
