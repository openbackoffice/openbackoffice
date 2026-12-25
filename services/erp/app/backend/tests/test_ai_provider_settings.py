"""Per-task AI routing (extra round after Session 22, D140–D143).

Grew out of the Session 20 file, which tested two fixed capabilities. The
load-bearing assertions are unchanged and must stay that way: a key never comes
back from its own endpoint, and its ciphertext never appears in the generic
settings list that any module-holding user may read.

What is new is the chain and its one exception. `embedding` must NOT inherit
the chat default — that is the single asymmetry in the design, it is invisible
at a glance, and it is the kind of thing a later session would "tidy up" into
uniformity without a test standing in the way.
"""
import pytest
from httpx import AsyncClient

from app.core.config import settings as app_config
from app.core.secrets import encrypt_secret
from app.models.ai_config import AiTaskConfig
from app.services.ai_provider import (
    TASK_BOT_ANSWER,
    TASK_BOT_ANSWER_CLOUD,
    TASK_BOT_DISTILL,
    TASK_BOT_DRAFT,
    TASK_BOT_PLAN,
    TASK_BOT_PLAN_CLOUD,
    TASK_BOT_DRAFT_CLOUD,
    LOCAL_OLLAMA_BASE_URL,
    TASK_COLLABORATION_CHAT,
    TASK_CONTENT_DRAFT,
    TASK_CONTENT_TRANSLATE,
    TASK_MEETING_MINUTES,
    TASK_MEETING_MINUTES_PRIVATE,
    TASK_INTERVIEW_ARTICLE,
    TASK_INTERVIEW_ARTICLE_PRIVATE,
    TASK_DEFAULT,
    TASK_EMBEDDING,
    TASK_KEYS,
    TASK_MAIL_DRAFT,
    TASK_OCR,
    get_task,
    is_local_endpoint,
    resolve_from,
)
from tests.conftest import auth_headers, create_user_via_api


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _reset(client: AsyncClient, headers: dict) -> None:
    """Clear every stored value so tests do not inherit each other's provider.

    ⚠️ **Derived from `TASK_KEYS` rather than written out**, unlike the census
    in `test_every_task_is_listed_with_its_presets` — and the difference between
    the two is deliberate. The census is a decision and has to be re-made by
    hand when a task appears. This is cleanup, and a cleanup list that silently
    misses the newest task leaves one row of somebody else's configuration
    standing for the rest of the run.
    """
    for task in TASK_KEYS:
        r = await client.put(
            f"/api/v1/settings/ai-provider/{task}",
            headers=headers,
            json={"base_url": "", "model": "", "api_key": "", "max_input_tokens": 0},
        )
        assert r.status_code == 200, r.text


def _task(body: dict, key: str) -> dict:
    return next(t for t in body["tasks"] if t["task"] == key)


# ── The endpoint ─────────────────────────────────────────────────────────────

async def test_reading_the_provider_is_admin_only(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(client, admin_headers, umber.id, "ai_plain@example.com")
    headers = await _login_headers(client, "ai_plain@example.com", "TestPass123")
    assert (await client.get("/api/v1/settings/ai-provider", headers=headers)).status_code == 403
    assert (await client.get("/api/v1/settings/ai-provider", headers=admin_headers)).status_code == 200


async def test_every_task_is_listed_with_its_presets(client: AsyncClient, admin_user):
    """A census of the registry, and the hardcoded set is the point of it.

    ⚠️ **This went red for BLOG-2 and that is the gate working**, not a chore.
    Adding `content_draft` to `TASKS` changes what an admin is asked to route
    and adds a line to the cost panel; writing the expected set out by hand is
    what makes that a deliberate change rather than one that appears in a
    screen nobody was told about. The frontend carried the same fact as a
    sentence — "It now holds five tasks" — and that one did NOT go red when the
    sixth arrived. It just quietly became false.
    """
    headers = auth_headers(admin_user)
    body = (await client.get("/api/v1/settings/ai-provider", headers=headers)).json()
    assert {t["task"] for t in body["tasks"]} == {
        TASK_DEFAULT, TASK_MAIL_DRAFT, TASK_OCR, TASK_COLLABORATION_CHAT, TASK_EMBEDDING,
        TASK_CONTENT_DRAFT,
        TASK_CONTENT_TRANSLATE,
        TASK_MEETING_MINUTES,
        TASK_MEETING_MINUTES_PRIVATE,
        # INTERVIEW-1: the article from a transcript does not fit the 12k of
        # `content_draft` (step 0), and a sensitive recording needs its own
        # private lane that inherits nothing.
        TASK_INTERVIEW_ARTICLE,
        TASK_INTERVIEW_ARTICLE_PRIVATE,
        # BOT-1b (D199): the messenger assistant, one row per stage of its route,
        # so the cost panel can say what planning, condensing and answering cost.
        TASK_BOT_PLAN, TASK_BOT_DISTILL, TASK_BOT_ANSWER, TASK_BOT_ANSWER_CLOUD,
        # BOT-1c (D200): a voice message to a CRM draft, local only, its own row.
        TASK_BOT_DRAFT,
        # BOT-1e (blueprint E105): planning in the cloud while cloud AI is armed;
        # its own row so the cost panel shows what planning there costs.
        TASK_BOT_PLAN_CLOUD,
        # BOT-1f: the CRM draft in the cloud while cloud AI is armed (text only).
        TASK_BOT_DRAFT_CLOUD,
    }
    assert _task(body, TASK_INTERVIEW_ARTICLE)["inherits_default"] is True
    assert _task(body, TASK_INTERVIEW_ARTICLE_PRIVATE)["inherits_default"] is False
    # XE-2 took `x_reply` out of the registry; 2026-12-16 took the whole X
    # search out, `x_relevance` with it. Neither may come back unnoticed.
    assert not {"x_reply", "x_relevance"} & {t["task"] for t in body["tasks"]}
    # The asymmetry is part of the payload, so the screen can explain it.
    assert _task(body, TASK_EMBEDDING)["inherits_default"] is False
    assert _task(body, TASK_MAIL_DRAFT)["inherits_default"] is True
    # ⚠️ Article drafting inherits, and that is what makes it usable on day one:
    # it has no row of its own until somebody saves one, so it runs on whatever
    # `default` (or the environment) already points at.
    assert _task(body, TASK_CONTENT_DRAFT)["inherits_default"] is True
    assert _task(body, TASK_CONTENT_DRAFT)["kind"] == "chat"
    # MK-6. Its own row rather than borrowing `content_draft`, because the two
    # calls want different answers: drafting invents an article, translating
    # must NOT invent. Separate keys also keep the cost panel readable -- shared,
    # "what did the articles cost" and "what did the German copies cost" would
    # be one number answering neither.
    assert _task(body, TASK_CONTENT_TRANSLATE)["inherits_default"] is True
    assert _task(body, TASK_CONTENT_TRANSLATE)["kind"] == "chat"
    assert {p["key"] for p in body["presets"]} == {"ppq", "ollama_local"}


async def test_key_is_stored_encrypted_and_never_returned(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    await _reset(client, headers)

    r = await client.put(f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers, json={
        "base_url": "https://api.ppq.ai",
        "model": "claude-sonnet-5",
        "api_key": "sk-secret-value-123",
    })
    assert r.status_code == 200, r.text
    assert _task(r.json(), TASK_MAIL_DRAFT)["key_set"] is True
    assert _task(r.json(), TASK_MAIL_DRAFT)["key_from_settings"] is True
    assert "sk-secret-value-123" not in r.text

    fresh = await client.get("/api/v1/settings/ai-provider", headers=headers)
    assert "sk-secret-value-123" not in fresh.text
    assert _task(fresh.json(), TASK_MAIL_DRAFT)["model"] == "claude-sonnet-5"
    assert _task(fresh.json(), TASK_MAIL_DRAFT)["preset_key"] == "ppq"

    listed = await client.get("/api/v1/settings", headers=headers)
    assert "sk-secret-value-123" not in listed.text
    await _reset(client, headers)


async def test_generic_setting_writer_refuses_a_credential_key(client: AsyncClient, admin_user):
    """Otherwise a secret would land as plaintext in a row everyone can read.

    The AI keys have their own table now, but the `_enc` suffix rule still
    guards the generic writer for the next secret someone stores there.
    """
    headers = auth_headers(admin_user)
    r = await client.put(
        "/api/v1/settings/some_credential_enc", headers=headers, json={"value": "sk-plain"}
    )
    assert r.status_code == 400


async def test_unknown_task_is_refused(client: AsyncClient, admin_user):
    """422 rather than silently creating a route nothing reads (Session 16's rule)."""
    headers = auth_headers(admin_user)
    r = await client.put(
        "/api/v1/settings/ai-provider/summarise_everything", headers=headers, json={"model": "x"}
    )
    assert r.status_code == 422


async def test_clearing_the_key_falls_back_to_the_environment(
    client: AsyncClient, admin_user, monkeypatch
):
    headers = auth_headers(admin_user)
    await _reset(client, headers)
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")

    stored = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers,
        json={"api_key": "settings-key"},
    )
    assert _task(stored.json(), TASK_MAIL_DRAFT)["key_from_settings"] is True

    cleared = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers, json={"api_key": ""},
    )
    assert _task(cleared.json(), TASK_MAIL_DRAFT)["key_set"] is True          # .env still has one
    assert _task(cleared.json(), TASK_MAIL_DRAFT)["key_from_settings"] is False
    await _reset(client, headers)


async def test_omitting_a_field_keeps_it(client: AsyncClient, admin_user):
    """"The form sent an empty string" and "the user did not touch it" differ."""
    headers = auth_headers(admin_user)
    await _reset(client, headers)
    await client.put(f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers, json={
        "api_key": "keep-me", "model": "model-a",
    })
    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers, json={"model": "model-b"},
    )
    assert _task(r.json(), TASK_MAIL_DRAFT)["model"] == "model-b"
    assert _task(r.json(), TASK_MAIL_DRAFT)["key_from_settings"] is True
    await _reset(client, headers)


async def test_max_input_tokens_stores_and_resets(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    await _reset(client, headers)
    built_in = get_task(TASK_MAIL_DRAFT).default_max_input_tokens

    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers,
        json={"max_input_tokens": 3_000},
    )
    assert _task(r.json(), TASK_MAIL_DRAFT)["max_input_tokens"] == 3_000

    # 0 is the numeric equivalent of clearing a text field.
    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_MAIL_DRAFT}", headers=headers,
        json={"max_input_tokens": 0},
    )
    assert _task(r.json(), TASK_MAIL_DRAFT)["max_input_tokens"] == built_in
    await _reset(client, headers)


async def test_model_list_degrades_instead_of_failing(client: AsyncClient, admin_user):
    """An admin must be able to configure a provider that is down right now."""
    headers = auth_headers(admin_user)
    r = await client.get(
        "/api/v1/settings/ai-provider/models",
        headers=headers,
        params={"base_url": "http://127.0.0.1:9/v1"},   # discard port, always refused
    )
    assert r.status_code == 200
    assert r.json()["available"] is False
    assert r.json()["detail"]


# ── The resolver itself, without HTTP ────────────────────────────────────────

def _row(task: str, **kwargs) -> AiTaskConfig:
    return AiTaskConfig(task=task, **kwargs)


def test_stored_values_shadow_the_environment(monkeypatch):
    monkeypatch.setattr(app_config, "mail_ai_base_url", "https://env.example")
    monkeypatch.setattr(app_config, "mail_ai_model", "env-model")
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")

    empty = resolve_from(TASK_MAIL_DRAFT, {})
    assert (empty.base_url, empty.model, empty.api_key) == (
        "https://env.example", "env-model", "env-key",
    )
    assert empty.key_from_settings is False

    rows = {TASK_MAIL_DRAFT: _row(
        TASK_MAIL_DRAFT,
        base_url="https://stored.example",
        model="stored-model",
        api_key_enc=encrypt_secret("stored-key"),
    )}
    stored = resolve_from(TASK_MAIL_DRAFT, rows)
    assert (stored.base_url, stored.model, stored.api_key) == (
        "https://stored.example", "stored-model", "stored-key",
    )
    assert stored.key_from_settings is True


def test_the_chain_is_task_then_default_then_env(monkeypatch):
    """Field by field, not row by row: a task may set only its model."""
    monkeypatch.setattr(app_config, "mail_ai_base_url", "https://env.example")
    monkeypatch.setattr(app_config, "mail_ai_model", "env-model")
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")

    rows = {
        TASK_DEFAULT: _row(
            TASK_DEFAULT, base_url="https://shared.example", api_key_enc=encrypt_secret("shared-key")
        ),
        TASK_COLLABORATION_CHAT: _row(TASK_COLLABORATION_CHAT, model="gemma3:12b"),
    }
    resolved = resolve_from(TASK_COLLABORATION_CHAT, rows)
    assert resolved.model == "gemma3:12b"           # from the task
    assert resolved.base_url == "https://shared.example"  # from default
    assert resolved.api_key == "shared-key"          # from default
    assert resolved.sources == {
        "base_url": "default", "model": "task", "api_key": "default",
    }

    # Nothing anywhere but the environment.
    bare = resolve_from(TASK_COLLABORATION_CHAT, {})
    assert (bare.base_url, bare.model, bare.api_key) == (
        "https://env.example", "env-model", "env-key",
    )


def test_embedding_never_falls_back_to_the_chat_default(monkeypatch):
    """D140's one asymmetry, and the reason it exists.

    `default` points at a chat model on /chat/completions. An embedding call
    goes to /embeddings and needs a model that returns vectors, so inheriting
    would turn "not configured" into a provider-side type error. Uniformity
    here would be a bug, not a tidy-up.
    """
    monkeypatch.setattr(app_config, "mail_ai_base_url", "https://env.example")
    monkeypatch.setattr(app_config, "mail_ai_model", "env-chat-model")
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")

    rows = {TASK_DEFAULT: _row(
        TASK_DEFAULT,
        base_url="https://cloud.example",
        model="claude-sonnet-5",
        api_key_enc=encrypt_secret("cloud-key"),
    )}
    resolved = resolve_from(TASK_EMBEDDING, rows)
    assert resolved.model == ""
    assert resolved.base_url == ""
    assert resolved.api_key == ""
    assert resolved.configured is False

    # Every OTHER task does inherit it — same rows, different answer.
    assert resolve_from(TASK_MAIL_DRAFT, rows).model == "claude-sonnet-5"


def test_ocr_falls_back_to_the_drafting_environment(monkeypatch):
    """Session 15's relationship, preserved: one PPQ account serves both."""
    monkeypatch.setattr(app_config, "doc_ai_base_url", "")
    monkeypatch.setattr(app_config, "doc_ai_model", "")
    monkeypatch.setattr(app_config, "doc_ai_api_key", "")
    monkeypatch.setattr(app_config, "mail_ai_base_url", "https://env.example")
    monkeypatch.setattr(app_config, "mail_ai_model", "env-model")
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")

    doc = resolve_from(TASK_OCR, {})
    assert doc.api_key == "env-key"
    assert doc.model == "env-model"

    rows = {TASK_OCR: _row(TASK_OCR, model="vision-model")}
    assert resolve_from(TASK_OCR, rows).model == "vision-model"


def test_unreadable_ciphertext_counts_as_absent(monkeypatch):
    """SECRET_KEY rotation must degrade to "not configured", not to a stack trace."""
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")
    rows = {TASK_MAIL_DRAFT: _row(TASK_MAIL_DRAFT, api_key_enc="not-valid-fernet-ciphertext")}
    resolved = resolve_from(TASK_MAIL_DRAFT, rows)
    assert resolved.api_key == "env-key"
    assert resolved.key_from_settings is False


# ── Local endpoints ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("url,expected", [
    (LOCAL_OLLAMA_BASE_URL, True),
    ("http://localhost:11434/v1", True),
    ("http://127.0.0.1:11434/v1", True),
    ("http://10.0.0.4:11434/v1", True),
    ("http://modelbox.lan:11434/v1", True),
    ("https://api.ppq.ai", False),
    ("https://api.openai.com/v1", False),
    ("", False),
])
def test_local_endpoints_are_recognised_from_the_address(url, expected):
    assert is_local_endpoint(url) is expected


def test_a_local_endpoint_is_configured_without_a_key(monkeypatch):
    """`configured` had to stop meaning "a key is set".

    Ollama has no billing relationship and therefore no key. Under the old rule
    the free option would have reported itself broken, which is backwards.
    """
    monkeypatch.setattr(app_config, "mail_ai_api_key", "")
    monkeypatch.setattr(app_config, "mail_ai_base_url", "")
    monkeypatch.setattr(app_config, "mail_ai_model", "")

    local = resolve_from(TASK_COLLABORATION_CHAT, {
        TASK_COLLABORATION_CHAT: _row(
            TASK_COLLABORATION_CHAT, base_url=LOCAL_OLLAMA_BASE_URL, model="gemma3:12b"
        )
    })
    assert local.configured is True
    assert local.local is True

    cloud = resolve_from(TASK_COLLABORATION_CHAT, {
        TASK_COLLABORATION_CHAT: _row(
            TASK_COLLABORATION_CHAT, base_url="https://api.ppq.ai", model="claude-sonnet-5"
        )
    })
    assert cloud.configured is False
    assert "not on the local network" in cloud.status_detail


# ── A stored key this installation cannot open (2026-12-16) ──────────────────
#
# Measured on production: the rows for `ocr` and `mail_draft` carried a
# ciphertext written under an earlier application secret, `default`'s key could
# be opened, and so every document scan quietly ran on `default`'s key. The
# only trace was ten identical lines in 48 hours of log, naming no task, while
# Settings -> AI showed "Key stored". The fallback itself is the design (a
# drafting screen must not die because a key needs re-entering); being unable
# to SEE it was the defect.

_BROKEN_CIPHERTEXT = "gAAAAABnot-a-key-this-server-can-open"


def test_an_unopenable_key_falls_through_and_says_which_row(monkeypatch):
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")

    rows = {TASK_MAIL_DRAFT: _row(TASK_MAIL_DRAFT, api_key_enc=_BROKEN_CIPHERTEXT)}
    resolved = resolve_from(TASK_MAIL_DRAFT, rows)

    # The call still works, on the next key in the chain …
    assert resolved.api_key == "env-key"
    assert resolved.key_from_settings is False
    # … and the screen can tell that one is being ignored, and whose.
    assert resolved.stored_key_unreadable is True
    assert resolved.unreadable_key_rows == ("task",)


def test_an_unopenable_task_key_falls_through_to_default(monkeypatch):
    monkeypatch.setattr(app_config, "mail_ai_api_key", "")

    rows = {
        TASK_MAIL_DRAFT: _row(TASK_MAIL_DRAFT, api_key_enc=_BROKEN_CIPHERTEXT),
        TASK_DEFAULT: _row(TASK_DEFAULT, api_key_enc=encrypt_secret("shared-key")),
    }
    resolved = resolve_from(TASK_MAIL_DRAFT, rows)

    assert resolved.api_key == "shared-key"
    assert resolved.sources["api_key"] == "default"
    assert resolved.unreadable_key_rows == ("task",)


def test_a_readable_key_reports_nothing_to_repair():
    rows = {TASK_MAIL_DRAFT: _row(TASK_MAIL_DRAFT, api_key_enc=encrypt_secret("fine"))}
    resolved = resolve_from(TASK_MAIL_DRAFT, rows)
    assert resolved.api_key == "fine"
    assert resolved.stored_key_unreadable is False
    assert resolved.unreadable_key_rows == ()


def test_an_empty_row_is_not_reported_as_unreadable():
    """"Nothing stored" and "stored but unopenable" were the same answer once."""
    resolved = resolve_from(TASK_MAIL_DRAFT, {TASK_MAIL_DRAFT: _row(TASK_MAIL_DRAFT)})
    assert resolved.unreadable_key_rows == ()


async def test_the_settings_screen_names_the_unreadable_key(
    client: AsyncClient, admin_user, session_factory
):
    """What the admin actually sees: the task carrying the broken row, only it."""
    headers = auth_headers(admin_user)
    await _reset(client, headers)

    r = await client.put(
        f"/api/v1/settings/ai-provider/{TASK_OCR}",
        json={"api_key": "sk-readable-for-now"},
        headers=headers,
    )
    assert r.status_code == 200, r.text

    # Break the stored ciphertext the way a secret rotation does.
    from sqlmodel import select

    async with session_factory() as s:
        row = (await s.exec(select(AiTaskConfig).where(AiTaskConfig.task == TASK_OCR))).one()
        row.api_key_enc = _BROKEN_CIPHERTEXT
        s.add(row)
        await s.commit()

    r = await client.get("/api/v1/settings/ai-provider", headers=headers)
    assert r.status_code == 200, r.text
    by_task = {t["task"]: t for t in r.json()["tasks"]}
    assert by_task[TASK_OCR]["stored_key_unreadable"] is True
    assert by_task[TASK_OCR]["key_from_settings"] is False
    # Only the row that holds it, not every task that inherits from Default.
    assert [k for k, t in by_task.items() if t["stored_key_unreadable"]] == [TASK_OCR]
