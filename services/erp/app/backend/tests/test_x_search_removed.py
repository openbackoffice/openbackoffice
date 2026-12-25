"""The X search is gone, and the X credentials are not (2026-12-16).

the operator had the X search removed: searching X for conversations worth joining,
the cards in Telegram, the relevance check and the seven tables behind them.
Measured before XE-3: of 50 cards he discarded 40 and answered 5. XE-3 made
them fewer and better and the answer did not change.

The removal has a second half that is easy to get wrong and expensive to get
wrong: POSTING to X uses the same credentials (`CONTENT_X_API_KEY` /
`_SECRET`, the OAuth 1.0a header in `content_import`), and reading our own
timeline does too. Those stay. This file holds both halves — nothing of the
search comes back unnoticed, and nothing of the posting path left with it.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent


def test_no_module_of_the_x_search_is_left():
    for name in ("app.services.x_engage", "app.services.x_relevance",
                 "app.api.v1.x_engage", "app.models.x_engage"):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(name)


def test_nothing_imports_it_any_more():
    """An import of a module that is gone is an ImportError at boot, so this
    is really a check that no file still names it."""
    offenders = []
    for path in (BACKEND / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if re.search(r"^\s*(from|import)\b.*x_(engage|relevance)\b", line):
                offenders.append(f"{path.relative_to(REPO)}: {line.strip()}")
    assert offenders == []


def test_the_models_package_still_imports_whole():
    """The table registry is imported by every migration run; a leftover name
    in `__all__` would only fail at the next boot."""
    models = importlib.import_module("app.models")
    missing = [n for n in models.__all__ if not hasattr(models, n)]
    assert missing == []
    assert not [n for n in models.__all__ if n.startswith("XEngage")]


def test_no_route_of_the_search_is_mounted():
    from app.api.v1.router import api_router

    paths = {r.path for r in api_router.routes}
    assert not [p for p in paths if "engage" in p]


def test_the_scheduler_has_no_tick_for_it():
    main = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
    assert "x_engage" not in main
    assert "run_engage_tick" not in main


def test_the_setting_and_the_arming_entry_are_gone():
    from app.core.config import settings
    from app.services import instance_arming

    assert not hasattr(settings, "x_engage_interval_minutes")
    assert "x_engage" not in instance_arming.JOB_CHANNELS
    assert "x_engage" not in instance_arming.JOB_MODULES


def test_the_relevance_task_left_the_registry():
    from app.services import ai_provider

    assert "x_relevance" not in {t.key for t in ai_provider.TASKS}
    assert not hasattr(ai_provider.InstanceFacts, "x_search_on")


def test_the_bots_publish_scope_lost_the_two_card_paths():
    from app.api.v1.deps import TOKEN_WRITE_PATHS

    publish = TOKEN_WRITE_PATHS["publish"]
    assert ("POST", "/api/v1/content/publications") in publish
    assert not [p for p in publish if "engage" in p[1]]


# ── The half that must NOT have gone ────────────────────────────────────────

def test_posting_to_x_keeps_its_credentials_and_its_header():
    """`content_x_*` is the key for publishing and for reading our own
    timeline. The search read with the same key; that is the only reason this
    could have been torn out by mistake."""
    from app.core.config import settings
    from app.services import content_import

    assert hasattr(settings, "content_x_api_key")
    assert hasattr(settings, "content_x_api_secret")
    assert callable(content_import.oauth1_header)


def test_the_social_channel_still_counts_x_as_configured():
    """`arming_probes` asks whether the social channel is set up at all; the X
    half of that answer is the posting path, not the search."""
    probes = (BACKEND / "app" / "services" / "arming_probes.py").read_text(encoding="utf-8")
    assert "content_x_configured" in probes


def test_the_migration_drops_every_table_the_model_had():
    """Seven tables, not five: `x_engage_snapshots` and `x_engage_notices` are
    easy to miss because nothing but the settings row points at them."""
    mig = (BACKEND / "alembic" / "versions" / "b7d4e2c8a916_x_search_removed.py").read_text(
        encoding="utf-8")
    for table in ("settings", "topics", "searches", "candidates", "blocks",
                  "notices", "snapshots"):
        assert f'"x_engage_{table}"' in mig, table
