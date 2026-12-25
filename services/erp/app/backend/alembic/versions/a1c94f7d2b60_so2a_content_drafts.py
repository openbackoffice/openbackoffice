"""Session SO-2 Teil A: der Entwurf zieht ins ERP — Planzeit und geplante Kanaele

Revision ID: a1c94f7d2b60
Revises: d7b2e4a05c31
Create Date: 2026-08-21

WARUM
-----
SO-0 hat am 2026-08-20 gemessen, was diese Migration aufloest: der gesamte
Entwurfszustand des Bots liegt im Prozessspeicher, gegen ~1,5 Neustarts pro Tag
bei 24 h TTL. **Ein Entwurf ueberlebt im Mittel keine 16 Stunden.** Nicht das
Posten fehlt — die Adapter antworten seit Monaten 200/201 —, sondern ein Ort,
an dem ein halbfertiger Gedanke einen Neustart ueberlebt.

Der Katalog aus SO-1 haelt seit dem 2026-08-20, was rausging. Diese Migration
gibt ihm die andere Haelfte: was rausgehen SOLL.

WAS ENTSTEHT
------------
  * `content_items.scheduled_at` — wann es rausgehen soll. NULL = ungeplant,
    und das ist der haeufigste Fall, nicht der Ausnahmefall.
  * `content_items.scheduled_by_user_id` — wer geplant hat. **Kein
    Fremdschluessel**, nach dem Muster von `deleted_rows`: ein geloeschter
    Nutzer nimmt die Herkunft der Planung nicht mit ins Grab.
  * `content_publications.status` kennt zusaetzlich `planned` — eine Zeile, die
    sagt „dieser Entwurf soll auf diesen Kanal", mit `external_id`,
    `permalink` und `published_at` auf NULL.
  * `uq_content_publication_planned` — ein PARTIELLER Unique-Index
    `(item_id, channel) WHERE status = 'planned'`. Ohne ihn passen beliebig
    viele identische Planzeilen nebeneinander, denn `uq_content_publication_
    external` blockt NULLs nicht. In Teil C waere das derselbe Beitrag zweimal
    gepostet.

KEIN CHECK ZU AENDERN — GEMESSEN, NICHT ANGENOMMEN
--------------------------------------------------
`content_publications.status` ist ein `VARCHAR(16)` ohne CHECK-Constraint und
ohne PG-Enum; die Werteliste lebt ausschliesslich als Python-Tupel in
`app/models/content.py`. Am 2026-08-21 gegen die Dev-Datenbank nachgesehen
(`pg_constraint` kennt dort nur PK, FK und `uq_content_publication_external`).
Diese Migration braucht deshalb kein `DROP CONSTRAINT ... ADD CONSTRAINT` und
faehrt nicht in die Einbahnstrasse `ALTER TYPE ... ADD VALUE`, die sich nicht
zuruecknehmen liesse. **Wer hier spaeter einen CHECK ergaenzt, muss diesen
Absatz mit aendern.**

KEIN BACKFILL
-------------
Nach dieser Migration gilt fuer JEDE bestehende Zeile: `scheduled_at IS NULL`,
und keine Publikation traegt `planned`. Alles, was heute im Katalog steht, ist
Vergangenheit und bleibt es. Jede Abfrage, die „geplant" meint, fragt deshalb
`scheduled_at IS NOT NULL` — **nicht** `status = 'draft'`, denn `draft` ist der
Default von `content_items.status` und traegt Zeilen, die nie jemand geplant
hat.

KEINE NEUE TABELLE
------------------
`content_items` traegt `status='draft'` und `source='manual'` bereits,
`source_key` ist NULL-faehig, und `uq_content_item_source` blockt NULLs nicht.
Ein Entwurf ist dasselbe Ding wie ein Eintrag, nur in einem frueheren Zustand.
Eine zweite Tabelle muesste beim Uebergang eine Zeile kopieren und haette von
da an zwei Wahrheiten ueber denselben Beitrag.

KEIN `scheduled_at` AN `content_publications`
---------------------------------------------
Die Planzeit lebt am Item, nicht am Kanal (the operator’s Antwort im Scope-Sync,
2026-08-21): ein Entwurf geht zu EINEM Zeitpunkt auf alle gewaehlten Kanaele.
Das ist der Fall, den SO-0 gemessen hat — Post-RUNDEN, nicht Einzelposts. Je
Kanal eine eigene Zeit laesst sich spaeter nachruesten, ohne diese Wahl
zurueckzunehmen; umgekehrt waere es eine Datenmigration.

KEIN JOB
--------
Diese Migration begleitet keinen Abhol-Mechanismus. Es gibt in Teil A niemanden,
der einen faelligen Entwurf veroeffentlichen koennte — ein Waechter ohne
Aufrufer ist genau der Fehler, den SO-1 vermieden hat. Ueberfaellige Entwuerfe
werden in der Oberflaeche markiert und sonst in Ruhe gelassen.

ZEITZONE
--------
`scheduled_at` ist **naive UTC**, wie jedes Datetime im Bestand — deshalb
`sa.DateTime()` ohne `timezone=True`. Eine gemischte Konvention in einer Tabelle
ist der Fehler, den niemand sieht, bis ein Beitrag zwei Stunden zu frueh
rausgeht. Die Durchsetzung liegt bei den Schemas in `api/v1/content.py`.

ZWEIMAL DEKLARIERT
------------------
Der Index steht hier UND im Modell. Die Testdatenbank baut ihr Schema aus
`SQLModel.metadata.create_all()`, nicht ueber Alembic; was nur hier stuende,
waere in keinem einzigen Test wirksam. Die Wertelisten stehen hier bewusst NICHT
— eine Migration importiert nichts aus `app.models`, damit sie auch dann noch
laeuft, wenn das Modell laengst weitergezogen ist.

DOWNGRADE UND SEIN PREIS
------------------------
`downgrade()` ist NICHT verlustfrei, und zwar in zwei Richtungen:
geplante, noch nicht veroeffentlichte Eintraege verlieren ihre Planung ohne
Warnung, und `planned`-Publikationszeilen wuerden zu einem Wert, den die
Werteliste danach nicht mehr kennt. Sie werden deshalb geloescht statt
stehengelassen — eine Zeile mit einem unbekannten Status ist schlimmer als
keine Zeile, weil sie jede spaetere Abfrage in eine Richtung verzerrt, die
niemand erwartet.

**Die Reihenfolge in `downgrade()` ist nicht beliebig:** erst die
`planned`-Zeilen loeschen, dann den Index, dann die Spalten. Stuende ein
Wertebereichs-Schritt vor dem DELETE, faellt die Migration um — und zwar erst
auf der Datenbank, auf der es Daten gibt.
"""
from alembic import op
import sqlalchemy as sa


revision = "a1c94f7d2b60"
down_revision = "d7b2e4a05c31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "content_items",
        sa.Column("scheduled_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "content_items",
        sa.Column("scheduled_by_user_id", sa.Integer(), nullable=True),
    )
    # Die Zeitleiste der Entwuerfe sortiert nach dieser Spalte, und sie ist zu
    # weit ueberwiegend NULL, als dass ein voller Index sich lohnte.
    op.create_index(
        "ix_content_item_scheduled",
        "content_items",
        ["tenant_id", "scheduled_at"],
        postgresql_where=sa.text("scheduled_at IS NOT NULL"),
    )
    # Ein Item hat je Kanal HOECHSTENS EINE Planzeile. `uq_content_publication_
    # external` schuetzt das nicht: sie steht auf `(channel, external_id)`, und
    # eine Planzeile hat keine `external_id`. Postgres haelt NULLs fuer
    # verschieden, also passen beliebig viele nebeneinander.
    op.create_index(
        "uq_content_publication_planned",
        "content_publications",
        ["item_id", "channel"],
        unique=True,
        postgresql_where=sa.text("status = 'planned'"),
    )


def downgrade() -> None:
    # ① zuerst die Zeilen, die es danach nicht mehr geben darf
    op.execute("DELETE FROM content_publications WHERE status = 'planned'")
    # ② der Wertebereich braucht nichts — es gibt keinen CHECK und kein Enum
    #    (s. Docstring; gemessen, nicht angenommen)
    # ③ dann die Indizes
    op.drop_index("uq_content_publication_planned", table_name="content_publications")
    op.drop_index("ix_content_item_scheduled", table_name="content_items")
    # ④ zuletzt die Spalten
    op.drop_column("content_items", "scheduled_by_user_id")
    op.drop_column("content_items", "scheduled_at")
