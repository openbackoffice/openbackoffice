"""BLOG-3: merkt sich, welches Bild in der WordPress-Media-Library schon liegt

WARUM DIESE SPALTE UEBERHAUPT
-----------------------------
Der Push laedt jedes Bild eines Artikels in die Media-Library von tenant-b.example
und baut aus den zurueckgegebenen IDs die Divi-Galerien. Ohne ein Gedaechtnis
dafuer wuerde jeder ZWEITE Push dieselben Bilder erneut hochladen — WordPress
dedupliziert nicht, es haengt `-1`, `-2` an den Dateinamen — und die Library
waechst bei jedem Feinschliff um einen vollstaendigen Satz Karteileichen.
Gemessen am ersten echten Artikel auf Produktion (Item 106) waeren das
**14 Bilder je Wiederholung**.

Damit ist es keine Bequemlichkeit, sondern die Bedingung dafuer, dass „zweiter
Push aktualisiert denselben Entwurf" ueberhaupt eine ehrliche Aussage ist: ein
Entwurf, dessen Galerien auf jedesmal neue Media-IDs zeigen, ist kein
aktualisierter Entwurf.

WARUM AUF `content_assets` UND NICHT IN EINER EIGENEN TABELLE
--------------------------------------------------------------
Es gibt genau EINE Site (`content_wp_url` ist eine globale Einstellung, keine je
Firma), also ist die Beziehung Bild→Media-ID eins zu eins. Eine
Zuordnungstabelle waere die richtige Form fuer mehrere Sites und ist heute eine
Tabelle mit einer Fremdschluesselspalte und einem Wert — die Form, die
`SO-2 Teil D` bei der Herkunftsspalte zu Recht abgelehnt hat.

⚠️ **Kommt eine zweite Site dazu** (tenant A hat eine, nur keine
Konfiguration), dann ist DAS der Moment fuer die Zuordnungstabelle, und diese
Spalte wandert hinein. Nicht vorher: eine Tabelle, die auf eine zweite Site
wartet, die es nicht gibt, ist eine Migration ohne Leser.

NULLABLE, UND DAS BLEIBT SO
---------------------------
NULL heisst „noch nie nach WordPress geschickt", und das ist der Zustand fast
aller Zeilen — die 133 Bilder aus dem SO-1-Backfill kamen ueberwiegend von Meta
und X. Ein Vorgabewert 0 waere eine Media-ID, die es gibt.

DOWNGRADE
---------
Verlustfrei fuer alles ausser dem Gedaechtnis selbst. Danach laedt der naechste
Push wieder alles hoch, was funktioniert und nur unsauber ist.
"""
from alembic import op
import sqlalchemy as sa


revision = "a4e2b91c7d38"
down_revision = "e8d1c37a49f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "content_assets",
        sa.Column("wp_media_id", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("content_assets", "wp_media_id")
