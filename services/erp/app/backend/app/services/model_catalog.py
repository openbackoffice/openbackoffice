"""The ERP's door to the shared model catalog (AI-1a).

Model ids are written down in exactly one place, `ai/models.catalog.json` at
the repository root, which the bot and the night jobs read as well. The
container sees that directory read-only at `settings.ai_home` (`/ai`, a
compose mount), and this module loads the catalog's own reader from there
instead of keeping a second parser here: two readers of one file are two
opinions about what it says.

What the ERP asks the catalog is narrow: which model a task gets when neither
its row, nor the `default` row, nor `.env` names one, and which models to
offer in the settings form. Anything explicitly configured still wins; the
catalog replaces the literal `claude-sonnet-5` that used to sit in
`core/config.py` and silently carried every cloud task on the first instance.

A missing or broken catalog is NOT papered over with a remembered id. The
task then has no model, reads as "not configured", and makes no call — the
same outcome as any other missing setting, with the reason in the log.
"""
from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
from types import ModuleType
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

#: Which lane answers a task that is left entirely unconfigured, by kind.
LANE_FOR_KIND = {"chat": "chat.cloud.default", "vision": "vision.cloud"}

_module: Optional[ModuleType] = None


class CatalogUnavailable(RuntimeError):
    pass


def _load_module() -> ModuleType:
    global _module
    if _module is not None:
        return _module
    path = Path(settings.ai_home) / "ai_catalog.py"
    if not path.is_file():
        raise CatalogUnavailable(f"AI catalog reader not found at {path} (is ./ai mounted?)")
    spec = importlib.util.spec_from_file_location("ai_catalog", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    _module = module
    return module


def _catalog() -> dict:
    module = _load_module()
    try:
        return module.load_catalog(Path(settings.ai_home) / "models.catalog.json")
    except module.CatalogError as exc:
        raise CatalogUnavailable(str(exc)) from exc


def lane_model(lane: str) -> str:
    """The catalog's model for one named lane, or "" (MEET-1: `chat.cloud.private`)."""
    try:
        return _load_module().lane(lane, _catalog(), profile={})
    except CatalogUnavailable as exc:
        logger.error("No model for lane %s: %s", lane, exc)
        return ""
    except KeyError:
        logger.error("The catalog has no lane %s", lane)
        return ""


def local_lane_model(lane: str) -> str:
    """The model of a LOCAL lane for this machine, or "" (BOT-1b, D199).

    Local lanes depend on the measured hardware tier (`profile.json`, written by
    the host's probe). A machine nobody has measured gets the LOWEST tier: the
    model that fits a box without an accelerator is the one that cannot fail by
    being too large, and "slow" is a result where "out of memory" is not. The
    settings screen shows the model it resolved to, so the guess is visible.
    """
    try:
        module = _load_module()
        catalog = _catalog()
    except CatalogUnavailable as exc:
        logger.error("No model for local lane %s: %s", lane, exc)
        return ""
    profile = module.load_profile(Path(settings.ai_state_dir) / "profile.json") or {}
    if not profile.get("tier"):
        order = (catalog.get("tiers") or {}).get("order") or []
        if not order:
            return ""
        profile = {"tier": order[0]}
    try:
        return module.lane(lane, catalog, profile=profile)
    except (KeyError, module.CatalogError) as exc:
        logger.error("No model for local lane %s: %s", lane, exc)
        return ""


def default_model(kind: str) -> str:
    """The catalog's model for an unconfigured task of this kind, or ""."""
    lane = LANE_FOR_KIND.get(kind)
    if lane is None:
        return ""
    try:
        return _load_module().lane(lane, _catalog(), profile={})
    except CatalogUnavailable as exc:
        logger.error("No model for unconfigured %s task: %s", kind, exc)
        return ""


def suggested_models(provider: str) -> list[str]:
    """Catalog models of one provider, for the settings form. [] if unavailable."""
    try:
        catalog = _catalog()
    except CatalogUnavailable as exc:
        logger.warning("Model suggestions unavailable: %s", exc)
        return []
    return [mid for mid, m in catalog["models"].items() if m.get("provider") == provider]


def instance_profile() -> dict:
    """What Settings → AI shows about this machine (AI-1b), read-only.

    The profile is the HOST's file (written by ai-hwprobe.py on the host,
    mounted read-only at `settings.ai_state_dir`). The ERP cannot measure the
    host itself — the container sees neither the GPU nor the model server's
    hardware — so it reports what was measured, when, and what that means for
    the local lanes. Nothing here is ever written.
    """
    out: dict = {"catalog": True, "profile": None, "local_lanes": []}
    try:
        module = _load_module()
        catalog = _catalog()
    except CatalogUnavailable as exc:
        logger.warning("AI instance view without catalog: %s", exc)
        return {"catalog": False, "profile": None, "local_lanes": []}
    profile = module.load_profile(Path(settings.ai_state_dir) / "profile.json")
    if not profile:
        return out
    hw = profile.get("hardware") or {}
    accel = hw.get("accelerator") or {}
    tier = profile.get("tier") or ""
    out["profile"] = {
        "tier": tier,
        "tier_proposed": profile.get("tier_proposed") or tier,
        "tier_reasons": list(profile.get("tier_reasons") or []),
        "measured_at": profile.get("measured_at") or "",
        "fingerprint": profile.get("fingerprint") or "",
        "cpu": hw.get("cpu_model") or "",
        "ram_gb": hw.get("ram_gb"),
        "accelerator": " ".join(x for x in (accel.get("kind"), accel.get("name")) if x and x != "none")
                       or "none",
        "accelerator_mem_gb": accel.get("mem_gb"),
        "local_server": bool((profile.get("local") or {}).get("reachable")),
    }
    bench = profile.get("benchmarks") or {}
    if tier:
        for lane_name, mid in sorted(module.local_lane_models(catalog, tier).items()):
            b = bench.get(mid) or {}
            out["local_lanes"].append({
                "lane": lane_name,
                "model": mid,
                "label": module.label(mid, catalog),
                "placement": module.placement(mid, catalog),
                "gen_tps": b.get("gen_tps"),
                "docs_per_s": b.get("docs_per_s"),
                "error": b.get("error"),
            })
    return out
