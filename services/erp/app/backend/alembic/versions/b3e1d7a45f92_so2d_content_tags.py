"""Session SO-2 Teil D: die freigegebenen Hashtags werden eine pflegbare Tabelle

Revision ID: b3e1d7a45f92
Revises: a1c94f7d2b60
Create Date: 2026-08-22

WARUM
-----
Am 2026-08-22 ging der erste im ERP geschriebene Beitrag raus, woertlich:

    Paws pause for a special moment at tenant B #the town #Gardenroute
    #MapofAfrica

Zwei der drei Tags stehen auf der Liste des Bots, `#MapofAfrica` nicht — und
drei Tags, wo der Reiniger des Bots bei einem reinen X-Beitrag zwei erlaubt.
Ueber den Bot-Weg waere `#MapofAfrica` mit einer Logzeile entfernt worden; ueber
das ERP ging er raus, weil `_erp_post_one_channel` den Text unveraendert an den
Adapter reicht.

Das ist eine ENTSCHEIDUNG und keine Panne (den selbst getippten Text hinter dem
Ruecken des Autors umzuschreiben waere die schlechtere Voreinstellung). Was
fehlte, ist die andere Haelfte: der Composer zeigte die Liste nicht, also konnte
niemand sie befolgen, ohne sie auswendig zu kennen.

WARUM EINE TABELLE UND KEINE KONSTANTE
--------------------------------------
Die Liste existiert bereits DREIMAL — `SOCIAL_HASHTAG_WHITELIST` im Bot, der
Reiniger daneben, der sie durchsetzt, und der Hinweistext im Composer, der sagt,
dass sie fuer hier geschriebene Beitraege nicht gilt. Eine vierte Kopie als
Frontend-Konstante waere die einzige, die man ohne Deploy nicht aendern kann —
und genau „man soll noch weitere hinzufuegen koennen" ist die Bitte, sie ohne
Deploy zu aendern.

⚠️ DER PREIS: ZWEI LISTEN, BIS TEIL B
--------------------------------------
Der Bot behaelt seine Liste. Sein eigener Kompositionsweg laeuft weiter durch
`_social_clean_caption`, und diese Session fasst den Telegram-Weg nicht an. Es
gibt also ab jetzt ZWEI Listen freigegebener Tags, die auseinanderlaufen
koennen, sobald jemand diese hier editiert. Beim Seed sind sie identisch.

Tragbar ist das, weil beide an verschiedenen Stellen beissen: diese Tabelle
SCHLAEGT nur VOR (kein Filter beruehrt einen im ERP geschriebenen Beitrag),
die Bot-Liste filtert nur, was der Bot selbst komponiert hat. Keine kann die
andere still ueberstimmen. **In Teil B soll die Bot-Kopie sterben** — dessen
LLM-Weg liest dann diese Tabelle.

DIE 26 TAGS STEHEN HIER WOERTLICH
---------------------------------
Und nicht als Import aus `app.models`. Das ist die Hausregel aus
`a1c94f7d2b60`: eine Migration importiert nichts aus der Anwendung, damit sie
auch dann noch laeuft, wenn das Modell laengst weitergezogen ist. Diese Liste
ist ein SCHNAPPSCHUSS vom 2026-08-22, kein Spiegel — ab dem Seed ist die
Tabelle die Wahrheit, und niemand seedet ein zweites Mal.

Kleingeschrieben, weil die Bot-Liste kleingeschrieben ist. Eine Schreibweise zu
erfinden (`#GardenRoute`) waere Daten erfinden; die Spalte `tag` ist ab jetzt
editierbar, also kann the operator sie setzen, ohne dass jemand raten muss.

NUR tenant B
----------
Der Seed haengt an `tenants.name = 'tenant B'`, denn die Liste IST tenant Bs:
`#tenant B`, `#ecoresort`, `#luxuryecostay`. tenant A startet leer, und das ist
der richtige Leerzustand, keine Luecke — eine Holding, die eines Tages Kanaele
bekommt, braucht eigene Woerter. Findet die Migration den Mandanten nicht (eine
frische Datenbank ohne Seed-Daten), legt sie nichts an und faellt nicht um:
`INSERT ... SELECT` ueber eine leere Auswahl schreibt null Zeilen.

DOWNGRADE
---------
Verlustfrei fuer alles ausser den von Hand ergaenzten Tags — die Tabelle faellt
mitsamt ihnen. Ein Zurueckdrehen bringt den Seed beim naechsten Upgrade wieder,
aber nicht, was jemand dazugeschrieben hat. Das ist die uebliche Eigenschaft
einer Tabelle, die Nutzereingaben haelt, und sie wird hier nur benannt, damit
niemand `downgrade` fuer folgenlos haelt.
"""
from alembic import op
import sqlalchemy as sa


revision = "b3e1d7a45f92"
down_revision = "a1c94f7d2b60"
branch_labels = None
depends_on = None


#: Schnappschuss von `SOCIAL_HASHTAG_WHITELIST` (the bot-telegram-bot.py, Stand
#: 2026-08-22), Gruppen erhalten, Reihenfolge wie dort. 26 Tags.
SEED: list[tuple[str, str]] = [
    ("Brand", "tenant B"),
    ("Location", "gardenroute"),
    ("Location", "wildernesssouthafrica"),
    ("Location", "wildernessza"),
    ("Location", "westerncape"),
    ("Location", "southafrica"),
    ("Location", "southafricatravel"),
    ("Travel and interest", "ecoresort"),
    ("Travel and interest", "ecotravel"),
    ("Travel and interest", "sustainabletravel"),
    ("Travel and interest", "luxuryecostay"),
    ("Travel and interest", "natureretreat"),
    ("Travel and interest", "slowtravel"),
    ("Travel and interest", "boutiquehotel"),
    ("Travel and interest", "hiddengems"),
    ("Setting", "oceanview"),
    ("Setting", "mountainview"),
    ("Setting", "the town"),
    ("Setting", "fynbos"),
    ("Setting", "indianocean"),
    ("Activity", "hiking"),
    ("Activity", "beachlife"),
    ("Activity", "sunsetlovers"),
    ("Activity", "goldenhour"),
    ("Activity", "birdwatching"),
    ("Activity", "starrynight"),
]


def upgrade() -> None:
    op.create_table(
        "content_tags",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Integer(),
            sa.ForeignKey("tenants.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("tag", sa.String(length=100), nullable=False),
        sa.Column("tag_key", sa.String(length=100), nullable=False, index=True),
        sa.Column("group_label", sa.String(length=50), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.UniqueConstraint("tenant_id", "tag_key", name="uq_content_tag_key"),
    )
    op.create_index(
        "ix_content_tag_tenant_group",
        "content_tags",
        ["tenant_id", "group_label", "position"],
    )

    # Der Seed. `INSERT ... SELECT` statt `bulk_insert`, weil die tenant_id erst
    # zur Laufzeit feststeht und eine leere Auswahl hier still null Zeilen
    # schreibt statt umzufallen.
    position = 0
    last_group = None
    for group, tag in SEED:
        if group != last_group:
            position = 0
            last_group = group
        op.execute(
            sa.text(
                "INSERT INTO content_tags "
                "  (tenant_id, tag, tag_key, group_label, position, created_at) "
                "SELECT id, :tag, :tag_key, :group_label, :position, CURRENT_TIMESTAMP "
                "  FROM tenants WHERE name = 'tenant B'"
            ).bindparams(tag=tag, tag_key=tag, group_label=group, position=position)
        )
        position += 1


def downgrade() -> None:
    op.drop_index("ix_content_tag_tenant_group", table_name="content_tags")
    op.drop_table("content_tags")
