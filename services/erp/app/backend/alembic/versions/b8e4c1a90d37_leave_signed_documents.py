"""Der gezeichnete Antrag ist ein Dokument, kein Feld am Antrag

Revision ID: b8e4c1a90d37
Revises: a7d3f1c58e29
Create Date: 2026-08-19

WARUM
-----
the operator hatte unterschriebene Urlaubsanträge in der Hand und keinen Ort dafür.
Gemessen, nicht vermutet: das Link-Feld für ein gezeichnetes Dokument existierte
an GENAU EINEM Moment — hinter dem Häkchen „Historic backfill" WÄHREND ein
Antrag angelegt wird — und `PATCH /leave/requests/{id}` weist alles ab, was
nicht mehr `draft` ist. Ein genehmigter Antrag konnte also nie einen bekommen.

Deshalb hat Chantels Annual leave einen Link (als Backfill erfasst) und die
Sick- und Family-responsibility-Anträge keinen: die liefen durch den normalen
Workflow, wo es das Feld nie gab.

WARUM DIE SPALTE AM DOKUMENT HÄNGT UND NICHT AM ANTRAG
-------------------------------------------------------
Ein gezeichnetes Blatt ist ein Dokument der Personalakte, das ZUFÄLLIG von einem
Antrag handelt — nicht eine Eigenschaft des Antrags. Hängt die Verknüpfung am
Dokument, ist es EINE Zeile, die an beiden Orten auftaucht: im Documents-Tab wie
jedes andere Dokument, und am Antrag als „Signed document". Genau das war
the operator’s Formulierung („oder umgekehrt … dass es automatisch auch bei dokumenten
erscheint").

Die Gegenrichtung wäre `leave_requests.document_url` gewesen, das es schon gibt
— und genau die schafft diese Migration ab. Zwei Orte für dieselbe Datei sind
zwei Wahrheiten; FB7 hat dieselbe Klasse Fehler für Adresse und Bankkonto
beseitigt, mit derselben Begründung: ein Fakt, ein Zuhause, zwei Flächen.

DIE ÜBERNAHME IST DER HEIKLE TEIL, ALSO STEHT SIE HIER UND NICHT IM CODE
------------------------------------------------------------------------
Jeder bestehende `leave_requests.document_url` wird zu einer Zeile in
`employee_documents` (Typ `leave_request`, verknüpft mit dem Antrag) und
DANACH am Antrag auf NULL gesetzt. Beides in einer Migration, weil ein
halbfertiger Zustand — kopiert, aber nicht geleert — die Dublette wäre, die hier
gerade abgeschafft wird.

`filename` wird gebaut statt geraten: „Signed <Leave-Type> <Startdatum>.pdf" ist
kein Versprechen über den Dateityp, sondern die Beschriftung in der Liste; die
echte Datei liegt auf OneDrive und ihr Name steht dort. Ein leerer oder
whitespace-only Link wird übersprungen (nichts zu übernehmen), und `uploaded_at`
erbt `created_at` des Antrags, damit die Zeile nicht so aussieht, als wäre sie
heute entstanden.

Die Spalte `leave_requests.document_url` bleibt STEHEN, leer, mit einem
Deprecation-Hinweis im Modell. Sie zu droppen wäre unumkehrbar für einen
Gewinn, den es nicht gibt: sie wird von keinem Schema mehr gelesen oder
geschrieben (gemessen: nur `api/v1/leave.py`, kein PDF, kein Template), und ein
`downgrade` kann die Werte damit sauber zurückholen.

REIHENFOLGE BEIM LÖSCHEN
------------------------
`employee_documents.leave_request_id` zeigt jetzt auf `leave_requests`. Wer eine
Personalakte hart löscht, muss die Dokumente VOR den Anträgen löschen — sonst
schlägt der Fremdschlüssel zu. `staff.delete_employee` tat das schon in dieser
Reihenfolge; ein Test hält es ab jetzt fest, statt sich darauf zu verlassen.
"""
from alembic import op
import sqlalchemy as sa


revision = "b8e4c1a90d37"
down_revision = "a7d3f1c58e29"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "employee_documents",
        sa.Column("leave_request_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        "ix_employee_documents_leave_request_id",
        "employee_documents",
        ["leave_request_id"],
    )
    op.create_foreign_key(
        "fk_employee_documents_leave_request_id",
        "employee_documents",
        "leave_requests",
        ["leave_request_id"],
        ["id"],
    )

    # Übernahme: jeder Antrags-Link wird eine Dokumentenzeile. `TRIM` faengt den
    # Fall "Spalte gesetzt, aber leer" ab — der waere sonst eine Zeile ohne Ziel
    # und verletzte `ck_employee_document_has_source`.
    op.execute(
        """
        INSERT INTO employee_documents (
            employee_id, doc_type, filename, external_url,
            uploaded_at, uploaded_by_user_id, description, leave_request_id
        )
        SELECT
            lr.employee_id,
            'leave_request',
            'Signed ' || COALESCE(lt.name_display, 'leave') || ' ' || lr.start_date::text || '.pdf',
            TRIM(lr.document_url),
            lr.created_at,
            lr.created_by_user_id,
            'Carried over from the leave request when signed documents moved into the personnel file.',
            lr.id
        FROM leave_requests lr
        LEFT JOIN leave_types lt ON lt.id = lr.leave_type_id
        WHERE lr.document_url IS NOT NULL AND TRIM(lr.document_url) <> ''
        """
    )
    op.execute(
        "UPDATE leave_requests SET document_url = NULL WHERE document_url IS NOT NULL"
    )


def downgrade() -> None:
    # Die Links zurueck an den Antrag, dann die uebernommenen Zeilen weg. Nur die
    # Zeilen, die diese Migration erzeugt hat, sind erkennbar an der Verknuepfung
    # — von Hand angelegte Dokumente mit `leave_request_id` gaebe es vor dem
    # Upgrade nicht, danach schon; der Downgrade traegt den zuletzt angehaengten
    # Link zurueck und laesst die Zeilen selbst stehen, statt Arbeit zu loeschen,
    # die jemand nach dem Upgrade gemacht hat.
    op.execute(
        """
        UPDATE leave_requests lr
        SET document_url = d.external_url
        FROM (
            SELECT DISTINCT ON (leave_request_id) leave_request_id, external_url
            FROM employee_documents
            WHERE leave_request_id IS NOT NULL AND external_url IS NOT NULL
            ORDER BY leave_request_id, uploaded_at DESC
        ) d
        WHERE d.leave_request_id = lr.id
        """
    )
    op.drop_constraint(
        "fk_employee_documents_leave_request_id", "employee_documents", type_="foreignkey"
    )
    op.drop_index("ix_employee_documents_leave_request_id", table_name="employee_documents")
    op.drop_column("employee_documents", "leave_request_id")
