"""Reading the host's update status and asking it to install (UPD-1, 2026-10-31).

The ERP cannot run `apt` and must never be able to: the backend is a web
process in a container, `apt` is root on the host. So this is the one-way
handshake the backup panel and the document intake already use, both ways at
once, through ONE directory (`settings.updates_path`, host `~/bf2/updates`):

    host → ERP   status.json        bf2-updates-status.sh, hourly + around runs
                 deploy-state.json  bf2-updates-deploy.sh (the bf2 run)
    ERP → host   apt.request        picked up by bf2-updates-apt.path (root)
                 deploy.request     picked up by bf2-updates-deploy.path (the bot)

**What the backend writes is never read.** The host decides WHAT to run by
which file changed; each name maps to one fixed script. The content is a
timestamp for this module's own bookkeeping ("requested, not started yet").

**No reboot, anywhere.** The status reports "reboot required" and the kernel
kept back by `apt-get upgrade`; the page says "only with someone at the box".
A warm reboot hangs this board in UEFI (known-context.md, 3× until 2026-10-31).
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

Target = Literal["apt", "bf2"]

REQUEST_FILES: dict[str, str] = {"apt": "apt.request", "bf2": "deploy.request"}
STATUS_FILE = "status.json"
DEPLOY_STATE_FILE = "deploy-state.json"

#: The timer runs hourly. Two missed runs is a broken timer, not a slow one.
STALE_AFTER = timedelta(hours=3)
#: A request the host has not started within this is a host that is not
#: listening (units not installed, path unit dead) — said out loud, not waited on.
PICKUP_GRACE = timedelta(minutes=3)
PICKUP_SLACK = timedelta(seconds=5)
#: Matches TimeoutStartSec in the units: a "running" older than this died
#: without writing its end (power loss, OOM) and must not block the button forever.
RUN_TIMEOUT: dict[str, timedelta] = {"apt": timedelta(minutes=45), "bf2": timedelta(minutes=30)}


def parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass
class RunView:
    target: str
    #: idle | requested | running | done | failed | not_picked_up
    state: str = "idle"
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    exit_code: Optional[int] = None
    requested_at: Optional[datetime] = None
    log: list[str] = field(default_factory=list)

    @property
    def busy(self) -> bool:
        return self.state in ("requested", "running")


@dataclass
class UpdatesView:
    configured: bool
    status: Optional[dict] = None
    generated_at: Optional[datetime] = None
    stale: bool = False
    runs: dict[str, RunView] = field(default_factory=dict)


def _updates_dir() -> Optional[Path]:
    if not settings.updates_path:
        return None
    path = Path(settings.updates_path)
    return path if path.is_dir() else None


def _request_time(directory: Path, target: str) -> Optional[datetime]:
    try:
        mtime = (directory / REQUEST_FILES[target]).stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(mtime, tz=timezone.utc)


def _run_view(target: str, state: Optional[dict], log: list[str],
              requested_at: Optional[datetime], now: datetime) -> RunView:
    view = RunView(target=target, requested_at=requested_at, log=log)
    if state:
        view.started_at = parse_time(state.get("started_at"))
        view.finished_at = parse_time(state.get("finished_at"))
        code = state.get("exit_code")
        view.exit_code = code if isinstance(code, int) else None
        raw = state.get("state")
        if raw == "running":
            fresh = view.started_at and now - view.started_at < RUN_TIMEOUT[target]
            view.state = "running" if fresh else "failed"
        elif raw in ("done", "failed"):
            view.state = raw
    # A request newer than the last start has not been picked up yet. The
    # runners stamp whole seconds and start within one of the click, so a
    # request a fraction AFTER the stamped start is that same run.
    if requested_at and (
        view.started_at is None or requested_at - view.started_at > PICKUP_SLACK
    ):
        view.state = "requested" if now - requested_at < PICKUP_GRACE else "not_picked_up"
    return view


def load(now: Optional[datetime] = None) -> UpdatesView:
    now = now or datetime.now(timezone.utc)
    directory = _updates_dir()
    if directory is None:
        return UpdatesView(configured=False)

    status = _read_json(directory / STATUS_FILE)
    generated_at = parse_time(status.get("generated_at")) if status else None
    view = UpdatesView(
        configured=True,
        status=status,
        generated_at=generated_at,
        stale=generated_at is None or now - generated_at > STALE_AFTER,
    )

    runs = (status or {}).get("runs") or {}
    apt_run = runs.get("apt") or {}
    view.runs["apt"] = _run_view(
        "apt", apt_run.get("state"), list(apt_run.get("log") or []),
        _request_time(directory, "apt"), now,
    )
    # The bf2 run's state file sits in this very directory (the runner is
    # the bot), so it is read directly — fresher than the copy in status.json,
    # which matters while the deploy restarts this process.
    bf2_run = runs.get("bf2") or {}
    view.runs["bf2"] = _run_view(
        "bf2", _read_json(directory / DEPLOY_STATE_FILE) or bf2_run.get("state"),
        list(bf2_run.get("log") or []), _request_time(directory, "bf2"), now,
    )
    return view


class RequestRefused(Exception):
    """Why a start is not possible right now — the message is shown as is."""


def request(target: str, requested_by: str, now: Optional[datetime] = None) -> None:
    """Touch the request file for `target`. Raises `RequestRefused`."""
    if target not in REQUEST_FILES:
        raise RequestRefused(f"Unknown update target {target!r}")
    view = load(now)
    if not view.configured:
        raise RequestRefused("Updates are not set up on this machine (deploy/upd1-install.sh).")
    run = view.runs[target]
    if run.busy:
        raise RequestRefused("An update is already requested or running.")
    status = view.status or {}
    if target == "bf2":
        bf2 = status.get("bf2") or {}
        if bf2.get("behind") == 0:
            raise RequestRefused("OpenBackoffice is already on the newest version.")
    if target == "apt":
        counts = (status.get("apt") or {}).get("counts") or {}
        if status and not (counts.get("security") or counts.get("other")):
            raise RequestRefused(
                "No package updates that can be installed from here. "
                "A kernel update needs a reboot with someone at the box."
            )

    directory = _updates_dir()
    assert directory is not None  # load() said configured
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    path = directory / REQUEST_FILES[target]
    # Plain open-write-close: the path unit fires on close-after-write. The
    # content is for nobody but a human reading the directory.
    with open(path, "w") as fh:
        fh.write(json.dumps({"requested_at": stamp, "by": requested_by}) + "\n")
    os.chmod(path, 0o644)
    logger.warning("UPD-1: %s update requested by %s", target, requested_by)
