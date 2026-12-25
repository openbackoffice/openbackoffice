"""XE-3: fewer, better X cards — a week cap, a relevance check, sharper queries.

Revision ID: f3a9c7d1e2b4
Revises: e3b7a9c51d24
Create Date: 2026-10-25

Measured on production before this: of 50 cards, the operator discarded 40 and
answered 5, most of the noise from ambiguous words ("the town" alone, "route
62", "trip to south africa"). His scope sync: 5–10 cards a week, better ones.

Schema:
  1. `x_engage_settings.proposals_per_week`, default 10.
  1b. `x_engage_settings.about`, the account description the relevance check
      reads. It is a column and not a prompt constant because the code must
      carry no installation's identity (NI-1). Filled below only for rows
      that already exist, i.e. an installation that has set up X search; a
      fresh installation has none and starts empty.

Data — every change only where the old value is still in place, so nothing
the operator changed himself is overwritten (the XE-2 rule):
  2. `proposals_per_day` 10 → 2.
  3. Four topic queries sharpened, matched on label AND the exact old query.
     Paragliding stays as it is: 2 of 2 cards answered.
  4. Two new topics, for every company that has X search set up, unless a
     topic of that label exists: community projects like Bitcoin Ekasi (for
     the the region NPO), and community work on the Garden Route.

The relevance check itself needs no data: its task (`x_relevance`) inherits
the default model like every chat task.

Downgrade reverses each step where the XE-3 value is still in place; a new
topic is removed only while its query is unchanged.
"""
import sqlalchemy as sa
from alembic import op

revision = "f3a9c7d1e2b4"
down_revision = "e3b7a9c51d24"
branch_labels = None
depends_on = None

#: (label, old query, new query)
QUERY_CHANGES = (
    (
        "Garden Route & SA Travel",
        '("garden route" OR knysna OR "plettenberg bay" OR "the town south africa" OR '
        '"south africa travel") -cricket -badgers',
        '("garden route" OR knysna OR "plettenberg bay" OR sedgefield OR "the town south africa" '
        'OR "the town garden route") (trip OR travel OR holiday OR visit OR visiting OR stay OR '
        'itinerary OR "road trip" OR recommend) -cricket -badgers -municipality -mayor -court',
    ),
    (
        "SA trip planning",
        '"trip to south africa" OR "visiting south africa" OR "south africa itinerary" OR '
        '"garden route road trip" OR "route 62"',
        '("trip to south africa" OR "visiting south africa" OR "south africa itinerary" OR '
        '"garden route road trip" OR "holiday in south africa") (planning OR plan OR tips OR '
        'advice OR recommend OR recommendations OR itinerary OR "first time") -cricket -rugby',
    ),
    (
        "Food & Wine",
        '("garden route" OR knysna OR the town OR plettenberg OR "cape town" OR stellenbosch OR '
        'franschhoek) (restaurant OR foodie OR "wine farm" OR winery OR oysters OR braai OR '
        'brunch) -cricket',
        '("garden route" OR knysna OR plettenberg OR sedgefield OR "the town south africa" OR '
        '"the town western cape") (restaurant OR foodie OR "wine farm" OR winery OR oysters OR '
        'brunch OR "where to eat") -cricket',
    ),
    (
        "Bitcoin",
        'bitcoin (travel OR hotel OR merchant OR "pay with" OR accept OR lightning OR circular)',
        'bitcoin (travel OR hotel OR "pay with bitcoin" OR "accepts bitcoin" OR "bitcoin accepted" '
        'OR "circular economy" OR "bitcoin merchant") -wbtc -wrapped -presale -airdrop -giveaway '
        '-"pi network"',
    ),
)

#: the operator’s scope sync, 2026-10-25, in the words the check is asked to judge by.
ABOUT = (
    "tenant B is an eco-resort in the town on South Africa's Garden Route (Western Cape). "
    "It accepts Bitcoin and supports a community NPO in the region, which learns "
    "from projects like Bitcoin Ekasi. Conversations worth joining: travellers planning, "
    "asking about or sharing a trip to the Garden Route or South Africa; paragliding; food, "
    "wine and places to eat in the Garden Route region; Bitcoin in everyday life, travel and "
    "tourism; social and community projects, especially Bitcoin circular economies like "
    "Bitcoin Ekasi. the town here is the town on the Garden Route, never the word for "
    "wild land elsewhere."
)

#: (label, query, min_views, position)
NEW_TOPICS = (
    (
        "Community & Bitcoin projects",
        '("bitcoin ekasi" OR "bitcoin witsand" OR "bitcoin beach" OR "bitcoin circular economy" OR '
        '"circular bitcoin economy" OR "bitcoin education" OR "bitcoin township" OR '
        '"bitcoin community project") -presale -airdrop -giveaway',
        100,
        4,
    ),
    (
        "Garden Route community",
        '("garden route" OR knysna OR "plettenberg bay" OR sedgefield OR "the town south africa") '
        '(npo OR "non-profit" OR nonprofit OR charity OR "community project" OR outreach OR '
        'volunteers OR fundraiser) -cricket',
        50,
        4,
    ),
)


def _queries(old_index: int, new_index: int) -> None:
    for change in QUERY_CHANGES:
        op.execute(
            sa.text(
                "UPDATE x_engage_topics SET query = :new "
                "WHERE label = :label AND btrim(query) = :old"
            ).bindparams(label=change[0], old=change[old_index], new=change[new_index])
        )


def upgrade() -> None:
    op.add_column(
        "x_engage_settings",
        sa.Column("proposals_per_week", sa.Integer(), nullable=False, server_default="10"),
    )
    op.add_column(
        "x_engage_settings",
        sa.Column("about", sa.Text(), nullable=False, server_default=""),
    )
    op.execute(
        # Only the company the text describes: another installation that has
        # X search set up must not wake up describing itself as an eco-resort.
        sa.text(
            "UPDATE x_engage_settings SET about = :about WHERE about = '' "
            "AND tenant_id IN (SELECT id FROM tenants WHERE name = 'tenant B')"
        ).bindparams(about=ABOUT)
    )
    op.alter_column("x_engage_settings", "proposals_per_day", server_default="2")
    op.execute(
        sa.text("UPDATE x_engage_settings SET proposals_per_day = 2 WHERE proposals_per_day = 10")
    )
    _queries(1, 2)
    for label, query, min_views, position in NEW_TOPICS:
        op.execute(
            sa.text(
                "INSERT INTO x_engage_topics (tenant_id, label, query, min_views, enabled, position) "
                "SELECT s.tenant_id, :label, :query, :min_views, true, :position "
                "FROM x_engage_settings s WHERE NOT EXISTS ("
                "  SELECT 1 FROM x_engage_topics t WHERE t.tenant_id = s.tenant_id AND t.label = :label)"
            ).bindparams(label=label, query=query, min_views=min_views, position=position)
        )


def downgrade() -> None:
    for label, query, _min_views, _position in NEW_TOPICS:
        op.execute(
            sa.text("DELETE FROM x_engage_topics WHERE label = :label AND query = :query").bindparams(
                label=label, query=query
            )
        )
    _queries(2, 1)
    op.execute(
        sa.text("UPDATE x_engage_settings SET proposals_per_day = 10 WHERE proposals_per_day = 2")
    )
    op.alter_column("x_engage_settings", "proposals_per_day", server_default="10")
    op.drop_column("x_engage_settings", "about")
    op.drop_column("x_engage_settings", "proposals_per_week")
