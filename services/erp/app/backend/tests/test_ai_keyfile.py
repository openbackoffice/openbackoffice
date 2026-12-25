"""AI-1b — the cloud key file follows arming (E1 = E5).

The database is the only source of the PPQ key. The ERP writes it into one file
on a host mount for the bot, the night jobs and the private-mode proxy, and ONLY
while `ai_cloud` is armed for this machine. These tests pin that contract; the
readers' side is `ai/tests/test_ai_catalog.py` (cloud_key) and
`ai/tests/test_repo_wiring.py` (the bot takes nothing from its secrets file).
"""
from __future__ import annotations

import stat

import pytest

from app.core import config
from app.core.instance import instance_hash_of
from app.core.secrets import encrypt_secret
from app.models.ai_config import AiTaskConfig
from app.services import ai_keyfile, instance_arming
from app.services.ai_provider import TASK_DEFAULT, TASK_EMBEDDING, TASK_MAIL_DRAFT

KEY = "sk-test-0123456789"
PPQ = "https://api.ppq.ai"


@pytest.fixture
def keys_dir(tmp_path, monkeypatch):
    d = tmp_path / "ai-keys"
    d.mkdir()
    monkeypatch.setattr(config.settings, "ai_keys_dir", str(d))
    monkeypatch.setattr(config.settings, "mail_ai_api_key", "")
    return d


def _rows(key: str = KEY, base_url: str = PPQ) -> dict:
    return {TASK_DEFAULT: AiTaskConfig(task=TASK_DEFAULT, base_url=base_url,
                                       api_key_enc=encrypt_secret(key))}


def _arm_elsewhere():
    h = instance_hash_of("fedcba9876543210fedcba9876543210")
    instance_arming.set_state({"channels_in_use": None, "channels": {
        k: {"instance_hash": h} for k in instance_arming.CHANNEL_KEYS}})


def test_armed_with_a_key_writes_one_600_line(keys_dir):
    status = ai_keyfile.sync_with(_rows())
    f = keys_dir / "ppq.env"
    assert status.state == "written"
    assert f.read_text() == f"PPQ_API_KEY={KEY}\n"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert not list(keys_dir.glob(".*.tmp"))


def test_unarmed_means_no_file_and_an_existing_one_goes(keys_dir):
    """The gate: a restored copy on other hardware gives its programs no key."""
    ai_keyfile.sync_with(_rows())
    assert (keys_dir / "ppq.env").exists()
    _arm_elsewhere()
    status = ai_keyfile.sync_with(_rows())
    assert status.state == "unarmed"
    assert not (keys_dir / "ppq.env").exists()


def test_only_the_cloud_channel_counts(keys_dir):
    h = instance_hash_of("0123456789abcdef0123456789abcdef")
    instance_arming.set_state({"channels_in_use": None, "channels": {
        k: {"instance_hash": h} for k in instance_arming.CHANNEL_KEYS if k != "ai_cloud"}})
    assert ai_keyfile.sync_with(_rows()).state == "unarmed"
    assert not (keys_dir / "ppq.env").exists()


def test_armed_without_a_key_removes_the_file(keys_dir):
    ai_keyfile.sync_with(_rows())
    status = ai_keyfile.sync_with({})
    assert status.state == "no_key"
    assert not (keys_dir / "ppq.env").exists()


def test_a_key_for_another_provider_never_lands_in_the_ppq_file(keys_dir):
    assert ai_keyfile.sync_with(_rows(base_url="https://api.example.com")).state == "no_key"
    assert not (keys_dir / "ppq.env").exists()


def test_a_key_from_the_environment_is_not_a_second_source(keys_dir, monkeypatch):
    monkeypatch.setattr(config.settings, "mail_ai_api_key", "env-key")
    monkeypatch.setattr(config.settings, "mail_ai_base_url", PPQ)
    assert ai_keyfile.sync_with({}).state == "no_key"


def test_a_task_row_key_counts_when_default_has_none(keys_dir):
    rows = {TASK_MAIL_DRAFT: AiTaskConfig(task=TASK_MAIL_DRAFT, base_url=PPQ,
                                          api_key_enc=encrypt_secret("sk-task")),
            TASK_EMBEDDING: AiTaskConfig(task=TASK_EMBEDDING, base_url="http://localhost:11434/v1")}
    assert ai_keyfile.sync_with(rows).state == "written"
    assert (keys_dir / "ppq.env").read_text() == "PPQ_API_KEY=sk-task\n"


def test_an_unchanged_key_is_not_rewritten(keys_dir):
    """Every rewrite restarts the proxy and the bot on the host."""
    ai_keyfile.sync_with(_rows())
    before = (keys_dir / "ppq.env").stat()
    ai_keyfile.sync_with(_rows())
    after = (keys_dir / "ppq.env").stat()
    assert (before.st_ino, before.st_mtime_ns) == (after.st_ino, after.st_mtime_ns)


def test_a_rotated_key_is_rewritten(keys_dir):
    ai_keyfile.sync_with(_rows())
    ai_keyfile.sync_with(_rows(key="sk-rotated"))
    assert (keys_dir / "ppq.env").read_text() == "PPQ_API_KEY=sk-rotated\n"


def test_without_the_mount_nothing_is_written_and_it_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "ai_keys_dir", str(tmp_path / "missing"))
    status = ai_keyfile.sync_with(_rows())
    assert status.state == "no_dir"
    assert not (tmp_path / "missing").exists()
