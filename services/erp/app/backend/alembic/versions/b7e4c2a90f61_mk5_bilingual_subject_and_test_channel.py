"""Session MK-5: the subject gets a second language, and the channels get a private one

Revision ID: b7e4c2a90f61
Revises: d5f83a1e6c24
Create Date: 2026-09-09

TWO CHANGES, ONE SESSION, AND THEY ARE UNRELATED ON PURPOSE
------------------------------------------------------------
Both come out of the operator’s round of 2026-09-09 and neither is big enough to be a
migration of its own. They touch different tables and nothing here depends on
the order.

1. THE SUBJECT IS RENAMED AND GAINS A GERMAN HALF
--------------------------------------------------
`newsletter_campaigns.subject` becomes `subject_en`, and `subject_de` is added
beside it. the operator: *"betreff muss auch in beiden sprachen möglich sein"*.

⚠️ **A RENAME, not add-copy-drop, and the difference is the data.** There is one
real campaign on production (id 10, sent 2026-09-08 to 94 people) and its
subject is already a hand-joined bilingual string: *"New Article - and
Newsletter Updates / Neuer Artikel - und News zum Newsletter"*. Copying that
into both new columns would look tidy and would be wrong — the renderer joins
the two halves, so that campaign would render its own sentence twice. Renaming
puts the existing string where it belongs (the campaign that was written
English-first) and leaves the German half empty, which is the truth: nobody
wrote a separate German subject, because until today there was nowhere to put
one.

⚠️ **`subject_de` gets a `server_default` and then LOSES it again**, which looks
like ceremony and is not. `f2c7a48b6e15` created this family of columns with no
DDL default at all — the defaults live in Python — and the test database builds
its schema from `SQLModel.metadata.create_all()`, which emits no DDL default
either (the reason `e4a1c8f37b26` spells out at length). A `server_default` left
in place would therefore exist on production and nowhere else, and that drift is
what this repo keeps paying for. But `ADD COLUMN ... NOT NULL` needs a value for
the row that already exists, so the default is applied for the length of the
statement and dropped immediately after. Result: the same DDL both sides.

2. THE CHANNELS GAIN `is_public`, AND A THIRD CHANNEL APPEARS
--------------------------------------------------------------
the operator, same round: *"da links in den test-emails nicht funktionieren: wir legen
meine emails als testgruppe an. so kann ich die newsletter richtig verschicken,
ich sehe die sprachen und themen"*.

The occasion is precise and it is not a preference. A TEST send carries the
literal token `newsletter.TEST_UNSUBSCRIBE_TOKEN`, and the public route answers
that with a note instead of the real page — deliberately, since a draft has no
ledger row and therefore no real token. So the one thing a test send cannot
rehearse is the half of the mail that MK-4 was about: the unsubscribe link and
the preference page. A real send to a real list of his own addresses can, and
`newsletter_campaigns` already targets exactly one channel with the composer
already able to choose it. **The cheapest correct mechanism was therefore a
third channel, not a second kind of recipient.**

`is_public` is what keeps that channel out of the 98 subscribers' way: the
public preference page lists only public channels. It gates the ASKING and not
the sending — see the column comment on the model for why those are different
questions.

⚠️ **The channel ROWS are not inserted here.** `ensure_channels()` in
`services/marketing.py` creates whatever is missing from `CHANNEL_DEFINITIONS`,
and it is what the test database and every future environment rely on, because
they never run migrations. Inserting here as well would be a second creator of
the same rows, and the two would drift the first time a name changed. This
migration only widens the table; the rows follow on first use.

⚠️ **And no subscriber is added or subscribed by this migration.** the operator’s five
addresses are production data, and four of them are already subscribers. They
join the test channel through `PATCH /marketing/subscribers/{id}`, by a human,
on the screen built for it in the same session.
"""
import sqlalchemy as sa
from alembic import op

revision = "b7e4c2a90f61"
down_revision = "d5f83a1e6c24"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "newsletter_campaigns", "subject", new_column_name="subject_en"
    )
    op.add_column(
        "newsletter_campaigns",
        sa.Column("subject_de", sa.String(), nullable=False, server_default=""),
    )
    # See the header: the default exists only for the duration of the ADD.
    op.alter_column("newsletter_campaigns", "subject_de", server_default=None)

    op.add_column(
        "newsletter_channels",
        sa.Column(
            "is_public", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
    )
    op.alter_column("newsletter_channels", "is_public", server_default=None)


def downgrade() -> None:
    """Reversible, with ONE stated loss.

    The rename goes back cleanly. `subject_de` is dropped, and whatever German
    subject lines had been written by then go with it — there is no column left
    to hold them and folding them into `subject` would produce a joined string
    that nobody typed.

    `is_public` is dropped too. A test channel already created keeps existing and
    becomes visible on the public preference page again, since without the column
    there is nothing to hide it by. That is the reason to delete such a channel
    BEFORE downgrading rather than after: this migration cannot delete it for
    you, because it cannot tell a test channel apart from a real one somebody
    added meanwhile.
    """
    op.drop_column("newsletter_channels", "is_public")
    op.drop_column("newsletter_campaigns", "subject_de")
    op.alter_column(
        "newsletter_campaigns", "subject_en", new_column_name="subject"
    )
