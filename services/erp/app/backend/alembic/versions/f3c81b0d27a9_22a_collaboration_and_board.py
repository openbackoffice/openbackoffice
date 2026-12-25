"""Session 22-A: collaboration (channels, posts, resources) + projects/board

Five new tables, two new task columns, one permission backfill.

The two decisions worth reading in the schema itself:

- `channels.tenant_id` is NULLABLE and that is the feature, not a shortcut.
  NULL = a global channel spanning both companies ("ERP bugs"), an id = a
  company channel ("tenant A finance"). Every list query is the union of the two,
  which is why there is no NOT NULL here and no default.
- The board adds `tasks.stage` for the OPEN lanes only. "Done" stays derived
  from `completed_at` (D80's rule, one module later): a task cannot sit in the
  Done column while it is still open, because there is only one fact to
  disagree about.

`created_by_user_id` is nullable everywhere on purpose: `services/user_purge`
clears nullable stamps and BLOCKS on NOT NULL references, so a NOT NULL creator
would mean a channel could keep an account alive forever.

Permissions: `collaboration` is a new module key, so nobody holds it after the
registry change. Backfilled from `role_preset` exactly like the knowledge module
in c4e18b7d2a95 — the preset is what an admin actually picked, and a user whose
rights were hand-assembled should not silently inherit a new surface.

Revision ID: f3c81b0d27a9
Revises: e2b74c9f31a8
Create Date: 2026-07-31
"""
from alembic import op
import sqlalchemy as sa

revision = "f3c81b0d27a9"
down_revision = "e2b74c9f31a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_projects_tenant_id", "projects", ["tenant_id"])
    op.create_index("ix_projects_archived_at", "projects", ["archived_at"])
    op.create_index("ix_projects_created_by_user_id", "projects", ["created_by_user_id"])

    op.create_table(
        "channels",
        sa.Column("id", sa.Integer(), nullable=False),
        # Nullable: NULL is a global channel. See the module docstring.
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_private", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        # Soft anchor — no foreign key, so deleting the booking a channel talks
        # about neither blocks the delete nor takes the conversation with it.
        sa.Column("context_type", sa.String(), nullable=True),
        sa.Column("context_ref", sa.Integer(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_channels_tenant_id", "channels", ["tenant_id"])
    op.create_index("ix_channels_context_type", "channels", ["context_type"])
    op.create_index("ix_channels_context_ref", "channels", ["context_ref"])
    op.create_index("ix_channels_archived_at", "channels", ["archived_at"])
    op.create_index("ix_channels_created_by_user_id", "channels", ["created_by_user_id"])

    op.create_table(
        "channel_memberships",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(), nullable=False, server_default="member"),
        sa.Column("last_read_at", sa.DateTime(), nullable=True),
        sa.Column("muted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("channel_id", "user_id", name="uq_channel_membership"),
    )
    op.create_index("ix_channel_memberships_channel_id", "channel_memberships", ["channel_id"])
    op.create_index("ix_channel_memberships_user_id", "channel_memberships", ["user_id"])

    op.create_table(
        "channel_posts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        # Nullable for an AI post AND for a purged author; `author_kind` is what
        # tells the two apart. Not a detail — without it, purging a user would
        # re-attribute their posts to the assistant.
        sa.Column("author_user_id", sa.Integer(), nullable=True),
        sa.Column("author_kind", sa.String(), nullable=False, server_default="user"),
        sa.Column("body_md", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("edited_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"]),
        sa.ForeignKeyConstraint(["author_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["parent_id"], ["channel_posts.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_channel_posts_channel_id", "channel_posts", ["channel_id"])
    op.create_index("ix_channel_posts_author_user_id", "channel_posts", ["author_user_id"])
    op.create_index("ix_channel_posts_parent_id", "channel_posts", ["parent_id"])
    # The polling index: "everything in this channel after this timestamp".
    op.create_index("ix_channel_posts_created_at", "channel_posts", ["created_at"])

    op.create_table(
        "channel_resources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("post_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("entity_type", sa.String(), nullable=True),
        sa.Column("entity_id", sa.Integer(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["channel_id"], ["channels.id"]),
        sa.ForeignKeyConstraint(["post_id"], ["channel_posts.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_channel_resources_channel_id", "channel_resources", ["channel_id"])
    op.create_index("ix_channel_resources_post_id", "channel_resources", ["post_id"])
    op.create_index("ix_channel_resources_kind", "channel_resources", ["kind"])
    op.create_index(
        "ix_channel_resources_created_by_user_id", "channel_resources", ["created_by_user_id"]
    )

    # Board columns on the existing task table. `stage` gets a server default so
    # every task written before this migration lands in "To do" instead of NULL,
    # which is what makes the board a second VIEW of the task list rather than a
    # migration everyone has to clean up by hand.
    op.add_column("tasks", sa.Column("project_id", sa.Integer(), nullable=True))
    op.add_column(
        "tasks",
        sa.Column("stage", sa.String(), nullable=False, server_default="todo"),
    )
    op.create_foreign_key("fk_tasks_project_id", "tasks", "projects", ["project_id"], ["id"])
    op.create_index("ix_tasks_project_id", "tasks", ["project_id"])
    op.create_index("ix_tasks_stage", "tasks", ["stage"])

    # ── Who may open the new module ──────────────────────────────────────────
    # ON CONFLICT DO NOTHING: re-running must not duplicate a grant, and an
    # admin who already ticked the box keeps whatever level they chose.
    op.execute(
        """
        INSERT INTO user_module_permissions (user_id, module, level)
        SELECT id, 'collaboration', 'manage' FROM users WHERE role_preset = 'full_access'
        ON CONFLICT (user_id, module) DO NOTHING
        """
    )
    # The the bot account reads it like everything else. Note what this does NOT
    # open: a private channel needs a membership row, and the bot has none.
    op.execute(
        """
        INSERT INTO user_module_permissions (user_id, module, level)
        SELECT id, 'collaboration', 'view' FROM users WHERE role_preset = 'service_readonly'
        ON CONFLICT (user_id, module) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM user_module_permissions WHERE module = 'collaboration'")

    op.drop_index("ix_tasks_stage", table_name="tasks")
    op.drop_index("ix_tasks_project_id", table_name="tasks")
    op.drop_constraint("fk_tasks_project_id", "tasks", type_="foreignkey")
    op.drop_column("tasks", "stage")
    op.drop_column("tasks", "project_id")

    op.drop_table("channel_resources")
    op.drop_table("channel_posts")
    op.drop_table("channel_memberships")
    op.drop_table("channels")
    op.drop_table("projects")
