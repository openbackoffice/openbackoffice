"""Session BLOG-1: die Idea-Inbox bekommt ihre Zustaende und ihren Zielzeiger

Revision ID: c7f4a91b2d68
Revises: b3e1d7a45f92
Create Date: 2026-08-27

WARUM
-----
Neun `kind='idea'`-Zeilen liegen seit Juni in `content_items`. Der Bot sammelt
sie unter `~/knowledge/blog-inbox/`, der Importer zieht sie herein, und danach
passiert nichts mehr mit ihnen: sie liessen sich nicht sortieren, nicht
ergaenzen, nicht entdoppeln und nicht wegwerfen. Der Composer (BLOG-2) soll
daraus Text machen, ohne zu wissen, was davon doppelt oder tot ist — diese
Migration ist die Haelfte davon, die im Schema lebt.

EINE SPALTE UND ZWEI STATUSWERTE
--------------------------------
`merged_into_item_id` sagt, wohin der Inhalt einer Idee ging, als sie die Inbox
verliess. Gesetzt zusammen mit `status='used'`, NULL bei `discarded`.

Die beiden Statuswerte stehen in `ITEM_STATUSES` im Modell und werden hier
NICHT als Check-Constraint erzwungen — die Spalte ist eine `VARCHAR(16)` ohne
Constraint, so wie sie es seit der ersten Content-Migration ist. Das ist keine
Nachlaessigkeit, sondern der bestehende Zuschnitt: die Werte werden in den
Pydantic-Schemas und in `ITEM_STATUSES` geprueft, und ein Check-Constraint
nachtraeglich einzufuehren waere eine Aenderung an bestehenden Zeilen, die
diese Session nicht braucht.

⚠️ KEIN FREMDSCHLUESSEL, UND DAS IST DER PUNKT
----------------------------------------------
`merged_into_item_id` zeigt auf `content_items.id`, ist aber bewusst kein FK —
dieselbe Form wie `scheduled_by_user_id`. Ein Cascade-Delete wuerde die
Quell-Idee mit dem Ziel loeschen, und dann steht sie wieder vor dem Importer,
der sie beim naechsten Lauf neu anlegt. Genau diese Schleife sollen die
Zustaende verhindern.

Der Grund dafuer ist gemessen: `content_import.read_idea_items` liest den
`/idea`-Ordner bei JEDEM Sammellauf, und `_write` erkennt eine Idee an
`(tenant_id, kind, source_key)`. Eine hart geloeschte Zeile findet er nicht, also
legt der naechste Lauf sie wieder an. Deshalb gibt es hier ueberhaupt Zustaende
statt eines DELETE.

KEIN BACKFILL
-------------
Alle bestehenden Zeilen bekommen `merged_into_item_id IS NULL`, und das ist
richtig: nichts in dieser Tabelle ist bisher irgendwohin gewandert. Die neun
Ideen behalten `status='draft'` und stehen damit ab dem Deploy in der Inbox —
was der gewuenschte Anfangszustand ist, kein Zufall.

DOWNGRADE
---------
⚠️ **Nicht verlustfrei, und die Stelle ist benennbar.** Die Spalte faellt, also
geht der Zielzeiger verloren. Schlimmer: Zeilen mit `status` `used` oder
`discarded` bleiben stehen und tragen dann einen Wert, den das
zurueckgedrehte `ITEM_STATUSES` nicht kennt — sie faenden sich in der Timeline
wieder, weil deren Bedingung die Negation von `(manual AND draft)` ist.

Deshalb setzt `downgrade` beide Werte auf `draft` zurueck, bevor die Spalte
faellt. Das ist ein Datenverlust (die Unterscheidung ist weg), aber ein
sichtbarer: die Ideen liegen danach wieder alle in der Inbox, statt still an der
falschen Stelle aufzutauchen.
"""
from alembic import op
import sqlalchemy as sa


revision = "c7f4a91b2d68"
down_revision = "b3e1d7a45f92"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "content_items",
        sa.Column("merged_into_item_id", sa.Integer(), nullable=True),
    )
    #: Die Inbox fragt „was ist noch pendent" und „was ist erledigt" — beides
    #: ueber `(tenant_id, kind, status)`. Partiell auf `idea`, weil die anderen
    #: rund 40 Zeilen die Frage nie stellen und ein voller Index sie mittruege.
    op.create_index(
        "ix_content_item_inbox",
        "content_items",
        ["tenant_id", "status", "occurred_at"],
        postgresql_where=sa.text("kind = 'idea'"),
    )


def downgrade() -> None:
    #: Zuerst die Zustaende zuruecknehmen, dann die Spalte. Andersherum blieben
    #: Zeilen mit einem Status stehen, den es nicht mehr gibt — siehe Docstring.
    op.execute(
        "UPDATE content_items SET status = 'draft' "
        "WHERE status IN ('used', 'discarded')"
    )
    op.drop_index("ix_content_item_inbox", table_name="content_items")
    op.drop_column("content_items", "merged_into_item_id")
