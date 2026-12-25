"""Model catalog, hardware profile and lane resolution. Standard library only.

Every caller that talks to a model asks for a LANE — a job name such as
`chat.local` or `vision.cloud` — and gets a model id back. The ids live in ONE
file, `models.catalog.json`, next to this module. Local lanes are chosen per
hardware tier, and the tier comes from a measured profile written by
`ai-hwprobe.py`, never from a guess.

Nothing here knows which installation it runs on: no host name, no address, no
user name, no company. Paths come from environment variables with neutral
defaults, so the same files work on any machine and can move into a public
blueprint unchanged.

    AI_CATALOG     path of the catalog      (default: next to this file)
    AI_STATE_DIR   where the profile lives  (default: $XDG_STATE_HOME/ai or ~/.local/state/ai)
    AI_PROFILE     path of the profile      (default: $AI_STATE_DIR/profile.json)
    AI_OLLAMA_URL  the local model server   (default: from the catalog)
    AI_KEY_DIR     cloud key files          (default: $AI_STATE_DIR/keys)

CLI (used by the host audit and by people):

    python3 ai_catalog.py check              validate the catalog
    python3 ai_catalog.py lane <name>        print the model id for a lane
    python3 ai_catalog.py fingerprint        print this machine's hardware fingerprint
    python3 ai_catalog.py audit              OK/BAD/SKIP lines, exit code = number of BAD
        [--erp-embedding <model>]            also check the ERP's embedding model against embed.local
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Optional

SCHEMA = 1
HERE = Path(__file__).resolve().parent


class CatalogError(RuntimeError):
    """The catalog is missing or inconsistent. Never guessed around."""


class ProfileMissing(RuntimeError):
    """A local lane was asked for, but this machine has not been measured."""


# ── Paths ────────────────────────────────────────────────────────────────────

def catalog_path() -> Path:
    return Path(os.environ.get("AI_CATALOG") or HERE / "models.catalog.json")


def state_dir() -> Path:
    if os.environ.get("AI_STATE_DIR"):
        return Path(os.environ["AI_STATE_DIR"])
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "ai"


def profile_path() -> Path:
    return Path(os.environ.get("AI_PROFILE") or state_dir() / "profile.json")


def key_dir() -> Path:
    return Path(os.environ.get("AI_KEY_DIR") or state_dir() / "keys")


# ── Catalog ──────────────────────────────────────────────────────────────────

def validate(catalog: dict) -> list[str]:
    """Every inconsistency, as sentences. Empty list means usable."""
    errors: list[str] = []
    if catalog.get("schema") != SCHEMA:
        errors.append(f"schema is {catalog.get('schema')!r}, expected {SCHEMA}")
    tiers = catalog.get("tiers") or {}
    order = tiers.get("order") or []
    if not order:
        errors.append("tiers.order is empty")
    for t in order:
        if "accel_mem_gb_min" not in (tiers.get(t) or {}):
            errors.append(f"tier {t} has no accel_mem_gb_min")
    providers = catalog.get("providers") or {}
    models = catalog.get("models") or {}
    for mid, m in models.items():
        if m.get("provider") not in providers:
            errors.append(f"model {mid} names unknown provider {m.get('provider')!r}")
        if not m.get("tasks"):
            errors.append(f"model {mid} has no tasks")
    placements = catalog.get("placements") or {}
    for mid, m in models.items():
        local = (providers.get(m.get("provider")) or {}).get("kind") == "local"
        if local and m.get("placement") not in placements:
            errors.append(f"local model {mid} has placement {m.get('placement')!r}, "
                          f"expected one of {sorted(placements)}")
        if not local and "placement" in m:
            errors.append(f"cloud model {mid} has a placement; only local models run somewhere")
        build = m.get("build")
        if build and build.get("from") not in models:
            errors.append(f"model {mid} is built from {build.get('from')!r}, which is not in models")
    decide = catalog.get("decide") or {}
    outputs = decide.get("outputs") or []
    decide_lanes = decide.get("lanes") or {}
    for name in catalog.get("lanes") or {}:
        if name.startswith("decide.") and name not in decide_lanes:
            errors.append(f"lane {name} is a decide lane but decide.lanes does not say what it returns")
    for name, out in decide_lanes.items():
        if not name.startswith("decide."):
            errors.append(f"decide.lanes names {name!r}, which is not a decide.* lane")
        elif name not in (catalog.get("lanes") or {}):
            errors.append(f"decide.lanes names {name!r}, which is not in lanes")
        if out not in outputs:
            errors.append(f"decide lane {name} returns {out!r}, expected one of {outputs}")
    for name, target in (catalog.get("lanes") or {}).items():
        if isinstance(target, dict):
            missing = [t for t in order if t not in target]
            if missing:
                errors.append(f"lane {name} has no model for tier(s) {', '.join(missing)}")
            ids = list(target.values())
        else:
            ids = [target]
        for mid in ids:
            if mid not in models:
                errors.append(f"lane {name} points at {mid!r}, which is not in models")
            elif is_local_lane(name) != (providers.get(models[mid]["provider"], {}).get("kind") == "local"):
                errors.append(f"lane {name} points at {mid!r} on the wrong kind of provider")
    return errors


def load_catalog(path: Optional[Path] = None) -> dict:
    p = Path(path) if path else catalog_path()
    try:
        catalog = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CatalogError(f"AI catalog not found: {p}")
    except (OSError, ValueError) as exc:
        raise CatalogError(f"AI catalog unreadable ({p}): {exc}")
    errors = validate(catalog)
    if errors:
        raise CatalogError(f"AI catalog invalid ({p}): " + "; ".join(errors))
    return catalog


def is_local_lane(name: str) -> bool:
    return name.endswith(".local")


def model_info(model_id: str, catalog: Optional[dict] = None) -> dict:
    catalog = catalog or load_catalog()
    return (catalog.get("models") or {}).get(model_id, {})


def placement(model_id: str, catalog: Optional[dict] = None) -> str:
    """Where a local model has to run: 'gpu', 'cpu' or 'any'. '' for unknown/cloud.

    Accepts the tag-list form (`bge-m3-cpu:latest`) as well as the catalog id.
    """
    catalog = catalog or load_catalog()
    base = model_id[:-len(":latest")] if model_id.endswith(":latest") else model_id
    return model_info(base, catalog).get("placement", "")


def decision_output(name: str, catalog: Optional[dict] = None) -> str:
    """What a decide.* lane returns ('yesno', 'category', 'score')."""
    catalog = catalog or load_catalog()
    out = ((catalog.get("decide") or {}).get("lanes") or {}).get(name)
    if out is None:
        raise CatalogError(f"{name!r} is not a decide lane")
    return out


def install_hint(model_id: str, catalog: dict) -> str:
    """How to get a local model onto the machine: pulled, or built on the host."""
    build = model_info(model_id, catalog).get("build")
    if build:
        return f"ollama pull {build['from']} && ollama create {model_id} -f {build['modelfile']}"
    return f"ollama pull {model_id}"


def label(model_id: Optional[str], catalog: Optional[dict] = None) -> str:
    """Human name for a model id; the id itself if the catalog has none."""
    if not model_id:
        return "unavailable"
    return model_info(model_id, catalog).get("label") or model_id


def provider_base_url(provider: str, catalog: Optional[dict] = None) -> str:
    catalog = catalog or load_catalog()
    p = (catalog.get("providers") or {}).get(provider)
    if p is None:
        raise CatalogError(f"unknown provider {provider!r}")
    env = p.get("base_url_env")
    return ((env and os.environ.get(env)) or p["base_url_default"]).rstrip("/")


def cloud_key(provider: str, catalog: Optional[dict] = None) -> str:
    """The key for a cloud provider, or "" — and "" means: make no call.

    Read from ONE file per provider in `AI_KEY_DIR`, never from anywhere else.
    The application that owns the key writes that file only while this machine
    is cleared for cloud calls and removes it otherwise, so a missing file is
    the normal way of saying "local only" (a restore onto new hardware, an
    unarmed instance, no key configured). A caller that finds "" must not look
    for the key somewhere else; that is the whole point.
    """
    catalog = catalog or load_catalog()
    p = (catalog.get("providers") or {}).get(provider) or {}
    name, var = p.get("key_file"), p.get("key_env")
    if not name or not var:
        return ""
    try:
        text = (key_dir() / name).read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if sep and k.strip() == var:
            return v.strip()
    return ""


def estimate_usd(model_id: str, prompt_tokens: int, completion_tokens: int,
                 catalog: Optional[dict] = None) -> float:
    """Rough USD for a call whose provider reported no cost. An estimate, never a bill."""
    catalog = catalog or load_catalog()
    rate = model_info(model_id, catalog).get("estimate_usd_per_mtok") \
        or catalog["estimate_default_usd_per_mtok"]
    return (prompt_tokens * rate[0] + completion_tokens * rate[1]) / 1_000_000


def lane(name: str, catalog: Optional[dict] = None, profile: Optional[dict] = None) -> str:
    """The model id for a lane. Local lanes need a measured tier."""
    catalog = catalog or load_catalog()
    target = (catalog.get("lanes") or {}).get(name)
    if target is None:
        raise CatalogError(f"unknown lane {name!r}")
    if not isinstance(target, dict):
        return target
    if profile is None:
        profile = load_profile()
    tier = (profile or {}).get("tier")
    if not tier:
        raise ProfileMissing(
            f"lane {name} depends on the hardware tier, and {profile_path()} has none — "
            "run ai-hwprobe.py"
        )
    if tier not in target:
        raise CatalogError(f"lane {name} has no model for tier {tier}")
    return target[tier]


def require_lane(name: str) -> str:
    """For scripts: the model id, or exit 1 with the reason (no traceback)."""
    try:
        return lane(name)
    except (CatalogError, ProfileMissing) as exc:
        raise SystemExit(f"AI lane {name} unavailable: {exc}")


# ── Profile ──────────────────────────────────────────────────────────────────

def load_profile(path: Optional[Path] = None) -> Optional[dict]:
    p = Path(path) if path else profile_path()
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None


def write_profile(profile: dict, path: Optional[Path] = None) -> Path:
    """Atomic: a half-written profile must never be what a caller reads."""
    p = Path(path) if path else profile_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(profile, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)
    return p


# ── Hardware ─────────────────────────────────────────────────────────────────

def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _run(cmd: list[str], timeout: int = 20) -> str:
    if not shutil.which(cmd[0]):
        return ""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _gb(n_bytes: float) -> float:
    return round(n_bytes / 1024 ** 3, 1)


def measure_hardware(sysfs_root: str = "") -> dict:
    """What this machine is. No names, no addresses: only measured values."""
    cpuinfo = _read(f"{sysfs_root}/proc/cpuinfo")
    model = next((l.split(":", 1)[1].strip() for l in cpuinfo.splitlines()
                  if l.lower().startswith("model name")), "")
    cores = {l.split(":", 1)[1].strip() for l in cpuinfo.splitlines()
             if l.lower().startswith("cpu cores")}
    meminfo = _read(f"{sysfs_root}/proc/meminfo")
    mem_kb = next((int(l.split()[1]) for l in meminfo.splitlines()
                   if l.startswith("MemTotal:")), 0)

    accel: dict[str, Any] = {"kind": "none", "name": "", "mem_gb": 0.0}
    nv = _run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if nv.strip():
        name, mib = [x.strip() for x in nv.strip().splitlines()[0].split(",")[:2]]
        accel = {"kind": "cuda", "name": name, "mem_gb": round(float(mib) / 1024, 1)}
    elif Path(f"{sysfs_root}/dev/kfd").exists():
        vram = gtt = 0
        for dev in sorted(glob.glob(f"{sysfs_root}/sys/class/drm/card*/device")):
            v = _read(f"{dev}/mem_info_vram_total").strip()
            g = _read(f"{dev}/mem_info_gtt_total").strip()
            if v.isdigit():
                vram = max(vram, int(v))
            if g.isdigit():
                gtt = max(gtt, int(g))
        gfx = next((l.split(":", 1)[1].strip() for l in _run(["rocminfo"]).splitlines()
                    if l.strip().startswith("Name:") and "gfx" in l), "")
        # An integrated GPU has a small fixed carve-out (2 GB measured on the
        # first instance) and works in shared GTT memory; a discrete card has
        # real VRAM. Counting only the carve-out would put a 16 GB-capable APU
        # into the smallest tier.
        usable = vram if vram >= 4 * 1024 ** 3 else max(vram, gtt)
        accel = {"kind": "rocm", "name": gfx, "mem_gb": _gb(usable),
                 "vram_gb": _gb(vram), "gtt_gb": _gb(gtt)}

    free = shutil.disk_usage(str(Path.home()))
    return {
        "cpu_model": model,
        "cpu_logical": os.cpu_count() or 0,
        "cpu_cores": int(next(iter(cores))) if len(cores) == 1 and next(iter(cores)).isdigit() else None,
        "ram_gb": _gb(mem_kb * 1024),
        "accelerator": accel,
        "disk_free_gb": _gb(free.free),
    }


def fingerprint(hw: dict) -> str:
    """Changes when the hardware changes, and only then (not with free disk)."""
    a = hw.get("accelerator") or {}
    key = {
        "cpu": hw.get("cpu_model", ""),
        "logical": hw.get("cpu_logical", 0),
        "ram": round(float(hw.get("ram_gb") or 0)),
        "accel": [a.get("kind", ""), a.get("name", ""), round(float(a.get("mem_gb") or 0))],
    }
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]


# ── Tier ─────────────────────────────────────────────────────────────────────

def propose_tier(hw: dict, benchmarks: dict, catalog: dict) -> tuple[str, list[str]]:
    """Memory first, then measured speed. Returns (tier, reasons)."""
    tiers = catalog["tiers"]
    order: list[str] = tiers["order"]
    mem = float((hw.get("accelerator") or {}).get("mem_gb") or 0)
    tier = order[0]
    for t in order:
        if mem >= tiers[t]["accel_mem_gb_min"]:
            tier = t
    reasons = [f"{mem:g} GB usable accelerator memory -> {tier}"]
    floor = tiers["min_gen_tokens_per_s"]["interactive"]
    while True:
        chat = catalog["lanes"]["chat.local"][tier]
        b = benchmarks.get(chat) or {}
        gen = b.get("gen_tps")
        idx = order.index(tier)
        if gen is not None and gen < floor and idx > 0:
            reasons.append(f"{chat} generates {gen:g} tok/s < {floor} -> {order[idx - 1]}")
            tier = order[idx - 1]
            continue
        if gen is None:
            reasons.append(f"{chat} not measured ({b.get('error') or 'not installed'})")
        else:
            reasons.append(f"{chat} generates {gen:g} tok/s >= {floor}")
        return tier, reasons


# ── Local model server ───────────────────────────────────────────────────────

def ollama_url(catalog: Optional[dict] = None) -> str:
    return provider_base_url("ollama", catalog)


def installed_local_models(url: str, timeout: int = 5) -> Optional[list[str]]:
    """Names from /api/tags, or None when nothing answers."""
    try:
        with urllib.request.urlopen(f"{url}/api/tags", timeout=timeout) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except (OSError, ValueError, KeyError):
        return None


def is_installed(model_id: str, installed: list[str]) -> bool:
    # `bge-m3` in the catalog is `bge-m3:latest` in the tag list.
    return model_id in installed or f"{model_id}:latest" in installed


def local_lane_models(catalog: dict, tier: str) -> dict[str, str]:
    return {name: target[tier] for name, target in catalog["lanes"].items()
            if isinstance(target, dict)}


# ── Audit ────────────────────────────────────────────────────────────────────

def loaded_local_models(url: str, timeout: int = 5) -> Optional[dict[str, int]]:
    """{name: bytes in accelerator memory} from /api/ps, or None when nothing answers."""
    try:
        with urllib.request.urlopen(f"{url}/api/ps", timeout=timeout) as r:
            return {m["name"]: int(m.get("size_vram") or 0) for m in json.load(r).get("models", [])}
    except (OSError, ValueError, KeyError):
        return None


def audit(catalog_file: Optional[Path] = None, profile_file: Optional[Path] = None,
          hw: Optional[dict] = None, installed: Any = "ask", loaded: Any = "ask",
          erp_embedding: Optional[str] = None) -> list[tuple[str, str, str]]:
    """(status, message, hint) lines for the host audit. Read-only.

    `erp_embedding` is the model the ERP's embedding task is configured with
    (the host audit reads it from the database). It has to be the tier's
    embed.local model: the ERP calls /v1/embeddings, which cannot ask for the
    CPU, so a GPU-capable id there loads next to the chat model and crashes
    the runner (seen 2026-09-27).
    """
    out: list[tuple[str, str, str]] = []
    try:
        catalog = load_catalog(catalog_file)
        out.append(("OK", f"AI catalog valid ({len(catalog['models'])} models, "
                          f"{len(catalog['lanes'])} lanes)", ""))
    except CatalogError as exc:
        return [("BAD", str(exc), "fix ai/models.catalog.json")]

    profile = load_profile(profile_file)
    where = profile_file or profile_path()
    if not profile:
        out.append(("BAD", f"no hardware profile at {where}",
                    f"python3 {HERE / 'ai-hwprobe.py'}   — local lanes cannot be resolved without it"))
        return out
    tier = profile.get("tier")
    out.append(("OK", f"hardware profile present, tier {tier}, measured {profile.get('measured_at', '?')}", ""))

    current = fingerprint(hw if hw is not None else measure_hardware())
    if current != profile.get("fingerprint"):
        out.append(("BAD", "hardware differs from the measured profile "
                           f"(now {current}, profile {profile.get('fingerprint')})",
                    f"python3 {HERE / 'ai-hwprobe.py'}, then review the proposed tier"))
    else:
        out.append(("OK", "hardware matches the measured profile", ""))

    if installed == "ask":
        installed = installed_local_models(ollama_url(catalog))
    if installed is None:
        out.append(("SKIP", "local lanes against installed models", "local model server not answering"))
        return out
    for name, mid in sorted(local_lane_models(catalog, tier).items()):
        if is_installed(mid, installed):
            out.append(("OK", f"lane {name} -> {mid} installed", ""))
        else:
            out.append(("BAD", f"lane {name} -> {mid} is NOT installed",
                        install_hint(mid, catalog)))

    if erp_embedding is not None:
        want = local_lane_models(catalog, tier).get("embed.local", "")
        got = erp_embedding.strip()
        base = got[:-len(":latest")] if got.endswith(":latest") else got
        if not got:
            out.append(("SKIP", "ERP embedding model against the catalog",
                        "the ERP has no local embedding model configured"))
        elif base == want:
            out.append(("OK", f"ERP embedding model {got} is the tier's embed.local", ""))
        else:
            out.append(("BAD", f"ERP embedding model is {got}, the catalog says {want} "
                               f"(placement {placement(want, catalog) or '?'})",
                        f"Settings -> AI -> Embeddings: {want} — changing it re-embeds every channel folder, "
                        "do it outside the evening chain"))

    if loaded == "ask":
        loaded = loaded_local_models(ollama_url(catalog))
    if loaded is None:
        out.append(("SKIP", "placement of loaded models", "local model server not answering"))
        return out
    for name, vram in sorted(loaded.items()):
        if placement(name, catalog) == "cpu":
            if vram > 0:
                out.append(("BAD", f"{name} must run on the CPU but holds {_gb(vram)} GB accelerator memory",
                            f"ollama stop {name}; check its Modelfile has num_gpu 0"))
            else:
                out.append(("OK", f"{name} loaded on the CPU, as the catalog requires", ""))
    return out


def _main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "check"
    try:
        if cmd == "check":
            c = load_catalog()
            print(f"ok: {len(c['models'])} models, {len(c['lanes'])} lanes")
            return 0
        if cmd == "lane":
            print(lane(argv[2]))
            return 0
        if cmd == "fingerprint":
            print(fingerprint(measure_hardware()))
            return 0
        if cmd == "audit":
            erp = None
            if "--erp-embedding" in argv:
                erp = argv[argv.index("--erp-embedding") + 1]
            lines = audit(erp_embedding=erp)
            for status, msg, hint in lines:
                print("\t".join([status, msg, hint]))
            return sum(1 for s, _, _ in lines if s == "BAD")
    except (CatalogError, ProfileMissing) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
