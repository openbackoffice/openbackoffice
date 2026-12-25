"""AI-1a — an unconfigured task takes its model from the shared catalog.

Until 2026-09-26 `core/config.py` carried `claude-sonnet-5`, and on the first
instance every cloud task ran on it: no task row and no `.env` named a model.
The catalog (`ai/models.catalog.json`, mounted at `settings.ai_home`) now
answers that question, and these tests hold three properties:

1. Anything explicitly configured still wins over the catalog.
2. The catalog's answer is visible as its own source, `catalog`.
3. No catalog means no model and NO call — never a remembered id.
"""
import json
from pathlib import Path

import pytest

from app.core.config import settings as app_config
from app.core.secrets import encrypt_secret
from app.models.ai_config import AiTaskConfig
from app.services import ai_client, model_catalog
from app.services.ai_provider import (
    PRESETS,
    TASK_DEFAULT,
    TASK_MAIL_DRAFT,
    TASK_OCR,
    resolve_from,
    suggested_models,
)


@pytest.fixture
def lanes() -> dict:
    catalog = Path(app_config.ai_home) / "models.catalog.json"
    if not catalog.is_file():
        pytest.skip(f"{catalog} not mounted")
    return json.loads(catalog.read_text())["lanes"]


@pytest.fixture
def no_env_model(monkeypatch):
    monkeypatch.setattr(app_config, "mail_ai_base_url", "https://cloud.example")
    monkeypatch.setattr(app_config, "mail_ai_model", "")
    monkeypatch.setattr(app_config, "mail_ai_api_key", "env-key")
    monkeypatch.setattr(app_config, "doc_ai_base_url", "")
    monkeypatch.setattr(app_config, "doc_ai_model", "")
    monkeypatch.setattr(app_config, "doc_ai_api_key", "")


@pytest.fixture
def missing_catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(app_config, "ai_home", str(tmp_path))
    monkeypatch.setattr(model_catalog, "_module", None)
    yield
    model_catalog._module = None


def test_an_unconfigured_chat_task_takes_the_catalog_lane(no_env_model, lanes):
    resolved = resolve_from(TASK_MAIL_DRAFT, {})
    assert resolved.model == lanes["chat.cloud.default"]
    assert resolved.sources["model"] == "catalog"
    assert resolved.configured is True


def test_ocr_takes_the_vision_lane(no_env_model, lanes):
    resolved = resolve_from(TASK_OCR, {})
    assert resolved.model == lanes["vision.cloud"]
    assert resolved.sources["model"] == "catalog"


def test_env_and_rows_still_win_over_the_catalog(no_env_model, lanes, monkeypatch):
    monkeypatch.setattr(app_config, "mail_ai_model", "env-model")
    assert resolve_from(TASK_MAIL_DRAFT, {}).sources["model"] == "env"
    rows = {TASK_DEFAULT: AiTaskConfig(task=TASK_DEFAULT, model="row-model",
                                       api_key_enc=encrypt_secret("k"))}
    resolved = resolve_from(TASK_MAIL_DRAFT, rows)
    assert (resolved.model, resolved.sources["model"]) == ("row-model", "default")


def test_the_first_instance_shape_resolves_to_the_catalog(no_env_model, lanes):
    """the bot on 2026-09-26: `default` holds only the key, every model is empty."""
    rows = {
        TASK_DEFAULT: AiTaskConfig(task=TASK_DEFAULT, api_key_enc=encrypt_secret("k")),
        TASK_MAIL_DRAFT: AiTaskConfig(task=TASK_MAIL_DRAFT, api_key_enc=encrypt_secret("k")),
    }
    resolved = resolve_from(TASK_MAIL_DRAFT, rows)
    assert resolved.model == lanes["chat.cloud.default"]
    assert resolved.api_key == "k"


async def test_without_a_catalog_there_is_no_model_and_no_call(no_env_model, missing_catalog, monkeypatch):
    resolved = resolve_from(TASK_MAIL_DRAFT, {})
    assert resolved.model == ""
    assert resolved.configured is False

    async def _must_not_post(*a, **kw):
        raise AssertionError("an HTTP request was made without a model")

    monkeypatch.setattr(ai_client, "_post", _must_not_post)
    with pytest.raises(ai_client.AiNotConfigured):
        await ai_client.call_chat([{"role": "user", "content": "hi"}], resolved)


def test_preset_suggestions_come_from_the_catalog(lanes):
    ppq = next(p for p in PRESETS if p.key == "ppq")
    ollama = next(p for p in PRESETS if p.key == "ollama_local")
    assert lanes["chat.cloud.default"] in suggested_models(ppq)
    assert lanes["chat.local"]["M"] in suggested_models(ollama)
    assert not set(suggested_models(ppq)) & set(suggested_models(ollama))


def test_preset_suggestions_are_empty_not_invented_without_a_catalog(missing_catalog):
    assert suggested_models(PRESETS[0]) == []
