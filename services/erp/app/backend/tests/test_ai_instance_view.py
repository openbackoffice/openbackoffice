"""AI-1b — Settings → AI shows tier, measurement and cloud clearance.

The profile is the host's file, mounted read-only; the ERP reports it and never
writes it. The cloud part answers the question that matters for every AI caller
on the box: does the key file exist, i.e. is `ai_cloud` armed here AND is a key
stored? The key itself never leaves the backend.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from httpx import AsyncClient

from app.core import config
from app.core.instance import instance_hash_of
from app.core.secrets import encrypt_secret
from app.models.ai_config import AiTaskConfig
from app.services import ai_keyfile, instance_arming, model_catalog
from app.services.ai_provider import TASK_DEFAULT
from tests.conftest import auth_headers

URL = "/api/v1/settings/ai-instance"
KEY = "sk-not-in-a-reply-42"


@pytest.fixture
def ai_home(monkeypatch):
    home = Path(config.settings.ai_home)
    if not (home / "models.catalog.json").is_file():
        pytest.skip(f"{home} not mounted")
    return home


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    d = tmp_path / "ai-state"
    d.mkdir()
    monkeypatch.setattr(config.settings, "ai_state_dir", str(d))
    return d


def _profile(d: Path, tier: str = "M") -> None:
    (d / "profile.json").write_text(json.dumps({
        "tier": tier, "tier_proposed": tier, "tier_reasons": ["14.6 GB usable accelerator memory -> M"],
        "measured_at": "2026-09-27T10:00:00+00:00", "fingerprint": "485fbd51aaaaaaaa",
        "hardware": {"cpu_model": "Some CPU", "ram_gb": 29.3,
                     "accelerator": {"kind": "rocm", "name": "gfx1103", "mem_gb": 14.6}},
        "local": {"reachable": True},
        "benchmarks": {"gemma3:12b": {"gen_tps": 9.0}, "bge-m3-cpu": {"docs_per_s": 0.55}},
    }))


async def test_not_measured_reads_as_no_profile(client: AsyncClient, admin_user, ai_home, state_dir):
    r = await client.get(URL, headers=auth_headers(admin_user))
    assert r.status_code == 200
    body = r.json()
    assert body["catalog"] is True
    assert body["profile"] is None
    assert body["local_lanes"] == []


async def test_measured_shows_tier_and_the_lanes_it_implies(client: AsyncClient, admin_user,
                                                             ai_home, state_dir):
    _profile(state_dir)
    body = (await client.get(URL, headers=auth_headers(admin_user))).json()
    assert body["profile"]["tier"] == "M"
    assert body["profile"]["measured_at"].startswith("2026-09-27")
    assert body["profile"]["accelerator"] == "rocm gfx1103"
    lanes = {x["lane"]: x for x in body["local_lanes"]}
    assert lanes["chat.local"]["model"] == "gemma3:12b"
    assert lanes["chat.local"]["gen_tps"] == 9.0
    assert lanes["embed.local"]["placement"] == "cpu"
    assert lanes["embed.local"]["docs_per_s"] == 0.55
    assert not list(state_dir.glob("*.tmp"))
    assert json.loads((state_dir / "profile.json").read_text())["tier"] == "M"


async def test_cloud_clearance_without_ever_showing_the_key(client: AsyncClient, admin_user, ai_home,
                                                            state_dir, fixture_session, monkeypatch):
    fixture_session.add(AiTaskConfig(task=TASK_DEFAULT, base_url="https://api.ppq.ai",
                                     api_key_enc=encrypt_secret(KEY)))
    await fixture_session.commit()
    try:
        monkeypatch.setattr(ai_keyfile, "_last", ai_keyfile.KeyFileStatus("written"))
        r = await client.get(URL, headers=auth_headers(admin_user))
        assert KEY not in r.text
        body = r.json()
        assert (body["cloud_key_set"], body["cloud_armed"], body["key_file"]) == (True, True, "written")

        h = instance_hash_of("fedcba9876543210fedcba9876543210")
        instance_arming.set_state({"channels_in_use": None, "channels": {
            k: {"instance_hash": h} for k in instance_arming.CHANNEL_KEYS}})
        body = (await client.get(URL, headers=auth_headers(admin_user))).json()
        assert (body["cloud_armed"], body["local_armed"]) == (False, False)
    finally:
        row = await fixture_session.get(AiTaskConfig, TASK_DEFAULT)
        await fixture_session.delete(row)
        await fixture_session.commit()


async def test_admin_only(client: AsyncClient, fern42_user, ai_home, state_dir):
    r = await client.get(URL, headers=auth_headers(fern42_user))
    assert r.status_code == 403


async def test_without_a_catalog_it_says_so(client: AsyncClient, admin_user, state_dir,
                                             tmp_path, monkeypatch):
    monkeypatch.setattr(config.settings, "ai_home", str(tmp_path / "nothing"))
    monkeypatch.setattr(model_catalog, "_module", None)
    try:
        body = (await client.get(URL, headers=auth_headers(admin_user))).json()
    finally:
        model_catalog._module = None
    assert body["catalog"] is False
