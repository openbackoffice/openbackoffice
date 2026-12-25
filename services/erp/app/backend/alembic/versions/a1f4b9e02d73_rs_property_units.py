"""Session RS, Block A: properties.parent_id — eine Einheiten-Ebene unter dem Gebäude

Revision ID: a1f4b9e02d73
Revises: e9a3d71c05f8
Create Date: 2026-08-15

WARUM
-----
Bis heute ist eine Property BEIDES: das Gebäude mit Adresse, Stromzähler und
Gästemappe UND die Sache, die ein Gast bucht (Modul-Docstring von
`models/property.py`: "the Property is the unit guests book"). Mit einem Haus
ging das auf. Mit zwei Apartments unter demselben Dach nicht mehr — Adresse,
Zähler und Booklet gehören dem Gebäude, Inserat, iCal-Feed und Bettenzahl
gehören der Einheit.

`parent_id` trennt die beiden Rollen, ohne eine zweite Tabelle: EIN Gebäude ist
ein Container und wird nie gebucht, buchbar ist, was keine Kinder hat. Ein Haus,
das als Ganzes vermietet wird, ist damit selbst eine Einheit (mit eigenem
Inserat) — gegebenenfalls neben den Apartments unter derselben Wurzel.

KEIN `is_building`-FLAG: die Rolle ist aus dem Baum ableitbar (Kinder ja/nein).
Ein zweites Feld wäre eine zweite Wahrheit, die driftet.

KEIN `ondelete`
---------------
Die Tabelle hat nirgends eins — die Ursprungs-Migration `e7a2c5f19d84` legt
sämtliche FKs auf `properties` ohne Regel an (property_links, property_files,
bookings, checklist_templates, checklist_items, property_ledger_entries). Die DB
kaskadiert in diesem Modul grundsätzlich nicht; der Löschpfad wird im Handler
geführt (`DELETE /properties/{id}` kennt jede abhängige Tabelle von Hand und
gibt 409, wenn Kinder existieren). Ein einzelnes `ondelete` hier wäre eine
Sonderregel an genau einer Kante.

KEINE DATENMIGRATION BEIM UPGRADE
---------------------------------
Alle Bestandszeilen bleiben mit `parent_id = NULL` gültig, und "Wurzel ohne
Kinder" ist exakt das heutige Verhalten: keine Vererbung (es gibt keine Wurzel
darüber), keine Aggregation über Kinder (es gibt keine), kein Buchungs-Guard
(der greift nur an einer Property MIT Kindern). Solange keine UI `parent_id`
setzt, ändert diese Migration an keinem einzigen Bildschirm etwas.
"""
from alembic import op
import sqlalchemy as sa


revision = "a1f4b9e02d73"
down_revision = "e9a3d71c05f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("properties", sa.Column("parent_id", sa.Integer(), nullable=True))
    op.create_index("ix_properties_parent_id", "properties", ["parent_id"])
    op.create_foreign_key(
        "properties_parent_id_fkey", "properties", "properties", ["parent_id"], ["id"]
    )


def downgrade() -> None:
    """Rückweg — und was er kostet.

    ⚠️ GEFAHRLOS NUR, SOLANGE ALLE `parent_id` NULL SIND. Existieren
    Kind-Properties, ist dieser Downgrade ein DATENVERLUST, und zwar ein stiller:
    kein Fehler, keine Warnung, nur andere Zahlen und andere Mails.

    Was konkret passiert, wenn Kinder existieren:

    * Die Kinder werden wieder eigenständige Wurzeln — mit LEERER Adresse,
      leerem `guest_booklet_url`, leerem Zähler und leerem Strompreis. Diese
      Werte lebten an der Wurzel und wurden geerbt, nie kopiert.
    * Die Gast-Mails verlieren damit `{{property_address}}`,
      `{{google_maps_url}}` und `{{booklet_url}}` — die Bestätigung geht ohne
      Adresse raus.
    * An der Wurzel gepinnte Gast-Mail- und Checklisten-Vorlagen greifen nicht
      mehr für die Buchungen der Kinder (die dreistufige Auflösung Blatt →
      Wurzel → global fällt auf zweistufig zurück).
    * ROI und Ledger des ehemaligen Gebäudes zeigen nur noch die eigenen Zeilen,
      nicht mehr die des Teilbaums.
    * Das ehemalige Gebäude ist wieder buchbar und wieder iCal-synchronisierbar.

    Der Migrations-Zyklus (Tor A-1) wird deshalb ausschliesslich gegen die
    Testdatenbank gefahren, nie gegen Dev oder Produktion mit echten Einheiten.
    """
    op.drop_constraint("properties_parent_id_fkey", "properties", type_="foreignkey")
    op.drop_index("ix_properties_parent_id", table_name="properties")
    op.drop_column("properties", "parent_id")
