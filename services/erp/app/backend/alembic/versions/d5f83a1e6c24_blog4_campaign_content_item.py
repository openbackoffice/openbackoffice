"""BLOG-4: eine Kampagne merkt sich, aus welchem Material sie geschrieben wurde

WARUM DIE SPALTE HIER STEHT UND NICHT DRUEBEN
----------------------------------------------
Der naheliegende Weg waere eine `content_publications`-Zeile mit
`channel='newsletter'` gewesen — genau so protokolliert sich der
WordPress-Push. Der Weg ist nicht gegangen worden, und der Grund steht in
`models/content.py`: `CHANNELS` ist „one per surface the catalogue can reach",
und **dieselbe** Konstante speist `_check_channels`. Das ist die Liste, die der
Composer als GEPLANTE Kanaele anbietet und die `list_due_drafts` dem Bot
aushaendigt. Waere „newsletter" dort eingetragen worden, koennte ein Item fuer
„newsletter" eingeplant werden, und der Bot bekaeme einen Kanal zum Posten
genannt, den er nicht kennt. Eine Konstante mit zwei Aufgaben, und nur eine der
beiden wollte das neue Mitglied.

Also merkt sich die Kampagne ihre Herkunft. Das ist zugleich die ehrliche
Richtung: die Kampagne ist das Ding, das AUS etwas entstanden ist.

WOZU SIE GELESEN WIRD
---------------------
`POST /content/items/{id}/campaign` fragt sie ab, bevor es schreibt. Ohne dieses
Gedaechtnis waere der zweite Druck auf denselben Knopf eine zweite Kampagne mit
demselben Text — still, und sichtbar erst in der Kampagnenliste, wo zwei
identische Entwuerfe stehen und keiner sagt, welcher der gemeinte ist.

KEIN FREMDSCHLUESSEL, UND DAS IST ABSICHT
------------------------------------------
Wird das Material geloescht, darf das weder eine Aussendung an 92 Leute
mitreissen noch den Loeschvorgang blockieren. Dieselbe Ueberlegung wie bei
`created_by_user_id` eine Spalte darueber: eine Herkunftsangabe ist ein Hinweis
auf eine Zeile, keine Abhaengigkeit von ihr. Der Index bleibt, weil danach
gesucht wird.

NULLABLE, UND DAS BLEIBT SO
---------------------------
NULL heisst „im Marketing-Composer getippt", und das sind heute alle
vorhandenen Zeilen.

DOWNGRADE
---------
Verlustfrei fuer alles ausser der Herkunftsangabe selbst. Die Kampagnen und ihr
Versand-Ledger haengen an nichts davon.
"""
from alembic import op
import sqlalchemy as sa


revision = "d5f83a1e6c24"
down_revision = "a4e2b91c7d38"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "newsletter_campaigns",
        sa.Column("content_item_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_newsletter_campaigns_content_item_id",
        "newsletter_campaigns",
        ["content_item_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_newsletter_campaigns_content_item_id",
        table_name="newsletter_campaigns",
    )
    op.drop_column("newsletter_campaigns", "content_item_id")
