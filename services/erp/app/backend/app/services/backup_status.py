"""Reading the backup chain's status summary (Session 24-PRE-2).

The ERP cannot RUN a backup and deliberately does not try. `bf2-backup-db.sh`
lives on the host and reaches Postgres through `docker exec`; giving the backend
container the Docker socket so it could do the same would be handing a web
process root on the box, which is a far worse trade than clicking a button over
SSH. So there is no "Backup now" here — the operator’s scope-sync choice was status
only, and the question the panel answers is the one that actually gets asked:
is it still running, and how old is the newest copy.

The mechanism is the same one-way handshake the document intake already uses,
pointed the other way. Intake: the backend writes `watch-config.json` into a
shared directory and a host timer reads it. Here: a host script writes
`backup-status.json` and the backend reads it. No API, no token, no credential
in either direction.

**What the panel must never show, and why the summary is a summary.** The mount
is `~/bf2/status`, not `~/backups`: the latter holds the dumps, and a dump is
the entire database including every bank detail in it. Nothing here is a path
the web process could open, there is no download route, and the `age` recipient
is a fingerprint at most — the private key exists only in the operator’s password
manager, which is the whole point of 24-PRE-1.
"""
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

STATUS_FILENAME = "backup-status.json"

#: Order matters — it is the order the panel lists them in, weakest link first.
#: `database` heads the list because a snapshot without a dump is not a restore
#: source at all, which is exactly what `bf2-backup-db.sh` exits non-zero for.
CHAIN_LABELS: dict[str, str] = {
    "database": "Database dump",
    "artefacts": "Uploaded files",
    "intake": "Supplier-invoice mirror",
    "secrets": "Stack configuration",
}

#: Older than this and the panel calls the chain stale. Two days rather than one
#: because the box is off overnight and a single missed evening is a power cut,
#: not a broken backup — the host audit uses the same reasoning.
STALE_AFTER_HOURS = 48


@dataclass(frozen=True)
class ChainStatus:
    key: str
    label: str
    present: bool
    file: Optional[str] = None
    at: Optional[datetime] = None
    bytes: Optional[int] = None
    encrypted: bool = False
    #: Artefacts only, since NIGHT-2 (2026-11-08): "full" or "diff". For a diff
    #: the fields above describe the diff and `base_*` the full it needs — a
    #: restore point is both files, and a panel that showed only the 2 MB diff
    #: would hide a full that is a week old. None for the other chains and for
    #: a status file written before NIGHT-2.
    kind: Optional[str] = None
    base_file: Optional[str] = None
    base_at: Optional[datetime] = None
    base_bytes: Optional[int] = None

    @property
    def age_hours(self) -> Optional[float]:
        if self.at is None:
            return None
        return (datetime.now(timezone.utc) - self.at).total_seconds() / 3600

    @property
    def stale(self) -> bool:
        age = self.age_hours
        return age is None or age > STALE_AFTER_HOURS


@dataclass(frozen=True)
class BackupStatus:
    #: False when no status file exists — in dev there is no chain, and on the
    #: box it means the backup has not run since this feature was deployed.
    #: Reported as its own state rather than as "stale", because "we do not
    #: know" and "it is old" call for different reactions.
    available: bool
    detail: str
    ran_at: Optional[datetime] = None
    outcome: Optional[str] = None
    warnings: int = 0
    encryption: bool = False
    retain_days: Optional[int] = None
    chains: tuple[ChainStatus, ...] = ()


def _status_path() -> Optional[Path]:
    if not settings.ops_status_path:
        return None
    return Path(settings.ops_status_path) / STATUS_FILENAME


def _epoch(value) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def _chain(key: str, label: str, raw) -> ChainStatus:
    raw = raw if isinstance(raw, dict) else {}
    base = raw.get("base") if isinstance(raw.get("base"), dict) else {}
    kind = raw.get("kind")
    return ChainStatus(
        key=key,
        label=label,
        present=bool(raw.get("present")),
        file=raw.get("file"),
        at=_epoch(raw.get("at")),
        bytes=raw.get("bytes"),
        encrypted=bool(raw.get("encrypted")),
        # Anything but the two known words reads as "not reported" rather than
        # being passed through: the panel branches on it.
        kind=kind if kind in ("full", "diff") else None,
        base_file=base.get("file"),
        base_at=_epoch(base.get("at")),
        base_bytes=base.get("bytes"),
    )


def read() -> BackupStatus:
    """Parse the status file. Never raises — a broken summary is a reporting
    problem, and reporting must not be able to take a settings screen down."""
    path = _status_path()
    if path is None:
        return BackupStatus(
            available=False,
            detail=(
                "This installation has no backup chain attached. The nightly "
                "chain runs on the production host; a development copy has nothing "
                "to report."
            ),
        )
    if not path.exists():
        return BackupStatus(
            available=False,
            detail=(
                "The backup chain has not reported yet. It writes this summary "
                "at the end of each run, so the first entry appears after the "
                "next nightly run."
            ),
        )

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.exception("Backup status file at %s is unreadable", path)
        return BackupStatus(
            available=False,
            detail=(
                "The backup chain's status file could not be read. The backup "
                "itself may well be fine — check the host directly."
            ),
        )

    chains_raw = raw.get("chains") or {}
    chains = tuple(_chain(key, label, chains_raw.get(key)) for key, label in CHAIN_LABELS.items())
    return BackupStatus(
        available=True,
        detail="",
        ran_at=_epoch(raw.get("ran_at")),
        outcome=raw.get("outcome"),
        warnings=int(raw.get("warnings") or 0),
        encryption=bool(raw.get("encryption")),
        retain_days=raw.get("retain_days"),
        chains=chains,
    )
