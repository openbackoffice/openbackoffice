"""Extra round after Session 22: per-task AI routing, the usage log, the rate list

D140 — the two fixed capabilities become an enumerated task table.
Mail drafting and OCR lived as six rows in `app_settings`
(`ai_mail_base_url`, `ai_doc_api_key_enc`, ...). That was right while one PPQ
account served both and wrong the moment the goal became steering cost, because
cost is a property of the CALL and there are more kinds of call than two. The
six rows move into `ai_task_configs` as the `mail_draft` and `ocr` rows and are
then deleted, so nothing is duplicated and nothing is lost.

The API key moves as CIPHERTEXT, untouched. It is Fernet-encrypted with a key
derived from SECRET_KEY (D96), which has not changed, so copying the string
across is enough — and it means this migration never holds a plaintext
credential, not even in a temporary variable.

D142 — the starting routing. `collaboration_chat` is seeded to the the production box's
Ollama, which is the whole point of the round: it is the most frequent AI call
in the app and the cheapest to move off a metered provider. `mail_draft` and
`ocr` keep whatever they had, so nothing that works today changes behaviour.

`embedding` is seeded local too, and deliberately does NOT inherit the chat
default at runtime (see services/ai_provider._chain): /embeddings is a
different endpoint and needs a model that returns vectors. Nothing calls it yet.

D144 — `ai_usage_log` is new data, not a migration of existing data. The premise
that usage was already recorded did not survive reading the client: it took
`choices[0].message.content` and discarded the provider's `usage` block. There
is therefore no history to backfill, and the panel starts empty by construction.

`ai_model_rates` is created EMPTY on purpose. Seeding prices I cannot verify
would produce a cost panel that looks authoritative and is wrong; an unrated
model reports as unrated. Local endpoints need no row at all, being free by
construction rather than by data entry.

Revision ID: c7a4e91f2b58
Revises: a5d21c8f6e34
Create Date: 2026-07-31
"""
import sqlalchemy as sa
from alembic import op

revision = "c7a4e91f2b58"
down_revision = "a5d21c8f6e34"
branch_labels = None
depends_on = None


# Same constant as services/ai_provider.LOCAL_OLLAMA_BASE_URL. Repeated rather
# than imported: a migration has to keep meaning what it meant on the day it
# ran, and importing from application code makes a historical step change when
# a future session edits a constant.
LOCAL_OLLAMA_BASE_URL = "http://192.0.2.10:11434/v1"

_OLD_KEYS = {
    "mail_draft": ("ai_mail_base_url", "ai_mail_model", "ai_mail_api_key_enc"),
    "ocr": ("ai_doc_base_url", "ai_doc_model", "ai_doc_api_key_enc"),
}


def upgrade() -> None:
    op.create_table(
        "ai_task_configs",
        sa.Column("task", sa.String(), primary_key=True),
        sa.Column("base_url", sa.String(), nullable=False, server_default=""),
        sa.Column("model", sa.String(), nullable=False, server_default=""),
        sa.Column("api_key_enc", sa.String(), nullable=False, server_default=""),
        sa.Column("max_input_tokens", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column(
            "updated_by_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    op.create_table(
        "ai_usage_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column("task", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("endpoint_host", sa.String(), nullable=False, server_default=""),
        sa.Column("local", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ok", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("context_trimmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cost", sa.Numeric(14, 6), nullable=True),
        sa.Column("cost_currency", sa.String(), nullable=True),
        # A nullable audit stamp, so the user purge (D52) clears it and keeps
        # the cost fact. Deleting an account must not delete last month's bill.
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_ai_usage_log_created_at", "ai_usage_log", ["created_at"])
    op.create_index("ix_ai_usage_log_task", "ai_usage_log", ["task"])
    op.create_index("ix_ai_usage_log_model", "ai_usage_log", ["model"])

    op.create_table(
        "ai_model_rates",
        sa.Column("model", sa.String(), primary_key=True),
        sa.Column("input_per_million", sa.Numeric(12, 4), nullable=False),
        sa.Column("output_per_million", sa.Numeric(12, 4), nullable=False),
        sa.Column("currency", sa.String(), nullable=False, server_default="USD"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.Column(
            "updated_by_user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    conn = op.get_bind()
    stored = dict(
        conn.execute(
            sa.text(
                "SELECT key, COALESCE(value, '') FROM app_settings "
                "WHERE key LIKE 'ai_mail_%' OR key LIKE 'ai_doc_%'"
            )
        ).all()
    )

    for task, (url_key, model_key, key_key) in _OLD_KEYS.items():
        conn.execute(
            sa.text(
                "INSERT INTO ai_task_configs (task, base_url, model, api_key_enc) "
                "VALUES (:task, :base_url, :model, :api_key_enc)"
            ),
            {
                "task": task,
                "base_url": stored.get(url_key, ""),
                "model": stored.get(model_key, ""),
                # Ciphertext in, ciphertext out. Never decrypted here.
                "api_key_enc": stored.get(key_key, ""),
            },
        )

    # The fallback row. Empty, which means "ask the environment" — the same
    # thing an absent row would mean, but visible in the settings screen so an
    # admin can see there is a place to put a shared default.
    conn.execute(sa.text("INSERT INTO ai_task_configs (task) VALUES ('default')"))

    for task, model in (("collaboration_chat", "gemma3:12b"), ("embedding", "bge-m3")):
        conn.execute(
            sa.text(
                "INSERT INTO ai_task_configs (task, base_url, model) "
                "VALUES (:task, :base_url, :model)"
            ),
            {"task": task, "base_url": LOCAL_OLLAMA_BASE_URL, "model": model},
        )

    # Only now, once the values are safely in the new table.
    conn.execute(
        sa.text("DELETE FROM app_settings WHERE key LIKE 'ai_mail_%' OR key LIKE 'ai_doc_%'")
    )


def downgrade() -> None:
    # Put the two original capabilities back where they were, so a rollback
    # leaves a working provider rather than an unconfigured one. The other
    # three tasks have no old home; their rows simply cease to exist, which is
    # what "before this feature" means.
    conn = op.get_bind()
    rows = dict(
        (row[0], (row[1], row[2], row[3]))
        for row in conn.execute(
            sa.text("SELECT task, base_url, model, api_key_enc FROM ai_task_configs")
        ).all()
    )
    for task, (url_key, model_key, key_key) in _OLD_KEYS.items():
        base_url, model, api_key = rows.get(task, ("", "", ""))
        for key, value in ((url_key, base_url), (model_key, model), (key_key, api_key)):
            if not value:
                continue
            conn.execute(
                sa.text(
                    "INSERT INTO app_settings (key, value, updated_at) "
                    "VALUES (:key, :value, now()) "
                    "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
                ),
                {"key": key, "value": value},
            )

    op.drop_table("ai_model_rates")
    op.drop_index("ix_ai_usage_log_model", table_name="ai_usage_log")
    op.drop_index("ix_ai_usage_log_task", table_name="ai_usage_log")
    op.drop_index("ix_ai_usage_log_created_at", table_name="ai_usage_log")
    op.drop_table("ai_usage_log")
    op.drop_table("ai_task_configs")
