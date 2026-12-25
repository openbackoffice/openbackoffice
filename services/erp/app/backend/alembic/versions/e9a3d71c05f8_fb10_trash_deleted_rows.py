"""FB10 Nachtrag: deleted_rows — der Papierkorb

Revision ID: e9a3d71c05f8
Revises: d8f5c2a71b64
Create Date: 2026-08-13

WHY
---
the operator hielt zwei Board-Karten für Dubletten — gleicher Titel, unterschiedliche
Beschreibungen, und das Board zeigt keine Beschreibungen. Er löschte eine. Der
Task-Delete war ein Hard Delete, das Änderungslog deckt nur Employees und
Berechtigungen ab, und der private Schlüssel für die Sicherungen liegt
absichtlich nicht auf der Box. Also konnte nichts auf dem Server sagen, was in
der Zeile stand.

WARUM EINE ARCHIV-TABELLE UND KEIN `deleted_at`-FLAG
Vor der Entscheidung gemessen: `select(Task)` steht an **17 Stellen in 10
Dateien**. Jede davon bräuchte einen zusätzlichen Filter, und die eine, die ihn
nicht bekommt, zeigt gelöschte Tasks an einer Stelle, an die niemand denkt —
dieselbe Fehlerklasse wie ein vergessener `tenant_id`-Filter, den CLAUDE.md als
die teuerste dieses Projekts führt.

Die Zeile herauszunehmen erhält dagegen die Invariante, die ohnehin schon gilt:
was in `tasks` steht, ist ein lebender Task. Kein einziger Leser ändert sich,
also kann auch keiner etwas vergessen.

KEIN FOREIGN KEY auf `users`: ein Benutzer kann selbst gelöscht werden, und das
darf die Historie dessen, was er gelöscht hat, nicht mitnehmen.
`tenant_id` ist nullable, weil ein Task zu keiner Firma gehören kann (D138).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "e9a3d71c05f8"
down_revision = "d8f5c2a71b64"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "deleted_rows",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("original_id", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=True),
        sa.Column("deleted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_deleted_rows_table_name", "deleted_rows", ["table_name"])
    op.create_index("ix_deleted_rows_tenant_id", "deleted_rows", ["tenant_id"])
    op.create_index("ix_deleted_rows_deleted_by_user_id", "deleted_rows", ["deleted_by_user_id"])
    # Gelesen wird neueste zuerst, aufgeräumt älteste zuerst.
    op.create_index("ix_deleted_rows_deleted_at", "deleted_rows", ["deleted_at"])


def downgrade() -> None:
    # Der Papierkorb geht dabei verloren. Das ist der ehrliche Preis eines
    # Downgrades und kein Grund, die Tabelle stehen zu lassen: was hier liegt,
    # ist per Definition schon einmal gelöscht worden.
    op.drop_index("ix_deleted_rows_deleted_at", table_name="deleted_rows")
    op.drop_index("ix_deleted_rows_deleted_by_user_id", table_name="deleted_rows")
    op.drop_index("ix_deleted_rows_tenant_id", table_name="deleted_rows")
    op.drop_index("ix_deleted_rows_table_name", table_name="deleted_rows")
    op.drop_table("deleted_rows")
