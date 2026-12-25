#!/usr/bin/env python3
"""Measure this machine for the AI layer and write its hardware profile.

    python3 ai-hwprobe.py              measure hardware + benchmark every installed local model
    python3 ai-hwprobe.py --no-bench   hardware only (keeps earlier benchmarks if the hardware is unchanged)
    python3 ai-hwprobe.py --accept     take the proposed tier even if it differs from the current one
    python3 ai-hwprobe.py --dry-run    measure and print, write nothing
    python3 ai-hwprobe.py --models a,b benchmark only these

Idempotent, no reboot, no sudo, no downloads. The only side effect on the
machine is that benchmarking loads models into memory; every model that was
NOT loaded before is unloaded right after its run, and every model that WAS
loaded before and got pushed out is loaded again at the end. A model server
that is not running is a finding ("no local model"), not a crash.

A changed tier is PROPOSED, not applied: the profile keeps the current tier
until someone passes --accept. Changing the tier changes which local models
answer, and that is the operator's decision.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_catalog  # noqa: E402

BENCH_PROMPT = ("Summarise the following text in three sentences. "
                + "The quick brown fox jumps over the lazy dog. " * 60)
BENCH_MAX_TOKENS = 128
EMBED_BATCH = 8
# Slow hardware means more time, not an error: a CPU-only box loading a 12B
# model can take minutes. The cap only exists so a hung server ends the run.
REQUEST_TIMEOUT_S = 1800


def _post(url: str, body: dict, timeout: int = REQUEST_TIMEOUT_S) -> dict:
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _get(url: str, timeout: int = 10) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def _error_text(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        try:
            detail = exc.read().decode(errors="replace")[:200]
        except OSError:
            detail = ""
        return f"HTTP {exc.code} {detail}".strip()
    if isinstance(exc, TimeoutError) or "timed out" in str(exc):
        return f"timeout after {REQUEST_TIMEOUT_S}s"
    return f"{type(exc).__name__}: {exc}"


def model_kind(name: str, family: str, catalog: dict) -> str:
    base = name[:-len(":latest")] if name.endswith(":latest") else name
    tasks = ai_catalog.model_info(base, catalog).get("tasks") or []
    if tasks:
        return "embed" if tasks == ["embed"] else "chat"
    if family in ("bert", "nomic-bert") or "embed" in name or "bge" in name:
        return "embed"
    return "chat"


def bench_one(url: str, name: str, kind: str, was_loaded: bool, where: str = "") -> dict:
    """One model, measured the way it runs in operation.

    `where` is the catalog placement. A model that must stay off the
    accelerator is measured with the accelerator off (num_gpu 0): on
    2026-09-27 the probe measured bge-m3 on the GPU, a placement that must
    never happen in operation, and the number it wrote down was meaningless.
    """
    keep = {} if was_loaded else {"keep_alive": 0}
    opts = {"num_gpu": 0} if where == "cpu" else {}
    t0 = time.time()
    try:
        if kind == "embed":
            r = _post(f"{url}/api/embed",
                      {"model": name, "input": [BENCH_PROMPT] * EMBED_BATCH, **keep,
                       **({"options": opts} if opts else {})})
            work_s = max((r.get("total_duration", 0) - r.get("load_duration", 0)) / 1e9, 1e-6)
            return {"kind": "embed", "placement": where or "unknown",
                    "embed_tps": round(r.get("prompt_eval_count", 0) / work_s, 1),
                    "docs_per_s": round(EMBED_BATCH / work_s, 2),
                    "load_s": round(r.get("load_duration", 0) / 1e9, 1),
                    "wall_s": round(time.time() - t0, 1)}
        r = _post(f"{url}/api/generate",
                  {"model": name, "prompt": BENCH_PROMPT, "stream": False,
                   "options": {"num_predict": BENCH_MAX_TOKENS, "temperature": 0, **opts}, **keep})
        return {"kind": "chat", "placement": where or "unknown",
                "prompt_tps": round(r["prompt_eval_count"] / (r["prompt_eval_duration"] / 1e9), 1),
                "gen_tps": round(r["eval_count"] / (r["eval_duration"] / 1e9), 1),
                "load_s": round(r.get("load_duration", 0) / 1e9, 1),
                "wall_s": round(time.time() - t0, 1)}
    except Exception as exc:  # one model failing must not end the probe
        return {"kind": kind, "error": _error_text(exc), "wall_s": round(time.time() - t0, 1)}


def rewarm(url: str, name: str, kind: str, where: str = "") -> None:
    """Load a model that was resident before the probe pushed it out — where it was."""
    opts = {"options": {"num_gpu": 0}} if where == "cpu" else {}
    try:
        if kind == "embed":
            _post(f"{url}/api/embed", {"model": name, "input": "warm", **opts}, timeout=600)
        else:
            _post(f"{url}/api/generate", {"model": name, **opts}, timeout=600)
    except Exception as exc:
        print(f"  ! could not reload {name}: {_error_text(exc)}", file=sys.stderr)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--no-bench", action="store_true")
    ap.add_argument("--accept", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--models", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv)

    catalog = ai_catalog.load_catalog()
    out_path = Path(args.out) if args.out else ai_catalog.profile_path()
    previous = ai_catalog.load_profile(out_path)

    hw = ai_catalog.measure_hardware()
    fp = ai_catalog.fingerprint(hw)
    a = hw["accelerator"]
    print(f"cpu       {hw['cpu_model']} ({hw['cpu_logical']} threads)")
    print(f"ram       {hw['ram_gb']} GB")
    print(f"accel     {a['kind']} {a.get('name', '')} usable {a['mem_gb']} GB"
          + (f" (vram {a['vram_gb']}, gtt {a['gtt_gb']})" if "gtt_gb" in a else ""))
    print(f"disk free {hw['disk_free_gb']} GB")

    url = ai_catalog.ollama_url(catalog)
    local: dict = {"reachable": False}
    benchmarks: dict = {}
    try:
        tags = _get(f"{url}/api/tags")["models"]
        local = {"reachable": True, "version": _get(f"{url}/api/version").get("version", ""),
                 "installed": sorted(m["name"] for m in tags)}
    except Exception as exc:
        print(f"local     no local model server ({_error_text(exc)}) — local lanes unavailable")
        tags = []

    if tags and not args.no_bench:
        only = {m.strip() for m in args.models.split(",") if m.strip()}
        loaded_before = {m["name"] for m in _get(f"{url}/api/ps").get("models", [])}
        kinds = {m["name"]: model_kind(m["name"], (m.get("details") or {}).get("family", ""), catalog)
                 for m in tags}
        print(f"bench     {len(only or kinds)} model(s); loaded before: {', '.join(sorted(loaded_before)) or 'none'}")
        for name in sorted(kinds):
            if only and name not in only and name.removesuffix(":latest") not in only:
                continue
            r = bench_one(url, name, kinds[name], name in loaded_before,
                          ai_catalog.placement(name, catalog))
            benchmarks[name.removesuffix(":latest")] = r
            if "error" in r:
                print(f"  {name:28} FAILED {r['error']}")
            elif r["kind"] == "chat":
                print(f"  {name:28} chat  prompt {r['prompt_tps']:7.1f} tok/s  gen {r['gen_tps']:6.1f} tok/s  load {r['load_s']:5.1f}s  [{r['placement']}]")
            else:
                print(f"  {name:28} embed {r['embed_tps']:7.1f} tok/s  {r['docs_per_s']:5.2f} docs/s  load {r['load_s']:5.1f}s  [{r['placement']}]")
        loaded_after = {m["name"] for m in _get(f"{url}/api/ps").get("models", [])}
        for name in sorted(loaded_before - loaded_after):
            print(f"  reloading {name} (was loaded before the probe)")
            rewarm(url, name, kinds.get(name, "chat"), ai_catalog.placement(name, catalog))
    elif previous and previous.get("fingerprint") == fp:
        benchmarks = previous.get("benchmarks") or {}

    proposed, reasons = ai_catalog.propose_tier(hw, benchmarks, catalog)
    current = (previous or {}).get("tier")
    tier = proposed if (args.accept or not current) else current
    print(f"tier      proposed {proposed}: " + "; ".join(reasons))
    if current and proposed != current and not args.accept:
        print(f"          KEPT {current}. The lanes would change as follows:")
        for name, mid in sorted(ai_catalog.local_lane_models(catalog, proposed).items()):
            old = ai_catalog.local_lane_models(catalog, current)[name]
            if old != mid:
                print(f"            {name}: {old} -> {mid}")
        print("          rerun with --accept to switch.")

    profile = {
        "schema": ai_catalog.SCHEMA,
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "hardware": hw,
        "fingerprint": fp,
        "local": local,
        "benchmarks": benchmarks,
        "tier": tier,
        "tier_proposed": proposed,
        "tier_reasons": reasons,
    }
    if args.dry_run:
        print(json.dumps(profile, indent=2, sort_keys=True))
        return 0
    written = ai_catalog.write_profile(profile, out_path)
    print(f"profile   {written} (tier {tier}, fingerprint {fp})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
