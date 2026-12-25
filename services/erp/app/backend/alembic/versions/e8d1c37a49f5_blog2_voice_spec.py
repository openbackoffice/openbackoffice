"""Session BLOG-2: die Stimm-Spezifikation wird eine Zeile statt Code

Revision ID: e8d1c37a49f5
Revises: c7f4a91b2d68
Create Date: 2026-08-28

WARUM
-----
SO-2 Teil A hat den Preis benannt, den diese Migration einloest: *„Die
Stimm-Spezifikation existiert ab jetzt zweimal"* — einmal im Bot
(`_blog_build_prompt` in `the bot-telegram-bot.py`, ueber Monate kalibriert) und
ab dem ERP-Composer noch einmal dort. Zwei Fassungen derselben Stimme driften,
und die Frage ist nur, welche gerade luegt.

Diese Tabelle ist die Aufloesung: die Spezifikation wird eine Zeile, die the operator
ohne Deploy aendern kann, und die Bot-Fassung kann sterben, statt still zu
veralten.

APPEND-ONLY
-----------
Jedes Speichern schreibt eine NEUE Zeile, die aktuelle ist die mit der hoechsten
`version`. Nichts wird ueberschrieben, nichts geloescht, und „die vorherige
zurueckholen" ist wieder nur ein Anhaengen.

Das ist WENIGER Code als eine veraenderliche Zeile plus Historientabelle, nicht
mehr — und es passt zu dem, was das Ding ist: Monate Kalibrierung, bei denen der
realistische Schaden eine Bearbeitung ist, die das Ergebnis unbemerkt
verschlechtert. Vorbild ist `invoice_revisions`, ein Modul weiter.

⚠️ DER UNIQUE-CONSTRAINT IST NICHT KOSMETIK
-------------------------------------------
`(tenant_id, version)` ist das, was „hoechste Version gewinnt" ueberhaupt sicher
macht. Ohne ihn lesen zwei gleichzeitige Speicherungen beide Version 3, schreiben
beide Version 4, und der Text des Verlierers ist weg, ohne dass irgendwo etwas
rot wird.

DER SEED — UND WARUM NUR tenant B
-------------------------------
Version 1 ist die Uebersetzung der kalibrierten Bot-Fassung ins Englische, denn
the operator’s Entscheidung im Scope-Sync vom 2026-08-28 ist: der Generator schreibt
**Englisch**, also die Fassung, die nach WordPress geht. Der Bot schrieb bewusst
Deutsch (*„the operator finalisiert den Draft auf Deutsch und uebersetzt ihn am Ende
selbst"*); BLOG-3 spricht dagegen vom Feinschliff der englischen Fassung im ERP,
und dieser Widerspruch ist hier zugunsten von BLOG-3 entschieden.

Nur tenant B bekommt eine Zeile — dieselbe Begruendung wie bei `content_tags`: die
Stimme IST tenant Bs. tenant A faengt leer an, und das ist der richtige
Leerzustand, keine Luecke. Der Composer sagt dort „keine Spezifikation" und
generiert nicht.

⚠️ WAS BEWUSST NICHT IM SEED STEHT
----------------------------------
Die Regeln ueber die FORM der Antwort (nur den Artikel liefern, Markdown mit
`##`, nichts erfinden, Stil-Anker sind Ton und keine Fakten) stehen in
`services/content_ai.build_system_prompt` und damit in Code. Grund: sie sorgen
dafuer, dass der Aufrufer ueberhaupt einen Artikel zurueckbekommt, und eine
missglueckte Bearbeitung wuerde das fuer alle brechen. Was hier steht, ist
Redaktionelles — wer schreibt, in welchem Register, worueber, wie lang.

DOWNGRADE
---------
Verlustfrei fuer alles ausser der Tabelle selbst: sie faellt mitsamt allen
Versionen. Nichts anderes zeigt auf sie, `content_items` bleibt unberuehrt, und
der Composer ohne diese Tabelle ist der Stand vor BLOG-2.
"""
from alembic import op
import sqlalchemy as sa


revision = "e8d1c37a49f5"
down_revision = "c7f4a91b2d68"
branch_labels = None
depends_on = None


#: Version 1 fuer tenant B. Uebersetzt aus `_blog_build_prompt` im Bot, um genau
#: zwei Dinge veraendert: die Sprache des ERGEBNISSES ist Englisch (the operator,
#: 2026-08-28), und die Regeln ueber die Antwortform sind herausgeloest, weil
#: sie in `content_ai` gehoeren.
#:
#: Die Regel zu den Gedankenstrichen ist WOERTLICH aus der Bot-Fassung
#: uebernommen (*„NICHT bei jedem zweiten Satz einen Gedankenstrich"*) und
#: deckt sich mit the operator’s stehender Regel fuer alle Texte, die Leser sehen.
SEED_TENANT_B = """\
You are ghostwriting for the operator and writing blog articles for
tenant-b.example, an eco-resort and conservation estate in the town, South Africa.

# Voice
the operator writes in the first person, personally and reflectively, close to the
land. He works from concrete observations out of everyday life on the farm and
connects them to something larger. His recurring subjects are conservation and
the land itself, sustainability and how it actually gets paid for, Bitcoin,
building the place, and family. He is at home in both German and English and
writes English the way a person writes it, not the way a brochure does.

# Register
Warm and unhurried, never promotional. A reader should finish a paragraph
knowing something specific: the name of the tree, what the light was doing, what
a thing cost, what went wrong first. Prefer the exact detail to the general
statement. Do not sell the place; describe it and let it be worth visiting.

# Language
Write in English. This is the version that goes to the website, so it should
read as final prose rather than as a translation.

# Length
500 to 1000 words. Well composed beats long. If the material only carries 600
good words, write 600.

# Sentence rhythm
Vary how sentences connect. Do not reach for a dash every second sentence;
alternate between comma, full stop, semicolon and colon, and use the dash as one
option among several rather than the default separator. Dash-joined clauses in
series are the clearest tell of machine-written prose, and they read
mechanically even when each individual sentence is fine.

# Using the material
The notes and pictures are the substance. Not everything has to appear, and a
detail that does not earn its place should be left out; but the observations,
anecdotes and facts that are there are what the article is made of. Do not pad
around thin material, and do not write a paragraph whose content is that an
article is being written.
"""


def upgrade() -> None:
    op.create_table(
        "content_voice_specs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Integer(),
            sa.ForeignKey("tenants.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=False, server_default=""),
        # Kein Fremdschluessel, dieselbe Form wie `scheduled_by_user_id`: ein
        # geloeschter User darf die Herkunft einer Version nicht mitnehmen, und
        # eine genullte Spalte behauptete „niemand hat das geschrieben".
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint(
            "tenant_id", "version", name="uq_content_voice_spec_version"
        ),
    )
    op.create_index(
        "ix_content_voice_spec_tenant_version",
        "content_voice_specs",
        ["tenant_id", "version"],
    )

    # `INSERT ... SELECT` statt `bulk_insert`, aus demselben Grund wie beim
    # Tag-Seed: die tenant_id steht erst zur Laufzeit fest, und eine leere
    # Auswahl schreibt hier still null Zeilen statt umzufallen.
    op.execute(
        sa.text(
            "INSERT INTO content_voice_specs "
            "  (tenant_id, version, body, note, created_by_user_id, created_at) "
            "SELECT id, 1, :body, :note, NULL, CURRENT_TIMESTAMP "
            "  FROM tenants WHERE name = 'tenant B'"
        ).bindparams(
            body=SEED_TENANT_B,
            note="Seeded from the bot's calibrated prompt (BLOG-2)",
        )
    )


def downgrade() -> None:
    op.drop_index(
        "ix_content_voice_spec_tenant_version", table_name="content_voice_specs"
    )
    op.drop_table("content_voice_specs")
