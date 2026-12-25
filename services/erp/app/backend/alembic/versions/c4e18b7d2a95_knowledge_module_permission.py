"""D63: give the knowledge base its own module and backfill who may open it

The KB router was gated by `require_any_module()`, so holding ANY module opened
the whole document store. the operator’s test account (read-only Contacts) reached
proof-of-payment documents and supplier invoices through the auto-match on a
contact page, 2026-07-26.

`knowledge` is now a module key like any other. Nobody holds it after the
registry change, so this backfill decides who keeps working:

  role_preset = 'full_access'       -> manage   (the three directors)
  role_preset = 'service_readonly'  -> view     (the the bot bot, which reads
                                                 the KB as its whole purpose)
  everything else                   -> nothing, which is the point

Deliberately keyed on `role_preset` rather than "has every other module":
the preset is what an admin actually picked, and a user whose rights were
hand-assembled should not silently inherit the document store. Chantel is
exactly that case, and she is the reason this migration exists.

Revision ID: c4e18b7d2a95
Revises: b8f1a6c2e409
Create Date: 2026-07-26
"""
from alembic import op

revision = "c4e18b7d2a95"
down_revision = "b8f1a6c2e409"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ON CONFLICT DO NOTHING: re-running must not duplicate a grant, and an
    # admin who already ticked the box by hand keeps whatever level they chose.
    op.execute(
        """
        INSERT INTO user_module_permissions (user_id, module, level)
        SELECT id, 'knowledge', 'manage' FROM users WHERE role_preset = 'full_access'
        ON CONFLICT (user_id, module) DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO user_module_permissions (user_id, module, level)
        SELECT id, 'knowledge', 'view' FROM users WHERE role_preset = 'service_readonly'
        ON CONFLICT (user_id, module) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM user_module_permissions WHERE module = 'knowledge'")
