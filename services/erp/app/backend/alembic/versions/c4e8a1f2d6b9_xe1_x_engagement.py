"""XE-1: X engagement — candidates, caps, notices, follower snapshots.

Revision ID: c4e8a1f2d6b9
Revises: b692c18dfe7d
Create Date: 2026-10-10

Schema: seven tables, all tenant-bound (models/x_engage.py says why each
exists). No change to existing tables — `content_items.kind = 'reply'` is a new
VALUE, and the column is a plain string.

Data, guarded by the NI-1 rule (only where a tenant named `tenant B` exists, and
only where nothing is there yet):
  1. One settings row, **enabled = false**. The first search costs money and
     puts a card on the operator’s phone; switching it on is his click, not a deploy's.
     Caps are the scope-sync values: 3 searches, 5 cards, $0.50 a day,
     10:00–16:00 ("keine aktivität in der nacht").
  2. Three topics with their own thresholds, the operator’s choice in the scope sync
     (Garden Route / SA travel 200 views, Paragliding 300, Bitcoin 5000). On the
     day this was written a Garden Route search returned tweets with 2–834 views.

Downgrade drops the tables; nothing else was touched.
"""
import sqlalchemy as sa
from alembic import op

revision = "c4e8a1f2d6b9"
down_revision = "b692c18dfe7d"
branch_labels = None
depends_on = None

MARKER = "EXISTS (SELECT 1 FROM tenants WHERE name = 'tenant B')"

TOPICS = (
    (
        "Garden Route / SA travel",
        '"garden route" OR knysna OR "plettenberg bay" OR "the town south africa" '
        'OR "south africa travel"',
        200,
        0,
    ),
    ("Paragliding", "paragliding OR paraglider", 300, 1),
    (
        "Bitcoin",
        'bitcoin (travel OR hotel OR merchant OR "pay with" OR accept OR lightning OR circular)',
        5000,
        2,
    ),
)


def upgrade() -> None:
    op.create_table(
        "x_engage_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("window_start_hour", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("window_end_hour", sa.Integer(), nullable=False, server_default="16"),
        sa.Column("searches_per_day", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("results_per_search", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("proposals_per_day", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("max_cost_per_day_usd", sa.Numeric(10, 4), nullable=False, server_default="0.50"),
        sa.Column("read_cost_usd", sa.Numeric(10, 6), nullable=False, server_default="0.005"),
        sa.Column("user_read_cost_usd", sa.Numeric(10, 6), nullable=False, server_default="0.010"),
        sa.Column("max_age_hours", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("card_ttl_hours", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("languages", sa.String(64), nullable=False, server_default="en,de"),
        sa.Column("extra_blocked_words", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by_user_id", sa.Integer(), nullable=True),
        sa.UniqueConstraint("tenant_id", name="uq_x_engage_settings_tenant"),
    )
    op.create_index("ix_x_engage_settings_tenant_id", "x_engage_settings", ["tenant_id"])

    op.create_table(
        "x_engage_topics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("label", sa.String(60), nullable=False),
        sa.Column("query", sa.String(400), nullable=False),
        sa.Column("min_views", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_x_engage_topics_tenant_id", "x_engage_topics", ["tenant_id"])

    op.create_table(
        "x_engage_searches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("topic_id", sa.Integer(), nullable=True),
        sa.Column("topic_label", sa.String(60), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("ok", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("tweets_read", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("users_read", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(10, 6), nullable=False, server_default="0"),
        sa.Column("candidates_created", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_x_engage_searches_tenant_id", "x_engage_searches", ["tenant_id"])
    op.create_index("ix_x_engage_searches_started_at", "x_engage_searches", ["started_at"])

    op.create_table(
        "x_engage_candidates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("search_id", sa.Integer(), nullable=True),
        sa.Column("topic_label", sa.String(60), nullable=False, server_default=""),
        sa.Column("tweet_id", sa.String(32), nullable=False),
        sa.Column("author_id", sa.String(32), nullable=False),
        sa.Column("author_username", sa.String(64), nullable=False, server_default=""),
        sa.Column("author_name", sa.String(128), nullable=False, server_default=""),
        sa.Column("tweet_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("tweet_lang", sa.String(8), nullable=False, server_default=""),
        sa.Column("tweet_created_at", sa.DateTime(), nullable=True),
        sa.Column("views", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("likes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("replies", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reposts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="proposed"),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column("draft_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("draft_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("card_sent_at", sa.DateTime(), nullable=True),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=True),
        sa.Column("card_closed_at", sa.DateTime(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("reply_tweet_id", sa.String(32), nullable=True),
        sa.Column("reply_item_id", sa.Integer(), sa.ForeignKey("content_items.id"), nullable=True),
        sa.Column("reply_impressions", sa.Integer(), nullable=True),
        sa.Column("reply_checked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "tweet_id", name="uq_x_engage_candidate_tweet"),
    )
    op.create_index("ix_x_engage_candidates_tenant_id", "x_engage_candidates", ["tenant_id"])
    op.create_index("ix_x_engage_candidates_status", "x_engage_candidates", ["status"])
    op.create_index("ix_x_engage_candidates_created_at", "x_engage_candidates", ["created_at"])

    op.create_table(
        "x_engage_blocks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("author_id", sa.String(32), nullable=False),
        sa.Column("author_username", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "author_id", name="uq_x_engage_block_author"),
    )
    op.create_index("ix_x_engage_blocks_tenant_id", "x_engage_blocks", ["tenant_id"])

    op.create_table(
        "x_engage_notices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("dedupe_key", sa.String(64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("data", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("tenant_id", "dedupe_key", name="uq_x_engage_notice_key"),
    )
    op.create_index("ix_x_engage_notices_tenant_id", "x_engage_notices", ["tenant_id"])

    op.create_table(
        "x_engage_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("taken_on", sa.Date(), nullable=False),
        sa.Column("followers", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tweet_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "taken_on", name="uq_x_engage_snapshot_day"),
    )
    op.create_index("ix_x_engage_snapshots_tenant_id", "x_engage_snapshots", ["tenant_id"])

    # ── Data (NI-1 guard) ──────────────────────────────────────────────────
    op.execute(
        f"""
        INSERT INTO x_engage_settings (tenant_id, enabled, updated_at)
        SELECT id, false, now() FROM tenants
        WHERE name = 'tenant B' AND {MARKER}
          AND NOT EXISTS (SELECT 1 FROM x_engage_settings s WHERE s.tenant_id = tenants.id)
        """
    )
    conn = op.get_bind()
    has_topics = conn.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM x_engage_topics t "
            "JOIN tenants ON tenants.id = t.tenant_id WHERE tenants.name = 'tenant B')"
        )
    ).scalar()
    if not has_topics:
        for label, query, min_views, position in TOPICS:
            conn.execute(
                sa.text(
                    "INSERT INTO x_engage_topics "
                    "(tenant_id, label, query, min_views, enabled, position, created_at) "
                    "SELECT id, :label, :query, :min_views, true, :position, now() "
                    "FROM tenants WHERE name = 'tenant B'"
                ),
                {"label": label, "query": query, "min_views": min_views, "position": position},
            )


def downgrade() -> None:
    for table in (
        "x_engage_snapshots",
        "x_engage_notices",
        "x_engage_blocks",
        "x_engage_candidates",
        "x_engage_searches",
        "x_engage_topics",
        "x_engage_settings",
    ):
        op.drop_table(table)
