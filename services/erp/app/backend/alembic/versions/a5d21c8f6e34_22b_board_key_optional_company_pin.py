"""22-B feedback round: own board key, optional company on tasks/projects, channel pin

Three changes from the operator’s walkthrough of 22-B (2026-07-31), one migration.

D137 — the board gets its OWN module key.
In 22-A the board rode on `dashboard`, because moving a card is a write on the
tasks router. the operator asked to separate them ("das verstehe ich nicht - wer
dashboard darf, darf auch board? Würde ich trennen"), and the separation is only
honest with a narrow write path of its own, which this session adds
(`PUT /tasks/{id}/board`). The backfill mirrors c4e18b7d2a95 and is keyed on the
CURRENT dashboard grant rather than on `role_preset`: unlike the knowledge case,
nothing new becomes reachable here — anyone holding `dashboard` could already
open the board, so preserving exactly that set changes nobody's access. Keying
on the preset instead would have quietly taken the board away from every
hand-assembled account that has the dashboard.

D138 — `tenant_id` becomes NULLABLE on tasks and projects.
the operator: "es soll auch tasks geben wo kein firmenbezug nötig ist, oder beide".
NULL means "not a matter of one company", exactly as `channels.tenant_id` has
meant since D131. Existing rows keep their company; nothing is rewritten. The
matching read-side change is `tenant_scope_or_global`, and it is NOT optional:
`IN` is never true for NULL, so a task without a company would be invisible to
everyone, its author included, if any read path kept using the plain scope.

Plus `channel_memberships.pinned` — a per-user favourite, so a pinned channel
sorts to the top of ITS OWN list without rearranging anyone else's.

Revision ID: a5d21c8f6e34
Revises: f3c81b0d27a9
Create Date: 2026-07-31
"""
import sqlalchemy as sa
from alembic import op

revision = "a5d21c8f6e34"
down_revision = "f3c81b0d27a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # D138 — widen. Dropping NOT NULL is not destructive and needs no backfill:
    # every existing row already carries a company and keeps it.
    op.alter_column("tasks", "tenant_id", existing_type=sa.Integer(), nullable=True)
    op.alter_column("projects", "tenant_id", existing_type=sa.Integer(), nullable=True)

    # Per-user channel favourite.
    op.add_column(
        "channel_memberships",
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    # Per-user sidebar order (22-B feedback round). NULL = the built-in order.
    op.add_column("users", sa.Column("nav_order", sa.JSON(), nullable=True))

    # D137 — everyone who can open the board today keeps being able to.
    # ON CONFLICT DO NOTHING so a re-run cannot duplicate a grant and an admin
    # who already set a level by hand keeps it.
    op.execute(
        """
        INSERT INTO user_module_permissions (user_id, module, level)
        SELECT user_id, 'board', level
        FROM user_module_permissions
        WHERE module = 'dashboard'
        ON CONFLICT (user_id, module) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM user_module_permissions WHERE module = 'board'")
    op.drop_column("users", "nav_order")
    op.drop_column("channel_memberships", "pinned")
    # Narrowing again would fail on any row that has since been saved without a
    # company, so those are parked on the first tenant rather than dropped. It
    # is lossy and it is the honest behaviour for an undo of a widening: losing
    # a badge beats losing the task.
    op.execute(
        "UPDATE tasks SET tenant_id = (SELECT MIN(id) FROM tenants) WHERE tenant_id IS NULL"
    )
    op.execute(
        "UPDATE projects SET tenant_id = (SELECT MIN(id) FROM tenants) WHERE tenant_id IS NULL"
    )
    op.alter_column("projects", "tenant_id", existing_type=sa.Integer(), nullable=False)
    op.alter_column("tasks", "tenant_id", existing_type=sa.Integer(), nullable=False)
