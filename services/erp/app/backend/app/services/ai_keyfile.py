"""The cloud key file for the host's programs (AI-1b, decisions E1 = E5).

Until AI-1b the PPQ key lived twice: encrypted in `ai_task_configs` and in
plain text in the host user's secrets file, which the bot, the two night jobs
and the private-mode proxy read. Whoever rotated it had to think of both, and a
restored copy of the box carried a working key in the second place no matter
what the ERP thought about arming.

Now the database is the only source. This module writes the key into ONE small
file on a host mount — and only while the `ai_cloud` channel is armed for THIS
machine (SAFE-1b). Unarmed, restored onto other hardware, or with no key in
Settings → AI, the file is removed. The host's programs read nothing else, so
"unarmed" means "no cloud call" for them too, without any of them knowing about
arming.

    <ai_keys_dir>/ppq.env      PPQ_API_KEY=<key>\\n     mode 600, host user

The format is one KEY=value line so systemd can use the file as an
`EnvironmentFile=` directly (the proxy) and the Python readers parse it with the
catalog's reader (`ai_catalog.cloud_key`). A systemd path unit on the host
restarts the proxy and the bot whenever the file appears, changes or goes away
(contrib/the production box/units/the bot-ai-key.path).

The file is rewritten only when its content would change: every rewrite
restarts two services on the host.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.core.config import settings
from app.services import instance_arming
from app.services.ai_provider import CALLABLE_TASK_KEYS, TASK_DEFAULT, endpoint_host, resolve_from

logger = logging.getLogger(__name__)

FILE_NAME = "ppq.env"
KEY_VAR = "PPQ_API_KEY"
CHANNEL = "ai_cloud"
REFRESH_SECONDS = 30
_PPQ_HOST_SUFFIX = "ppq.ai"


@dataclass(frozen=True)
class KeyFileStatus:
    #: "written"  — armed, key present, file on the host mount
    #: "unarmed"  — ai_cloud is not armed for this machine, no file
    #: "no_key"   — armed, but Settings → AI holds no PPQ key, no file
    #: "no_dir"   — the host mount is missing, nothing can be written
    #: "error"    — writing or removing failed (see the log)
    state: str
    detail: str = ""

    @property
    def present(self) -> bool:
        return self.state == "written"


_last: Optional[KeyFileStatus] = None


def last_status() -> Optional[KeyFileStatus]:
    return _last


def ppq_key(rows: dict) -> str:
    """The PPQ key from Settings → AI: the `default` row first, then any task.

    Only a key that goes to PPQ counts. A key typed into a task pointed at some
    other provider must never end up in a file the PPQ proxy reads.
    """
    for task in (TASK_DEFAULT, *CALLABLE_TASK_KEYS):
        cfg = resolve_from(task, rows)
        if cfg.api_key and cfg.sources.get("api_key") in {"task", "default"} \
                and endpoint_host(cfg.base_url).endswith(_PPQ_HOST_SUFFIX):
            return cfg.api_key
    return ""


def _write(path: Path, content: str) -> bool:
    """Atomic, 600, owned by the host user. True if the file changed."""
    try:
        if path.read_text(encoding="utf-8") == content:
            st = path.stat()
            if (st.st_mode & 0o777) == 0o600 and st.st_uid == settings.ai_keys_uid:
                return False
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
        os.fchmod(fd, 0o600)
        try:
            os.fchown(fd, settings.ai_keys_uid, settings.ai_keys_gid)
        except PermissionError:
            # Not root (tests, a dev run as a user): the file stays ours.
            pass
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return True


def _remove(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def sync_with(rows: dict) -> KeyFileStatus:
    """Bring the file in line with arming and Settings → AI. Idempotent."""
    global _last
    directory = Path(settings.ai_keys_dir)
    if not directory.is_dir():
        status = KeyFileStatus("no_dir", f"{directory} is not mounted")
    else:
        path = directory / FILE_NAME
        key = ppq_key(rows)
        try:
            if not instance_arming.armed(CHANNEL):
                if _remove(path):
                    logger.warning("ai_keyfile: %s removed — %s is not armed for this machine", path, CHANNEL)
                status = KeyFileStatus("unarmed")
            elif not key:
                if _remove(path):
                    logger.warning("ai_keyfile: %s removed — no PPQ key in Settings → AI", path)
                status = KeyFileStatus("no_key")
            else:
                if _write(path, f"{KEY_VAR}={key}\n"):
                    logger.info("ai_keyfile: %s written (%s armed)", path, CHANNEL)
                status = KeyFileStatus("written")
        except OSError as exc:
            logger.error("ai_keyfile: could not update %s: %s", path, exc)
            status = KeyFileStatus("error", str(exc))
    if status != _last and status.state in {"no_dir", "error"}:
        logger.warning("ai_keyfile: %s %s", status.state, status.detail)
    _last = status
    return status


async def sync() -> KeyFileStatus:
    from app.core.database import AsyncSessionLocal
    from app.services.ai_provider import load_rows

    async with AsyncSessionLocal() as session:
        rows = await load_rows(session)
    return sync_with(rows)


async def sync_loop() -> None:  # pragma: no cover - timing loop, exercised on the box
    while True:
        try:
            await sync()
        except Exception:
            logger.warning("ai_keyfile: sync failed, keeping the file as it is", exc_info=True)
        await asyncio.sleep(REFRESH_SECONDS)
