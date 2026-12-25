"""FB9-1: store which notification sources are OFF, not which are on

Revision ID: e4a17c2b98d1
Revises: d3e91b7c05aa
Create Date: 2026-08-10

WHAT THIS FIXES
---------------
`users.notification_sources` stored the sources a person had SELECTED, and NULL
meant "all of them". That reading breaks every time the registry grows:

  * an account that never opened the settings holds NULL -> gets the new source
  * an account that once configured its bell holds a list written BEFORE the
    new source existed -> the new source arrives silently OFF

The attentive user is the one who misses it, and the miss is invisible: a bell
that stays quiet looks exactly like a week with nothing in it. Session 27 added
`suggestions` and hit this immediately — the play-through round on 2026-08-10
spent half an hour looking for a bug that was not there.

Storing the OFF set inverts it permanently. A source nobody ever decided about
is not in the set, so it is on. **Every future source is on by default for
everyone, and there is no migration to remember.** That immunity is the whole
reason this is a rename-and-invert rather than a one-line backfill of
`suggestions` into existing lists.

WHY A NEW COLUMN NAME RATHER THAN A NEW MEANING FOR THE OLD ONE
---------------------------------------------------------------
Keeping `notification_sources` and quietly reversing what it holds would leave a
column whose name says the opposite of its content. Every reader of every older
comment, doc line and outcome entry would get it backwards, and they would get
it backwards SILENTLY — the same failure mode this migration exists to remove.

THE INVERSION, EXPLICITLY
-------------------------
    old NULL          -> [] .............. nothing off (unchanged behaviour)
    old ["a","b"]     -> every key in the registry except a and b
    old []            -> every key ........ "I want no bell", preserved

⚠️ THE REGISTRY BELOW IS THE PRE-SESSION-27 ONE, AND THAT IS THE POINT
----------------------------------------------------------------------
It deliberately does NOT contain `suggestions`, even though the source exists as
this migration runs. Inverting against the CURRENT registry is the obvious move
and it is wrong — measured on the dev database before this was written:

    the operator   old ["tasks","bookings","finance","staff_inbox"]
             -> against the current registry: off = ["suggestions"]

which faithfully preserves today's behaviour, i.e. preserves the bug. The stored
list is a decision about THE SOURCES THAT EXISTED WHEN IT WAS WRITTEN, and it
says nothing whatsoever about `suggestions`, which nobody could have deselected
before 2026-08-10. Inverting against the world as it was at write time turns
that into off = [], and the new source is on because nothing switched it off —
which is exactly what the person meant and exactly what the new semantics are
for.

The cost of being wrong in this direction is one click (switch it back off); the
cost of being wrong in the other direction is a silent bell, which is the fault
being repaired. So a literal, and the older one.

Keys stored back then that are not in this list are simply absent from the
result — they were already ignored at read time.
"""
from alembic import op
import sqlalchemy as sa


revision = "e4a17c2b98d1"
down_revision = "d3e91b7c05aa"
branch_labels = None
depends_on = None

#: The registry as it was BEFORE Session 27 — i.e. the only sources a stored
#: list could possibly have expressed an opinion about. Frozen on purpose; see
#: the warning in the docstring for why `suggestions` is absent.
SOURCES_AT_THIS_REVISION = ["tasks", "bookings", "finance", "staff_inbox"]


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("notification_sources_off", sa.JSON(), nullable=True)
    )

    # Cast to jsonb so `?` (does-the-array-contain-this-string) is available;
    # the old column is plain json, which has no containment operator.
    conn = op.get_bind()
    conn.execute(
        sa.text(
            """
            UPDATE users
               SET notification_sources_off = (
                       SELECT COALESCE(json_agg(key), '[]'::json)
                         FROM unnest(CAST(:registry AS text[])) AS key
                        WHERE NOT (
                            CAST(notification_sources AS jsonb) ? key
                        )
                   )
             WHERE notification_sources IS NOT NULL
               AND CAST(notification_sources AS jsonb) <> 'null'::jsonb
               AND jsonb_typeof(CAST(notification_sources AS jsonb)) = 'array'
            """
        ),
        {"registry": SOURCES_AT_THIS_REVISION},
    )
    # ⚠️ THE TWO EXTRA PREDICATES ABOVE ARE NOT DEFENSIVE PADDING. They were
    # added after measuring the dev database, and without them this migration
    # would have silenced the bell completely for four accounts.
    #
    # A JSON column can hold the VALUE `null`, which is not SQL NULL:
    # `notification_sources IS NOT NULL` is TRUE for such a row. Four dev rows
    # were in exactly that state (accounts created without ever touching the
    # settings). `'null'::jsonb ? 'tasks'` is false for every key, so the
    # subquery would have collected EVERY source into the off-set — turning
    # "never configured" into "everything muted", silently, which is a harsher
    # version of the very bug this migration removes.
    #
    # `jsonb_typeof(...) = 'array'` is the belt to that brace: anything that is
    # not a list cannot be inverted meaningfully, and skipping it leaves the row
    # at NULL, which reads as "nothing off".
    #
    # Rows left untouched (SQL NULL, JSON null, or a non-array) keep NULL, which
    # `enabled_sources` reads as "nothing off" — behaviourally identical to the
    # NULL it used to read as "everything on". Deliberately not rewritten to
    # `[]`: touching rows whose behaviour does not change is how a migration
    # acquires a blast radius it did not need.

    op.drop_column("users", "notification_sources")


def downgrade() -> None:
    op.add_column("users", sa.Column("notification_sources", sa.JSON(), nullable=True))
    conn = op.get_bind()
    conn.execute(
        sa.text(
            """
            UPDATE users
               SET notification_sources = (
                       SELECT COALESCE(json_agg(key), '[]'::json)
                         FROM unnest(CAST(:registry AS text[])) AS key
                        WHERE NOT (
                            CAST(notification_sources_off AS jsonb) ? key
                        )
                   )
             WHERE notification_sources_off IS NOT NULL
               AND CAST(notification_sources_off AS jsonb) <> 'null'::jsonb
               AND jsonb_typeof(CAST(notification_sources_off AS jsonb)) = 'array'
            """
        ),
        {"registry": SOURCES_AT_THIS_REVISION},
    )
    op.drop_column("users", "notification_sources_off")
