"""Session MK-3: Antworten auf den Newsletter landen dort, wo jemand liest

Revision ID: a7d3f1c58e29
Revises: c9e2f4a71b58
Create Date: 2026-08-18

WARUM
-----
Der Newsletter geht aus `someone@example.com` raus. Antworten sollen in
`someone@example.com` landen — und der harte Teil der Begründung ist nicht
Bequemlichkeit, sondern dass der Standardweg heute ins Nichts führt:

**Der `newsletter@`-Posteingang wird nicht gepollt.** Gemessen am 2026-08-17:
`imap_host` und `imap_password_enc` sind an dieser Zeile leer, und das ist
Absicht — es ist ein reines Sendepostfach. Eine Antwort dorthin sieht also
niemand, nie. Ohne `Reply-To` schreibt ein Mensch, der auf den Newsletter
antwortet, in einen Briefkasten ohne Schlüssel.

DIE SPALTE HÄNGT AM POSTFACH, NICHT AN DER KAMPAGNE
---------------------------------------------------
Sie wird von BEIDEN Sendewegen gelesen — `services/newsletter.build_message()`
und `services/mail_smtp.send_mail()`. Läse nur der Newsletter sie, hiesse
dasselbe Feld an zwei Postfächern zweierlei, und daraus werden später zwei
Prüfungen mit verschiedener Bedeutung.

Praktisch ist die zweite Hälfte heute folgenlos, und das ist wichtig gegen ein
naheliegendes Missverständnis: `reply_to` ist kein globaler Schalter. Gesetzt
wird die Spalte nur an `tenant B-2`, und aus dem Postfach sendet ausser dem
Newsletter nichts. Jedes andere Postfach — `someone@example.com`,
`someone@example.com`, `erp@` — behält `NULL` und verschickt damit GAR KEINE
`Reply-To`-Kopfzeile; Antworten gehen dort weiterhin an die Absenderadresse. Ein
Überspringen zwischen Postfächern kann es nicht geben, weil die Spalte je Zeile
gilt.

KEIN `server_default`, UND DIESMAL AUCH KEIN ZWEISTUFIGER WEG
--------------------------------------------------------------
`ADD COLUMN` mit `nullable=True` braucht keinen Default für das ALTER selbst:
bestehende Zeilen bekommen NULL, und NULL ist hier der gültige Normalfall
("dieses Postfach lenkt Antworten nicht um"). Damit sieht die Spalte am Ende
exakt so aus wie das, was `SQLModel.metadata.create_all()` in der Testdatenbank
baut.

Das unterscheidet sie von `hidden_in_mail_module` in `c9e2f4a71b58`: das ist
NOT NULL, und ein `ADD COLUMN NOT NULL` auf eine Tabelle mit Zeilen braucht
einen Default für das ALTER — der dort direkt danach wieder entfernt wird, genau
damit die beiden Schemata nicht auseinanderlaufen. Hier gibt es diesen Grund
nicht, also gibt es den Umweg auch nicht.
"""
from alembic import op
import sqlalchemy as sa
import sqlmodel


revision = "a7d3f1c58e29"
down_revision = "c9e2f4a71b58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mail_accounts",
        sa.Column("reply_to", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    )


def downgrade() -> None:
    """Rückwärts ist hier billig — mit genau einer Einschränkung.

    Der alte Code kennt die Spalte nicht und schreibt sie nicht; eine gesetzte
    Adresse wird nach dem Downgrade schlicht ignoriert, und Antworten gehen
    wieder an `someone@example.com` — also in den Briefkasten, den niemand
    öffnet. Kein Datenverlust, aber ein stiller Rückfall in genau das Verhalten,
    das diese Migration behebt.

    Was ein Rollback ohnehin nicht rückgängig macht: bereits versendete Mails.
    Die tragen ihre `Reply-To`- und `List-Unsubscribe`-Kopfzeilen weiter, und
    der `mailto:`-Abmeldeweg aus MK-3 will danach genauso bedient werden wie
    vorher.
    """
    op.drop_column("mail_accounts", "reply_to")
