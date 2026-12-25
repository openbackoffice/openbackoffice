"""Session SO-1: der Post-Katalog — was rausging und was wiederverwendbar ist

Revision ID: c5f80a2e19b4
Revises: d3a75f1c8e42
Create Date: 2026-08-20

WARUM
-----
SO-0 hat am 2026-08-20 gemessen, worauf das hier steht. Blog und Social laufen
seit Monaten im Telegram-Bot, und zwei Befunde entscheiden dieses Schema:

  * **Nicht das Posten fehlt.** Über 117 Tage haben die Adapter fast
    ausnahmslos 200/201 geantwortet. Es fehlt alles drumherum — eine Spur
    dessen, was rausging, wiederfindbares Material, und eine Fläche, die ein
    zweiter Mensch erreicht.

  * **Acht veröffentlichte Beiträge waren spurlos verschwunden**, je ID
    nachgeprüft. Ein Katalog, der nur einfügt, würde also von allein von der
    Wirklichkeit wegdriften. Deshalb trägt `content_publications` den Zustand
    `deleted` und ein `checked_at`.

VIER TABELLEN
-------------
`content_items` ist das komponierte Ding (eine Social-Runde, ein Blog-Beitrag,
ein Stück Rohmaterial), `content_publications` je eine Zeile pro Kanal, den es
tatsächlich erreicht hat, `content_assets` der Bild- und Video-Bestand, und
`content_item_assets` die Zuordnung samt Reihenfolge. Die Langfassung mit
Begründung je Tabelle steht im Modul-Docstring von `app/models/content.py`;
sie wird hier bewusst nicht wiederholt, damit es nicht zwei Fassungen gibt,
die auseinanderlaufen.

`content_publications` trägt den Text je Kanal, weil der Bot für X (280 Zeichen)
anders textet als für Meta. Ein Katalog mit nur einem Text würde falsch
wiedergeben, was ein Leser gesehen hat.

KEIN BACKFILL IN DIESER MIGRATION
---------------------------------
Die Migration legt ausschließlich Struktur an. Der Bestand — 10 Post-Runden,
32 Bilder aus dem Instagram-Umweg, 9 `/idea`-Items und 8 WordPress-Beiträge —
kommt über den Importer in `services/content_import.py`, und zwar aus zwei
Gründen NICHT hier:

  1. Er holt Daten über HTTP von Meta, X und WordPress. Eine Migration, die
     das Netz braucht, ist eine Migration, die beim Deploy hängen kann.
  2. Er ist wiederholbar und idempotent. Ein Backfill in der Migration liefe
     genau einmal, und der erste Fehlversuch wäre nicht nachholbar, ohne die
     Migration zurückzudrehen.

MANDANT
-------
tenant B (the operator’s Entscheidung in SO-0: „Nein, Social bleibt tenant B"). Die
Tabellen tragen trotzdem eine echte `tenant_id` mit Fremdschlüssel — eine
Spalte, die immer denselben Wert hält, ist billiger als eine Ausnahme von der
wichtigsten Regel des Projekts. Die Einschränkung lebt in der Konstruktion,
nicht in einer fehlenden Spalte.

ZWEIMAL DEKLARIERT
------------------
Jede Bedingung steht hier UND im Modell. Die Testdatenbank baut ihr Schema aus
`SQLModel.metadata.create_all()`, nicht über Alembic; was nur hier stünde, wäre
in keinem einzigen Test erzwungen.
"""
import sqlalchemy as sa
from alembic import op

revision = "c5f80a2e19b4"
down_revision = "d3a75f1c8e42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "content_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="draft"),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="import"),
        sa.Column("source_key", sa.String(length=255), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "kind", "source_key", name="uq_content_item_source"),
    )
    op.create_index("ix_content_items_tenant_id", "content_items", ["tenant_id"])
    op.create_index("ix_content_items_occurred_at", "content_items", ["occurred_at"])
    op.create_index(
        "ix_content_item_tenant_occurred", "content_items", ["tenant_id", "occurred_at"]
    )

    op.create_table(
        "content_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False, server_default="image"),
        sa.Column("ref", sa.String(length=255), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("mime", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.Column("duration_s", sa.Integer(), nullable=True),
        sa.Column("alt_text", sa.Text(), nullable=True),
        sa.Column("ocr_excerpt", sa.Text(), nullable=True),
        sa.Column("origin", sa.String(length=16), nullable=False, server_default="upload"),
        sa.Column("origin_url", sa.String(length=1000), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        # Der Dublettenschutz, und zugleich das Signal, an dem der Importer
        # Runden gruppiert: zwei Veroeffentlichungen, die sich ein Bild teilen,
        # sind dieselbe Runde.
        sa.UniqueConstraint("tenant_id", "sha256", name="uq_content_asset_sha"),
    )
    op.create_index("ix_content_assets_tenant_id", "content_assets", ["tenant_id"])
    op.create_index("ix_content_assets_sha256", "content_assets", ["sha256"])

    op.create_table(
        "content_publications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "item_id", sa.Integer(), sa.ForeignKey("content_items.id"), nullable=False
        ),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="published"),
        sa.Column("external_id", sa.String(length=128), nullable=True),
        sa.Column("permalink", sa.String(length=1000), nullable=True),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint(
            "channel", "external_id", name="uq_content_publication_external"
        ),
    )
    op.create_index("ix_content_publications_item_id", "content_publications", ["item_id"])
    op.create_index("ix_content_publication_item", "content_publications", ["item_id"])

    op.create_table(
        "content_item_assets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "item_id", sa.Integer(), sa.ForeignKey("content_items.id"), nullable=False
        ),
        sa.Column(
            "asset_id", sa.Integer(), sa.ForeignKey("content_assets.id"), nullable=False
        ),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("item_id", "asset_id", name="uq_content_item_asset"),
    )
    op.create_index("ix_content_item_assets_item_id", "content_item_assets", ["item_id"])
    op.create_index("ix_content_item_assets_asset_id", "content_item_assets", ["asset_id"])
    op.create_index(
        "ix_content_item_asset_item", "content_item_assets", ["item_id", "position"]
    )


def downgrade() -> None:
    # Umgekehrte Reihenfolge, sonst haengen die Fremdschluessel.
    op.drop_table("content_item_assets")
    op.drop_table("content_publications")
    op.drop_table("content_assets")
    op.drop_table("content_items")
