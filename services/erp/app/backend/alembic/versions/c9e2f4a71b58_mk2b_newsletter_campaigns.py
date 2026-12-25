"""Session MK-2, Teil B: der Newsletter bekommt seinen Weg nach draussen

Revision ID: c9e2f4a71b58
Revises: e4a1c8f37b26
Create Date: 2026-08-17

WARUM
-----
Teil A hat der Sprache ihren dritten Fall gegeben, damit der Composer gegen ein
Feld gebaut wird, das die Wahl trägt. Teil B baut den Versand: eine Kampagne,
ein Ledger, und einen Abmeldeweg, den ein Mensch ohne Login gehen kann.

Diese Migration versendet nichts. Sie legt den Datenraum an, in dem ein Versand
protokolliert wird — und genau dieses Protokoll ist der Grund, warum der
Rückweg unten einen Preis hat, den sein Docstring nennt.

ZWEI TABELLEN, EINE SPALTE
--------------------------
`newsletter_campaigns` hält Betreff und die zwei Körper. **Keine
denormalisierten Zähler** (`recipient_count`, `sent_count`, `failed_count`):
jede Zahl wird aus dem Ledger gezählt. Zwei Orte für dieselbe Zahl sind zwei
Wahrheiten, und die zweite ist die, die driftet — beim ersten Lauf, der zwischen
Versand und Inkrement stirbt, also genau dann, wenn jemand die Zahl braucht.

`newsletter_campaign_sends` ist das Ledger: eine Zeile je (Kampagne, Abonnent),
mit Adresse und Sprache als SCHNAPPSCHUSS. Es ist der EINZIGE Beleg darüber, wer
was bekommen hat — der Newsletter geht eine Ebene unter `send_mail()` raus und
erzeugt deshalb keine `Mail`-Zeile (92 Empfänger wären 92 Zeilen im geteilten
Postfach und 92 CRM-Verknüpfungen).

`UNIQUE (campaign_id, subscriber_id)` ist der Doppelsende-Riegel, dieselbe
Doppelrolle wie `uq_guest_send_booking_touchpoint`. Er ist die ZWEITE
Verteidigungslinie: die erste ist, dass `POST /send` ausserhalb von `'draft'`
mit 409 antwortet.

`unsubscribe_token_hash` IST NULLABLE, UND DAS IST TRAGEND
----------------------------------------------------------
Der Klartext-Token lebt die Dauer eines Funktionsaufrufs: er wird gemintet, in
die Mail geschrieben und nie gespeichert. Also muss er in DEMSELBEN Schritt
entstehen, in dem die Mail gebaut wird — Phase 2 der Sendeschleife — und nicht
beim `POST /send`, das Minuten und einen Prozessneustart früher liegen kann.
Eine Zeile im Zustand `'pending'` hat noch keine Mail und folglich keinen Link,
für den ein NOT NULL etwas garantieren könnte. Postgres lässt beliebig viele
NULL unter einem Unique-Index zu, der Riegel bleibt intakt.

Wer in Phase 1 mintet, hat den Klartext beim Mailbau nicht mehr, und aus sha256
kommt er nicht zurück: es gäbe schlicht keinen Link in der Mail.

KEIN `server_default` AUF DEN NEUEN TABELLEN
--------------------------------------------
Die Marketing-Familie trägt keine DDL-Defaults, und die Testdatenbank baut ihr
Schema aus `SQLModel.metadata.create_all()` statt über Alembic. Ein Default nur
hier wäre wieder eine Diskrepanz zwischen den beiden Schemata — dieselbe Klasse
Fehler, die am 2026-08-16 gefunden wurde.

`mail_accounts.hidden_in_mail_module` ist die eine Ausnahme, und sie ist nur
mechanisch eine: `ADD COLUMN NOT NULL` auf eine Tabelle mit Zeilen braucht einen
Default für das ALTER selbst. Er wird direkt danach wieder entfernt, damit die
Spalte am Ende exakt so aussieht wie das, was `create_all()` in der Testdatenbank
baut.

WOFÜR DIESE SPALTE DA IST
-------------------------
`someone@example.com` kommt als zweites company-Konto für tenant B dazu. Ohne
diese Spalte stünde es im Postfach-Umschalter des Mail-Moduls (leer, weil ohne
IMAP) und — schlimmer — in der Absenderauswahl des Composers, weil die auf
`can_send` filtert und SMTP ja gerade der Zweck ist. Eine normale Antwort aus dem
Newsletter-Postfach ist eine Fehlbedienung, die niemand bemerkt, auf der Adresse,
an deren Reputation die ganze Liste hängt.

`active = false` wäre der falsche Hebel: `get_mail_accounts()` filtert darauf,
und der Newsletter fände sein eigenes Konto dann nicht mehr.

KEINE BERECHTIGUNGSZEILE, KEIN BACKFILL
---------------------------------------
`PRESET_EXCLUDED` bleibt bestehen (the operator, 2026-08-17) — entgegen der bisherigen
MK-2-Abnahme. Die Ausnahme wurde entschieden, als das Modul nur Adressen hielt;
mit einem Versandweg hiesse `full_access`, dass ein erneuter Klick auf den
Preset-Knopf jemandem als Nebenwirkung einer Firmenzuweisung die Möglichkeit
gäbe, 92 Menschen anzuschreiben. Neues Ende der Ausnahme: wenn ein Zweiter das
Modul halten soll.
"""
from alembic import op
import sqlalchemy as sa
import sqlmodel


revision = "c9e2f4a71b58"
down_revision = "e4a1c8f37b26"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "newsletter_campaigns",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("subject", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        # Text, nicht String: ein Newsletter-Körper ist Rich-Text aus dem
        # Composer und geht in die Kilobytes. `nullable=False` ausgeschrieben —
        # `Column(Text)` allein ist nullable (communication_log.py:30-33).
        sa.Column("body_en", sa.Text(), nullable=False),
        sa.Column("body_de", sa.Text(), nullable=False),
        # 'draft' | 'sending' | 'sent' | 'cancelled' | 'failed'. Als String und
        # nicht als Postgres-Enum: ein Enum braucht für jeden neuen Wert eine
        # Migration (change_log.py:41-43).
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        # Bewusst KEIN FK auf mail_accounts.key: das ist der Beleg, durch welches
        # Postfach das rausging. Ein gelöschtes Postfach darf die Geschichte
        # weder umschreiben noch den Löschvorgang blockieren.
        sa.Column(
            "sent_from_account_key", sqlmodel.sql.sqltypes.AutoString(), nullable=True
        ),
        # KEIN FK — Muster deleted_rows, wie bei newsletter_subscribers.
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["channel_id"], ["newsletter_channels.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_newsletter_campaigns_tenant_id"),
        "newsletter_campaigns",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_newsletter_campaigns_channel_id"),
        "newsletter_campaigns",
        ["channel_id"],
        unique=False,
    )

    op.create_table(
        "newsletter_campaign_sends",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("campaign_id", sa.Integer(), nullable=False),
        sa.Column("subscriber_id", sa.Integer(), nullable=False),
        # Schnappschüsse: was die Person zum Zeitpunkt des Laufs war.
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column(
            "language_at_send", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        # 'pending' | 'sending' | 'sent' | 'failed'.
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        # Kein mail_id: der Newsletter erzeugt keine Mail-Zeile.
        sa.Column("message_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        # NULLABLE, s. Docstring — der Klartext entsteht erst beim Mailbau.
        sa.Column(
            "unsubscribe_token_hash",
            sqlmodel.sql.sqltypes.AutoString(),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["campaign_id"], ["newsletter_campaigns.id"]),
        sa.ForeignKeyConstraint(["subscriber_id"], ["newsletter_subscribers.id"]),
        sa.PrimaryKeyConstraint("id"),
        # Der Doppelsende-Riegel, zweite Verteidigungslinie hinter der
        # Zustandsprüfung in `POST /send`.
        sa.UniqueConstraint(
            "campaign_id", "subscriber_id", name="uq_newsletter_campaign_send"
        ),
    )
    op.create_index(
        op.f("ix_newsletter_campaign_sends_campaign_id"),
        "newsletter_campaign_sends",
        ["campaign_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_newsletter_campaign_sends_subscriber_id"),
        "newsletter_campaign_sends",
        ["subscriber_id"],
        unique=False,
    )
    # Unique UND indiziert: der Index ist die Nachschlage-Struktur des
    # Abmeldelinks (exaktes WHERE auf den Hash), unique ist der Riegel dagegen,
    # dass zwei Zeilen je denselben Token tragen.
    op.create_index(
        op.f("ix_newsletter_campaign_sends_unsubscribe_token_hash"),
        "newsletter_campaign_sends",
        ["unsubscribe_token_hash"],
        unique=True,
    )
    # Der Zähl-Index für `/progress`: die Fortschrittsanzeige fragt alle 10 s
    # nach den Zahlen je Status einer Kampagne.
    op.create_index(
        "ix_newsletter_campaign_sends_campaign_status",
        "newsletter_campaign_sends",
        ["campaign_id", "status"],
        unique=False,
    )

    # ── Das Newsletter-Postfach aus dem Mail-Modul heraushalten ──────────────
    # Zweistufig, damit am Ende KEIN server_default stehen bleibt: die
    # Testdatenbank baut ihr Schema aus create_all() und hätte sonst eine andere
    # Spaltendefinition als die Produktion.
    op.add_column(
        "mail_accounts",
        sa.Column(
            "hidden_in_mail_module",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.alter_column("mail_accounts", "hidden_in_mail_module", server_default=None)


def downgrade() -> None:
    """Rückwärts — und dieser Weg hat einen Preis, den er nennen muss.

    Nach einem Versand wirft `drop_table` auf `newsletter_campaign_sends` den
    EINZIGEN Beleg weg, wer wann welchen Newsletter bekommen hat. Es gibt keine
    zweite Spur: der Newsletter geht am `send_mail()`-Pfad vorbei und legt keine
    `Mail`-Zeile im Postfach an, gerade damit 92 Empfänger nicht 92 Zeilen und
    92 CRM-Verknüpfungen erzeugen. Was hier gelöscht wird, ist also weg.

    Und was ein Rollback ohnehin nicht rückgängig macht: die versendeten Mails.
    Ist ein Lauf durch, tragen sie Abmeldelinks auf eine Route, die es nach
    diesem Downgrade nicht mehr gibt — der Link läuft ins Leere. Das ist der
    Grund, aus dem der erste echte Versand ein eigener, bewusster Handgriff ist.

    Ledger zuerst, dann die Kampagne: der Fremdschlüssel zeigt in diese
    Richtung. Muster f2c7a48b6e15:222-233, dessen Docstring seinen Preis
    ebenfalls benennt.
    """
    op.drop_column("mail_accounts", "hidden_in_mail_module")

    op.drop_index(
        "ix_newsletter_campaign_sends_campaign_status",
        table_name="newsletter_campaign_sends",
    )
    op.drop_index(
        op.f("ix_newsletter_campaign_sends_unsubscribe_token_hash"),
        table_name="newsletter_campaign_sends",
    )
    op.drop_index(
        op.f("ix_newsletter_campaign_sends_subscriber_id"),
        table_name="newsletter_campaign_sends",
    )
    op.drop_index(
        op.f("ix_newsletter_campaign_sends_campaign_id"),
        table_name="newsletter_campaign_sends",
    )
    op.drop_table("newsletter_campaign_sends")

    op.drop_index(
        op.f("ix_newsletter_campaigns_channel_id"), table_name="newsletter_campaigns"
    )
    op.drop_index(
        op.f("ix_newsletter_campaigns_tenant_id"), table_name="newsletter_campaigns"
    )
    op.drop_table("newsletter_campaigns")
