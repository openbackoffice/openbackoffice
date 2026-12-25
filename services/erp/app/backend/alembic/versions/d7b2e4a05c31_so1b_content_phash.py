"""Session SO-1-B: perzeptueller Hash, damit die Gruppierung auf echten Daten greift

Revision ID: d7b2e4a05c31
Revises: c5f80a2e19b4
Create Date: 2026-08-21

WARUM
-----
Der erste echte Import auf Produktion hat eine Annahme von SO-1 widerlegt.

SO-1 gruppierte Runden über `sha256`: „zwei Veröffentlichungen, die sich ein
Bild teilen, sind dieselbe Runde." Das stimmt für die **Upload**-Seite — der Bot
schickt identische Bytes an alle drei Kanäle — und ist falsch für die
**Rücklese**-Seite, die einzige, die dieser Katalog je sieht. Jedes CDN liefert
seine eigene, neu kodierte Fassung.

Gemessen an der Runde vom 2026-08-13, dieselben vier Fotos:

    Facebook   720×960  /  960×720
    Instagram  960×1280 / 1280×960
    X          900×1200 / 1200×900

Drei verschiedene SHA-256 für ein Foto, systematisch und nicht zufällig. Ergebnis
des ersten Laufs: **42 Einträge, wo etwa 13 Runden existieren**, und **133
Dateien für rund 48 verschiedene Fotos**.

⚠️ **Der Test in SO-1 war grün und die Annahme trotzdem falsch**, weil die
Fixtur ihre Bilder selbst erzeugte und deshalb identische Bytes hatte. Eine
selbstgebaute Vorlage kann diese Lücke nicht schliessen; das hat erst der Lauf
gegen echte Kanäle getan.

WAS DIE SPALTE IST
------------------
Ein 64-Bit-Difference-Hash als 16 Hexzeichen: Graustufen, auf 9×8 verkleinert,
je ein Bit pro waagrechtem Nachbarpaar. Was das überlebt, ist die STRUKTUR des
Bildes — genau das, was Skalieren und Neukodieren erhalten.

Text und nicht BIGINT: ein 64-Bit-Wert läuft in einem signed BIGINT über, und
ein Vorzeichenwechsel mitten in einem Distanzvergleich ist die Sorte Fehler, die
nur für die Hälfte der Bilder auftritt.

⚠️ **Die Schwelle ist gemessen, nicht gewählt.** Über alle 8 778 Paare der 133
echten Bilder fallen die Hamming-Distanzen in zwei Häufungen mit einer LEEREN
Lücke dazwischen: 0–8 (85 Paare, dasselbe Foto neu kodiert), **nichts bei 9, 10
oder 11**, ab 12 alles andere. `PHASH_MAX_DISTANCE = 8` sitzt in dieser Lücke.

NULLABLE, UND DAS BLEIBT SO
---------------------------
Videos bekommen keinen — es gibt kein Motiv, das ein Standbild-Hash beschreiben
würde — und ein Bild, das Pillow nicht öffnen kann, auch nicht. NULL heisst
„nimmt nur an der exakten Entdopplung teil", was die ehrliche Rückfallebene ist.
Deshalb auch kein Backfill hier: die bestehenden Zeilen bekommen ihren Hash beim
nächsten Import, und der Katalog wird für diese Session ohnehin einmal geleert
und neu geholt (die 42 Einträge lassen sich nicht nachträglich zusammenfalten,
weil die Zuordnung nie existiert hat).
"""
import sqlalchemy as sa
from alembic import op

revision = "d7b2e4a05c31"
down_revision = "c5f80a2e19b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("content_assets", sa.Column("phash", sa.String(length=16), nullable=True))
    op.create_index("ix_content_assets_phash", "content_assets", ["phash"])


def downgrade() -> None:
    op.drop_index("ix_content_assets_phash", table_name="content_assets")
    op.drop_column("content_assets", "phash")
