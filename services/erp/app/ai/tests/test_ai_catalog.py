"""The catalog, the profile and the probe — portable tests, standard library + pytest.

Run from the repository root:
    python -m pytest ai/tests -q
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

AI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI))
import ai_catalog  # noqa: E402

PROBE = AI / "ai-hwprobe.py"


@pytest.fixture(scope="module")
def catalog() -> dict:
    return ai_catalog.load_catalog(AI / "models.catalog.json")


def _hw(kind="rocm", mem=14.6, ram=29.3, cpu="Some CPU 8C", logical=16) -> dict:
    return {"cpu_model": cpu, "cpu_logical": logical, "cpu_cores": 8, "ram_gb": ram,
            "accelerator": {"kind": kind, "name": "gfx0000" if kind != "none" else "", "mem_gb": mem},
            "disk_free_gb": 700.0}


# ── Catalog ──────────────────────────────────────────────────────────────────

def test_the_shipped_catalog_is_valid(catalog):
    assert ai_catalog.validate(catalog) == []


def test_validate_names_a_lane_that_points_nowhere(catalog):
    broken = copy.deepcopy(catalog)
    broken["lanes"]["chat.cloud.deep"] = "claude-opus-5"
    assert any("claude-opus-5" in e for e in ai_catalog.validate(broken))


def test_validate_refuses_a_cloud_model_in_a_local_lane(catalog):
    # A local lane that resolves to a billed endpoint would turn "local only"
    # into a silent cloud call.
    broken = copy.deepcopy(catalog)
    broken["lanes"]["chat.local"]["S"] = "anthropic/claude-sonnet-5"
    assert any("wrong kind of provider" in e for e in ai_catalog.validate(broken))


def test_every_local_lane_has_a_model_per_tier(catalog):
    for name, target in catalog["lanes"].items():
        if ai_catalog.is_local_lane(name):
            assert set(target) == set(catalog["tiers"]["order"]), name


def test_every_local_model_says_where_it_runs(catalog):
    broken = copy.deepcopy(catalog)
    del broken["models"]["gemma3:12b"]["placement"]
    assert any("gemma3:12b has placement None" in e for e in ai_catalog.validate(broken))
    broken = copy.deepcopy(catalog)
    broken["models"]["anthropic/claude-sonnet-5"]["placement"] = "gpu"
    assert any("cloud model anthropic/claude-sonnet-5 has a placement" in e for e in ai_catalog.validate(broken))


def test_the_embedding_lane_stays_off_the_accelerator(catalog):
    # Decided in AI-1b: the ERP embeds over /v1/embeddings, which cannot ask
    # for the CPU, so the model itself has to be the CPU variant on every tier.
    for tier in catalog["tiers"]["order"]:
        assert ai_catalog.placement(catalog["lanes"]["embed.local"][tier], catalog) == "cpu"


def test_a_decide_lane_has_to_say_what_it_returns(catalog):
    ok = copy.deepcopy(catalog)
    ok["models"]["gemma3:4b"]["tasks"].append("decide")
    ok["lanes"]["decide.test.local"] = {"S": "gemma3:4b", "M": "gemma3:4b", "L": "gemma3:4b"}
    ok["decide"]["lanes"]["decide.test.local"] = "yesno"
    assert ai_catalog.validate(ok) == []
    assert ai_catalog.decision_output("decide.test.local", ok) == "yesno"
    undeclared = copy.deepcopy(ok)
    del undeclared["decide"]["lanes"]["decide.test.local"]
    assert any("does not say what it returns" in e for e in ai_catalog.validate(undeclared))
    prose = copy.deepcopy(ok)
    prose["decide"]["lanes"]["decide.test.local"] = "text"
    assert any("returns 'text'" in e for e in ai_catalog.validate(prose))


def test_decide_ships_empty_and_as_a_layer(catalog):
    # the operator 2026-09-28: the lane TYPE now, the first lane after SEC-PI-0.
    assert catalog["decide"]["lanes"] == {}
    assert "never a security boundary" in catalog["decide"]["about"]


def test_a_missing_catalog_is_an_error_not_a_guess(tmp_path):
    with pytest.raises(ai_catalog.CatalogError, match="not found"):
        ai_catalog.load_catalog(tmp_path / "nope.json")


# ── Lanes ────────────────────────────────────────────────────────────────────

def test_a_cloud_lane_needs_no_profile(catalog):
    assert ai_catalog.lane("chat.cloud.default", catalog, profile={}) == "anthropic/claude-sonnet-5"


def test_a_local_lane_follows_the_tier(catalog):
    assert ai_catalog.lane("chat.local", catalog, {"tier": "M"}) == "gemma3:12b"
    assert ai_catalog.lane("chat.local", catalog, {"tier": "S"}) == "gemma3:4b"


def test_a_local_lane_without_a_measured_tier_refuses(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("AI_PROFILE", str(tmp_path / "none.json"))
    with pytest.raises(ai_catalog.ProfileMissing):
        ai_catalog.lane("chat.local", catalog)


def test_cloud_key_comes_from_the_key_file_only(catalog, tmp_path, monkeypatch):
    monkeypatch.setenv("AI_KEY_DIR", str(tmp_path))
    monkeypatch.setenv("PPQ_API_KEY", "from-the-environment")  # must be ignored
    assert ai_catalog.cloud_key("ppq", catalog) == ""
    (tmp_path / "ppq.env").write_text("PPQ_API_KEY=sk-file\n")
    assert ai_catalog.cloud_key("ppq", catalog) == "sk-file"
    (tmp_path / "ppq.env").unlink()
    assert ai_catalog.cloud_key("ppq", catalog) == ""
    assert ai_catalog.cloud_key("ollama", catalog) == ""


def test_estimate_uses_the_catalog_rate_and_a_default(catalog):
    assert ai_catalog.estimate_usd("anthropic/claude-sonnet-5", 1_000_000, 0, catalog) == pytest.approx(2.11)
    assert ai_catalog.estimate_usd("no-such-model", 1_000_000, 0, catalog) == pytest.approx(3.5)


# ── Tier ─────────────────────────────────────────────────────────────────────

def test_tier_first_instance_shape_is_M(catalog):
    # Integrated GPU, 14.6 GB usable shared memory, gemma3:12b measured at 9.0.
    tier, _ = ai_catalog.propose_tier(_hw(), {"gemma3:12b": {"gen_tps": 9.0}}, catalog)
    assert tier == "M"


def test_tier_steps_down_when_the_measured_speed_is_too_low(catalog):
    tier, reasons = ai_catalog.propose_tier(_hw(), {"gemma3:12b": {"gen_tps": 3.0}}, catalog)
    assert tier == "S"
    assert any("3 tok/s" in r for r in reasons)


def test_tier_cpu_only_is_S(catalog):
    tier, _ = ai_catalog.propose_tier(_hw(kind="none", mem=0), {}, catalog)
    assert tier == "S"


def test_tier_large_card_is_L(catalog):
    tier, _ = ai_catalog.propose_tier(_hw(kind="cuda", mem=32), {"gemma3:12b": {"gen_tps": 40}}, catalog)
    assert tier == "L"


# ── Hardware ─────────────────────────────────────────────────────────────────

def test_fingerprint_ignores_free_disk_and_sees_ram():
    a = _hw()
    b = dict(a, disk_free_gb=1.0)
    c = dict(a, ram_gb=62.0)
    assert ai_catalog.fingerprint(a) == ai_catalog.fingerprint(b)
    assert ai_catalog.fingerprint(a) != ai_catalog.fingerprint(c)


def test_integrated_gpu_counts_shared_memory(tmp_path):
    # The first instance: 2 GB carve-out, 15.6 GB GTT. Counting only the
    # carve-out would put it in the smallest tier.
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc" / "cpuinfo").write_text("model name\t: Test CPU\ncpu cores\t: 8\n")
    (tmp_path / "proc" / "meminfo").write_text("MemTotal:       30720000 kB\n")
    (tmp_path / "dev").mkdir()
    (tmp_path / "dev" / "kfd").write_text("")
    dev = tmp_path / "sys" / "class" / "drm" / "card0" / "device"
    dev.mkdir(parents=True)
    (dev / "mem_info_vram_total").write_text("2147483648\n")
    (dev / "mem_info_gtt_total").write_text("15653187584\n")
    hw = ai_catalog.measure_hardware(sysfs_root=str(tmp_path))
    assert hw["cpu_model"] == "Test CPU"
    assert hw["accelerator"]["kind"] == "rocm"
    assert hw["accelerator"]["mem_gb"] == pytest.approx(14.6, abs=0.1)
    assert hw["accelerator"]["vram_gb"] == 2.0


# ── Audit ────────────────────────────────────────────────────────────────────

def _profile_file(tmp_path, hw, tier="M") -> Path:
    p = tmp_path / "profile.json"
    p.write_text(json.dumps({"tier": tier, "fingerprint": ai_catalog.fingerprint(hw),
                             "measured_at": "2026-09-26T00:00:00+00:00"}))
    return p


def _bad(lines):
    return [m for s, m, _ in lines if s == "BAD"]


def test_audit_green_when_everything_matches(tmp_path):
    hw = _hw()
    lines = ai_catalog.audit(AI / "models.catalog.json", _profile_file(tmp_path, hw), hw,
                             installed=["gemma3:12b", "bge-m3-cpu:latest"], loaded={})
    assert _bad(lines) == []


def test_audit_red_for_a_missing_lane_model(tmp_path):
    hw = _hw()
    lines = ai_catalog.audit(AI / "models.catalog.json", _profile_file(tmp_path, hw), hw,
                             installed=["bge-m3-cpu:latest"], loaded={})
    assert any("gemma3:12b is NOT installed" in m for m in _bad(lines))


def test_audit_hint_for_a_host_built_model_is_the_build_not_a_pull(tmp_path):
    # `ollama pull bge-m3-cpu` fails: the tag is built from a Modelfile.
    hw = _hw()
    lines = ai_catalog.audit(AI / "models.catalog.json", _profile_file(tmp_path, hw), hw,
                             installed=["gemma3:12b"], loaded={})
    hint = next(h for s, m, h in lines if s == "BAD" and "bge-m3-cpu" in m)
    assert "ollama create bge-m3-cpu -f deploy/ollama/bge-m3-cpu.Modelfile" in hint


def test_audit_red_when_the_hardware_changed(tmp_path):
    p = _profile_file(tmp_path, _hw())
    lines = ai_catalog.audit(AI / "models.catalog.json", p, _hw(ram=62.0),
                             installed=["gemma3:12b", "bge-m3-cpu"], loaded={})
    assert any("hardware differs" in m for m in _bad(lines))


def test_audit_red_when_a_cpu_model_sits_on_the_accelerator(tmp_path):
    # The 2026-09-27 crash: an embedding model on the GPU next to the chat model.
    hw = _hw()
    lines = ai_catalog.audit(AI / "models.catalog.json", _profile_file(tmp_path, hw), hw,
                             installed=["gemma3:12b", "bge-m3-cpu"],
                             loaded={"gemma3:12b": 12 * 1024 ** 3, "bge-m3-cpu:latest": 1024 ** 3})
    assert any("bge-m3-cpu:latest must run on the CPU" in m for m in _bad(lines))
    lines = ai_catalog.audit(AI / "models.catalog.json", _profile_file(tmp_path, hw), hw,
                             installed=["gemma3:12b", "bge-m3-cpu"],
                             loaded={"gemma3:12b": 12 * 1024 ** 3, "bge-m3-cpu:latest": 0})
    assert _bad(lines) == []


def test_audit_red_when_the_erp_embeds_with_another_model(tmp_path):
    hw = _hw()
    args = (AI / "models.catalog.json", _profile_file(tmp_path, hw), hw)
    kw = dict(installed=["gemma3:12b", "bge-m3-cpu"], loaded={})
    assert any("ERP embedding model is bge-m3" in m
               for m in _bad(ai_catalog.audit(*args, erp_embedding="bge-m3", **kw)))
    assert _bad(ai_catalog.audit(*args, erp_embedding="bge-m3-cpu:latest", **kw)) == []


def test_audit_red_without_a_profile(tmp_path):
    lines = ai_catalog.audit(AI / "models.catalog.json", tmp_path / "none.json", _hw(), installed=[])
    assert any("no hardware profile" in m for m in _bad(lines))


# ── Probe ────────────────────────────────────────────────────────────────────

def _run_probe(tmp_path, url, *args):
    env = dict(os.environ, AI_OLLAMA_URL=url, AI_PROFILE=str(tmp_path / "profile.json"))
    return subprocess.run([sys.executable, str(PROBE), *args], env=env,
                          capture_output=True, text=True, timeout=120)


def test_probe_without_a_model_server_reports_instead_of_crashing(tmp_path):
    r = _run_probe(tmp_path, "http://127.0.0.1:9")
    assert r.returncode == 0, r.stderr
    assert "no local model server" in r.stdout
    profile = json.loads((tmp_path / "profile.json").read_text())
    assert profile["local"] == {"reachable": False}
    assert profile["tier"] in ("S", "M", "L")


class _FakeOllama(BaseHTTPRequestHandler):
    """Two models installed, one loaded; records every request body."""
    loaded = {"gemma3:12b"}
    calls: list = []

    def log_message(self, *a):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self._send({"models": [{"name": "gemma3:12b", "details": {"family": "gemma3"}},
                                   {"name": "mistral:7b-instruct", "details": {"family": "llama"}}]})
        elif self.path == "/api/ps":
            self._send({"models": [{"name": n} for n in sorted(self.loaded)]})
        elif self.path == "/api/version":
            self._send({"version": "0.0.0-test"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).calls.append((self.path, body))
        model = body["model"]
        if "prompt" not in body:            # a reload request
            type(self).loaded.add(model)
            return self._send({"done": True})
        # Loading a second model pushes the first one out, like a full server.
        type(self).loaded = {model}
        if body.get("keep_alive") == 0:
            type(self).loaded = set()
        self._send({"prompt_eval_count": 600, "prompt_eval_duration": 2.5e9,
                    "eval_count": 128, "eval_duration": 14e9, "load_duration": 7e9})


def test_probe_unloads_what_it_loaded_and_reloads_what_it_pushed_out(tmp_path):
    _FakeOllama.loaded = {"gemma3:12b"}
    _FakeOllama.calls = []
    server = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        r = _run_probe(tmp_path, f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
    assert r.returncode == 0, r.stderr
    bench = {body["model"]: body for path, body in _FakeOllama.calls if "prompt" in body}
    # was loaded -> server default keep-alive; was not -> unloaded right after
    assert "keep_alive" not in bench["gemma3:12b"]
    assert bench["mistral:7b-instruct"]["keep_alive"] == 0
    # gemma3 got pushed out by the mistral run and must be back afterwards
    assert "gemma3:12b" in _FakeOllama.loaded
    profile = json.loads((tmp_path / "profile.json").read_text())
    assert profile["benchmarks"]["gemma3:12b"]["gen_tps"] == pytest.approx(9.1, abs=0.1)
    assert profile["local"]["installed"] == ["gemma3:12b", "mistral:7b-instruct"]


class _FakeEmbedOllama(_FakeOllama):
    """One CPU-pinned and one unpinned embedding model, nothing loaded."""

    def do_GET(self):
        if self.path == "/api/tags":
            self._send({"models": [{"name": "bge-m3-cpu:latest", "details": {"family": "bert"}},
                                   {"name": "bge-m3:latest", "details": {"family": "bert"}}]})
        else:
            super().do_GET()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).calls.append((self.path, body))
        self._send({"prompt_eval_count": 4800, "total_duration": 9e9, "load_duration": 1e9})


def test_probe_measures_a_cpu_model_on_the_cpu(tmp_path):
    _FakeEmbedOllama.loaded = set()
    _FakeEmbedOllama.calls = []
    server = HTTPServer(("127.0.0.1", 0), _FakeEmbedOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        r = _run_probe(tmp_path, f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
    assert r.returncode == 0, r.stderr
    sent = {body["model"]: body for _, body in _FakeEmbedOllama.calls}
    assert sent["bge-m3-cpu:latest"]["options"] == {"num_gpu": 0}
    assert "options" not in sent["bge-m3:latest"]
    profile = json.loads((tmp_path / "profile.json").read_text())
    assert profile["benchmarks"]["bge-m3-cpu"]["placement"] == "cpu"


def test_probe_proposes_but_keeps_a_changed_tier(tmp_path):
    (tmp_path / "profile.json").write_text(json.dumps({"tier": "L", "fingerprint": "x"}))
    r = _run_probe(tmp_path, "http://127.0.0.1:9", "--no-bench")
    assert r.returncode == 0, r.stderr
    profile = json.loads((tmp_path / "profile.json").read_text())
    if profile["tier_proposed"] != "L":
        assert profile["tier"] == "L"
        assert "KEPT L" in r.stdout
    r = _run_probe(tmp_path, "http://127.0.0.1:9", "--no-bench", "--accept")
    profile = json.loads((tmp_path / "profile.json").read_text())
    assert profile["tier"] == profile["tier_proposed"]
