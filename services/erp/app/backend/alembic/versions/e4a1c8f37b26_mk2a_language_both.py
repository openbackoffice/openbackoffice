"""Session MK-2, Teil A: 'both' becomes a language

Revision ID: e4a1c8f37b26
Revises: f2c7a48b6e15
Create Date: 2026-08-16

WHY
---
the operator’s decision of 2026-08-16: a newsletter goes out bilingually in ONE mail,
English on top and German below it. Only somebody who states a preference gets a
single language. That makes `language_source='unknown'` on 91 of 96 subscribers
not a data gap but the valid normal state: "has not chosen yet, receives both".

Today those 91 rows say `language='en'` — not because anyone chose English, but
because `map_language()` returned ("en", "unknown") for an empty SPRACHE cell and
the column is NOT NULL with a Python default of 'en'. **The value lies.** A send
path built against it would mail 91 people in English alone, which not one of
them asked for.

`language_source` is not the way out: it records WHERE a value came from, and it
loses that answer the moment somebody chooses. So the third value goes on the
column that carries the choice.

NOT NULLABLE, and that is measured rather than preferred: `SubscriberOut`
declares `language: str` and `language_source: str` (not Optional), and it is the
`response_model` of four routes. A NULL would break their response validation,
and softening the schema would give up the guarantee that every row has an answer.

'BOTH' MEANS TWO THINGS, ON PURPOSE
-----------------------------------
After this migration, `language='both'` reads together with its source:

    language_source='unknown'  ->  "never asked, receives both"
    language_source='manual'   ->  "chose both"

Functionally identical — both get the same mail — but different for the question
"whom do we still have to ask". That is `language_source`'s second job from here
on, next to provenance, and it is written on the model and at LANGUAGES too.

There is deliberately NO way back from ('both','manual') to ('both','unknown'):
whoever has chosen counts as asked. The preference centre will need that
transition; it is not built here.

NO server_default, AND THAT IS THE LOAD-BEARING LINE
----------------------------------------------------
f2c7a48b6e15:110 created the column as `nullable=False` with no server_default at
all, exactly like `language_source` and `status`. The DDL carries no default for
these columns; the default lives only in Python.

Adding one here would INVENT a default that never existed — and produce precisely
the drift this repo keeps paying for: `SQLModel.metadata.create_all()` emits no
DDL default from `Field(default="both")`, so the test database would have none
while production had one. Same reason there is no CHECK constraint: the test
database never runs migrations (tests/conftest.py:231-233), so a constraint
declared only here is enforced in no test. The enforcement lives in `LANGUAGES`
and the four 422 checks that read it.

THE BACKFILL CRITERION
----------------------
`WHERE language_source = 'unknown'`, NOT `WHERE language = 'en'`. Both hit the
same 91 rows today, which is exactly why it is worth writing down: two equal
counts are not yet the same set. `language='en'` would tomorrow also catch
everyone who genuinely chose English. `language_source='unknown'` means "has not
chosen", and that is the intended set.

Expected effect: 91 rows move from 'en' to 'both'; the 5 rows with
`language_source='imported'` stay 'de'.
"""
from alembic import op

revision = "e4a1c8f37b26"
down_revision = "f2c7a48b6e15"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE newsletter_subscribers SET language = 'both' "
        "WHERE language_source = 'unknown'"
    )


def downgrade() -> None:
    """Deliberately a no-op, and the reason is the same one that motivated the
    upgrade.

    The way back cannot reconstruct the state before: afterwards nobody can tell
    which 'both' row came from this backfill and which one was a choice. Setting
    them all to 'en' would restore today's lie rather than yesterday's data, so
    the values stay where they are.

    After a downgrade WITHOUT a code rollback, 'both' therefore remains in the
    column. That is harmless as long as `LANGUAGES` knows three values. With a
    code rollback, see the "Rollback" section of the pull request: nothing breaks
    hard, but the old `map_language()` returns 'en' again and the next import
    report claims 91 differences that are not there.
    """
    pass
