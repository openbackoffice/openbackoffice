"""Session MK-1, Teil A: das Marketing-Modul, Abonnenten, Kanäle, Einwilligung

Revision ID: f2c7a48b6e15
Revises: a1f4b9e02d73
Create Date: 2026-08-16

WARUM
-----
Brevo ist heute der Ort der Wahrheit über 96 Abonnenten, ihre Sprache und ihre
Einwilligung. the operator’s Entscheidung vom 2026-08-15 ("Variante B") dreht das um:
das ERP hält Abonnenten, Kanäle, Einwilligung und Inhalte, Brevo bleibt vorerst
der Draht. Diese Migration legt den Datenraum dafür an. Sie versendet nichts,
und es gibt in dieser Session keinen Weg, der versendet.

Drei Tabellen statt Spalten an `persons`, je mit eigenem Grund — die Langfassung
steht im Modul-Docstring von `app/models/marketing.py`:

  * Ein Abonnent ist eine eigene Entität mit optionalem Link auf eine Person.
    Der Präzedenzfall gegen das Fluten des CRM ist `exclude_tag` in persons.py,
    das nur existiert, weil Saison-Gäste die Kontaktliste unbrauchbar machten.
  * Der Kanal ist eine ZEILE, keine Spalte. Die Trennung "privat/magazin" ist
    vertagt, nicht verworfen; als Zeile ist der zweite Kanal ein INSERT.
  * `newsletter_subscriptions` trägt bewusst KEIN `tenant_id` — es hängt wie
    `kb_links` indirekt am Mandanten des Abonnenten. Vermerkt als dokumentierte
    Ausnahme in DataModels.md.

    ⚠️ KORRIGIERT IN MK-2 TEIL A: hier stand „die Kante wird im Handler
    geprüft". **Diese Prüfung gibt es nicht.** Die Invariante hält
    KONSTRUKTIV — an beiden Erzeugungsstellen stammen Abonnent und Kanal aus
    derselben lokalen `tenant_id` aus `user.default_tenant_id`, und einen Kanal
    kann man gar nicht auswählen. Geschrieben werden muss die Prüfung an dem
    Tag, an dem ein Endpunkt das erlaubt (zweiter Kanal „privat/magazin",
    vertagt); Muster ist `_check_person`. Langfassung im Modul-Docstring von
    `app/models/marketing.py`.

`UNIQUE (tenant_id, email)` ist der Dublettenschutz, den `persons` nicht hat. Er
trägt nur, weil jeder Schreibweg durch dieselbe `normalize_email()` läuft.

KEIN BREITEN-BACKFILL
---------------------
Diese Migration verteilt das Modul NICHT an bestehende Nutzer. Sie schreibt
genau EINE Berechtigungszeile (the operator, `manage`), weil das Modul laut
Entscheidung 6 nur er sieht, bis alles getestet ist. Zusammen mit
`PRESET_EXCLUDED` in `app/core/permissions.py` heisst das: `full_access` und
`service_readonly` reichen `marketing` auch dann nicht weiter, wenn ein Admin
eines der beiden Presets NEU anwendet. Ohne die eine gezielte Zeile hielte nach
dieser Migration NIEMAND das Modul (deny-by-default plus Preset-Ausschluss plus
kein Backfill ergibt null Halter), und der Checkpoint lieferte etwas aus, das
sein Eigentümer nicht öffnen kann.

Die Adresse steht als LITERAL hier und wird nicht aus `app.core.permissions`
importiert — die Konvention aus a7e3c19d5f60:45-56: "a migration must describe
the world as it was when it ran."

KEIN `ondelete` AUF `person_id`
-------------------------------
Die `properties`-Familie hat auch keins (a1f4b9e02d73:24-32). Die DB kaskadiert
in diesem Repo grundsätzlich nicht; der Löschpfad wird im Handler geführt.
`DELETE /persons/{id}` setzt `person_id` auf NULL, bevor die Person geht — der
Abonnent überlebt den CRM-Kontakt, seine Einwilligung gehört ihm.

KEINE KANAL-OBERFLÄCHE
----------------------
Der Kanal entsteht hier (genau einer, für tenant B) und ein zweites Mal im Code
als get-or-create. Das ist kein Versehen: die Testdatenbank fährt keine
Migrationen, sie baut ihr Schema aus `SQLModel.metadata.create_all()`. Ein
Kanal, der nur hier entsteht, existiert in JEDEM Test nicht.
"""
from alembic import op
import sqlalchemy as sa
import sqlmodel


revision = "f2c7a48b6e15"
down_revision = "a1f4b9e02d73"
branch_labels = None
depends_on = None


#: Der eine Halter des Moduls (Scope-Sync 7f, 2026-08-16). Literal, kein Import.
MODULE_OWNER_EMAIL = "someone@example.com"
MODULE_OWNER_LEVEL = "manage"

#: Der eine Kanal (Scope-Sync 7d) und sein Mandant (7b: nur tenant B).
CHANNEL_KEY = "default"
CHANNEL_NAME = "Newsletter"
CHANNEL_TENANT_NAME = "tenant B"


def upgrade() -> None:
    op.create_table(
        "newsletter_channels",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("key", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("description", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "key", name="uq_newsletter_channel_tenant_key"),
    )
    op.create_index(
        op.f("ix_newsletter_channels_tenant_id"),
        "newsletter_channels",
        ["tenant_id"],
        unique=False,
    )

    op.create_table(
        "newsletter_subscribers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("first_name", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("last_name", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("language", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("language_source", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("status_source", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("status_at", sa.DateTime(), nullable=True),
        sa.Column("consent_source", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("consent_at", sa.DateTime(), nullable=True),
        sa.Column("person_id", sa.Integer(), nullable=True),
        sa.Column("import_batch_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("imported_at", sa.DateTime(), nullable=True),
        # KEIN FK — Muster deleted_rows: ein gelöschter Nutzer nimmt die Herkunft
        # der Zeile nicht mit.
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("notes", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        # KEIN ondelete, s. Docstring.
        sa.ForeignKeyConstraint(["person_id"], ["persons.id"]),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "email", name="uq_newsletter_subscriber_email"),
    )
    op.create_index(
        op.f("ix_newsletter_subscribers_tenant_id"),
        "newsletter_subscribers",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_newsletter_subscribers_person_id"),
        "newsletter_subscribers",
        ["person_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_newsletter_subscribers_import_batch_id"),
        "newsletter_subscribers",
        ["import_batch_id"],
        unique=False,
    )
    op.create_index(
        "ix_newsletter_subscribers_tenant_status",
        "newsletter_subscribers",
        ["tenant_id", "status"],
        unique=False,
    )

    op.create_table(
        "newsletter_subscriptions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("subscriber_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("subscribed_at", sa.DateTime(), nullable=False),
        sa.Column("unsubscribed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["channel_id"], ["newsletter_channels.id"]),
        sa.ForeignKeyConstraint(["subscriber_id"], ["newsletter_subscribers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "subscriber_id", "channel_id", name="uq_newsletter_subscription"
        ),
    )
    op.create_index(
        op.f("ix_newsletter_subscriptions_subscriber_id"),
        "newsletter_subscriptions",
        ["subscriber_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_newsletter_subscriptions_channel_id"),
        "newsletter_subscriptions",
        ["channel_id"],
        unique=False,
    )

    # Der eine Kanal. `created_at`, `updated_at` und `is_active` stehen explizit
    # da: ein SQLModel-Default feuert in `op.execute()` nicht, und die drei
    # Spalten sind NOT NULL.
    op.execute(
        f"""
        INSERT INTO newsletter_channels
            (tenant_id, key, name, description, is_active, created_at, updated_at)
        SELECT id, '{CHANNEL_KEY}', '{CHANNEL_NAME}',
               'The Taking Stock newsletter, imported from Brevo.',
               true, now(), now()
        FROM tenants WHERE name = '{CHANNEL_TENANT_NAME}'
        ON CONFLICT (tenant_id, key) DO NOTHING
        """
    )

    # Die eine Berechtigungszeile. ON CONFLICT DO NOTHING nach Muster
    # c4e18b7d2a95: ein erneuter Lauf darf keine zweite Zeile erzeugen, und ein
    # von Hand gesetzter Wert bleibt stehen.
    op.execute(
        f"""
        INSERT INTO user_module_permissions (user_id, module, level)
        SELECT id, 'marketing', '{MODULE_OWNER_LEVEL}'
        FROM users WHERE email = '{MODULE_OWNER_EMAIL}'
        ON CONFLICT (user_id, module) DO NOTHING
        """
    )


def downgrade() -> None:
    """Rückweg — und was er kostet.

    ⚠️ GEFAHRLOS NUR, SOLANGE KEINE ABONNENTEN DRINSTEHEN. Nach Teil B wirft
    dieser Rückweg **96 Einwilligungen** weg, und zwar still: kein Fehler, keine
    Warnung, nur eine leere Liste. Was verloren geht, ist nicht die Adresse (die
    steht bis auf Weiteres auch in Brevo), sondern der Beleg — wann jemand
    zugestimmt hat, woher diese Angabe kommt, wer sich abgemeldet hat und wann.
    Genau das ist der Grund, aus dem das Modul überhaupt gebaut wird.

    Dazu geht die Berechtigungszeile: nach einem Rück- und Vorwärtsgang ohne
    erneuten Lauf DIESER Migration hält niemand mehr das Modul.

    Der Migrations-Zyklus (TOR A-1) wird deshalb nur gefahren, solange die
    Tabellen leer sind. Ist Teil B gelaufen, wird er NICHT wiederholt.
    """
    op.execute("DELETE FROM user_module_permissions WHERE module = 'marketing'")
    op.drop_table("newsletter_subscriptions")
    op.drop_index(
        "ix_newsletter_subscribers_tenant_status", table_name="newsletter_subscribers"
    )
    op.drop_table("newsletter_subscribers")
    op.drop_table("newsletter_channels")
