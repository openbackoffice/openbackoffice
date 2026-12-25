"""Which machine is this, and which modules does it run?

The second question (NI-2 b) is at the bottom of this file; everything up to
there is the first (SAFE-1b, E1 in docs/SESSION-OUTCOMES.md → SAFE-1a).

The identity is a hash of the HOST's `/etc/machine-id`, mounted read-only into
the container at `settings.instance_machine_id_path`. It is deliberately not
anything in `.env` or the database: both travel with a snapshot, and the whole
point is that a restored copy on another machine is NOT the machine it came
from.

Why hashed: the raw machine-id is a stable host identifier that some tools treat
as confidential (machine-id(5)). The hash is what the UI shows, what the
`instance_arming` row stores and what an admin types the first 8 characters of.

⚠️ The exact formula is shared with `scripts/sanitize-nonprod-db.sh` and
`deploy/bf2-arm.sh`, which compute it in bash:
    printf 'bf2-instance:%s' "$(tr -d '[:space:]' < /etc/machine-id)" | sha256sum
`tests/test_instance_arming.py` pins the two to each other. Change one, change
all three.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

HASH_PREFIX = "bf2-instance:"


def instance_hash_of(machine_id: str) -> Optional[str]:
    """The hash for one machine-id string, or None when it is blank."""
    cleaned = "".join(machine_id.split())
    if not cleaned:
        return None
    return hashlib.sha256((HASH_PREFIX + cleaned).encode("ascii", "replace")).hexdigest()


def current_instance_hash() -> Optional[str]:
    """This machine's identity, or None when it cannot be established.

    None is not an error to recover from: it means "unarmed on every channel".
    A container created without the mount, a Docker that turned the missing
    bind source into an empty directory, an unreadable file — all end here.
    """
    path = Path(settings.instance_machine_id_path)
    try:
        raw = path.read_text(encoding="ascii", errors="replace")
    except (OSError, ValueError):
        return None
    return instance_hash_of(raw)


# ── Which modules this installation runs (NI-2 b) ───────────────────────────
#
# One `app_settings` row, key `instance_modules`: a JSON list of module keys,
# or absent/`null` for all of them. N3 (NI-2 a scope sync): a module outside the
# list is hidden AND refused for everyone, admins included; its tables, rows
# and `user_module_permissions` stay untouched, so switching it back on
# restores everything.
#
# Deliberately NOT part of `instance_arming`, although it lives next to it:
# arming is bound to a machine and cleared by the sanitizer, the module list is
# a property of the DATA and travels with every restore. What the two share is
# the cache shape: the job wrappers run without a session, so the row is held
# in process memory, reloaded after a write through the API and every 30
# seconds (`modules_refresh_loop`). One process only, same as arming.
#
# The cut is made in ONE place, `permission_loading.load_permissions`. Every
# reader of rights (require_module, menu, widgets, bell, calendar layers, the
# digest) follows from there without a second copy of the rule.

MODULES_SETTING_KEY = "instance_modules"
MODULES_REFRESH_SECONDS = 30

#: Never switchable: the landing page and the redirect target after login. With
#: it off an account would sign in to nothing (the operator, NI-2 b scope sync).
ALWAYS_ON_MODULES: frozenset[str] = frozenset({"dashboard"})

_enabled_modules: Optional[frozenset[str]] = None  # None = every module


def parse_modules(value: Optional[str]) -> Optional[frozenset[str]]:
    """The row's value, normalised. None means "all modules".

    A damaged row reads as ALL rather than none. The opposite of arming, and
    on purpose: this list is a product choice, not a safety gate, and a
    damaged row must not lock the admin out of the screen that repairs it.
    Unknown keys (a module removed later) are dropped.
    """
    from app.core.permissions import MODULES

    if not value:
        return None
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        logger.warning("instance_modules row is not valid JSON — treating every module as enabled")
        return None
    if data is None:
        return None
    if not isinstance(data, list):
        logger.warning("instance_modules row is not a list — treating every module as enabled")
        return None
    return frozenset(k for k in data if k in MODULES) | ALWAYS_ON_MODULES


def set_enabled_modules(modules: Optional[frozenset[str]]) -> None:
    """Replace the cache. Used by `refresh_modules()`, the API and tests."""
    global _enabled_modules
    _enabled_modules = modules


def enabled_modules() -> frozenset[str]:
    from app.core.permissions import MODULES

    if _enabled_modules is None:
        return frozenset(MODULES)
    return _enabled_modules


def module_enabled(module: str) -> bool:
    return module in enabled_modules()


async def load_modules(session) -> Optional[frozenset[str]]:
    # A column select, not `session.get()`: `get` answers from the identity map
    # and would hand a long-lived session its own stale copy of the row.
    from sqlmodel import select

    from app.models.app_setting import AppSetting

    result = await session.exec(
        select(AppSetting.value).where(AppSetting.key == MODULES_SETTING_KEY)
    )
    return parse_modules(result.first())


async def refresh_modules() -> None:
    """Reload the cache. A failure keeps the previous list: a database hiccup
    must not switch modules on or off."""
    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            set_enabled_modules(await load_modules(session))
    except Exception:  # pragma: no cover - defensive
        logger.warning("instance_modules: reload failed, keeping the previous list", exc_info=True)


async def modules_refresh_loop() -> None:  # pragma: no cover - timing loop
    """Also reloads the regional settings (NI-2 b2) and the BTCPay and social
    credentials (CRED-UI-1): same kind of row, same reason to pick up a change
    written by another way than the API."""
    from app.core import regional
    from app.services import connection_settings

    while True:
        await asyncio.sleep(MODULES_REFRESH_SECONDS)
        await refresh_modules()
        await regional.refresh()
        await connection_settings.refresh()


def disabled_modules() -> list[str]:
    """The switched-off module keys, sorted — what `/auth/me` tells the
    frontend, so a page can say "switched off on this installation" instead
    of sending an admin to look for a right they already hold."""
    from app.core.permissions import MODULES

    return sorted(set(MODULES) - enabled_modules())
