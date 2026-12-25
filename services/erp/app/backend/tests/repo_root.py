"""Where the whole repository is, for the tests that read beyond `backend/`.

A few tests read files outside the backend: the NI-1 neutrality scan reads
`frontend/src`, the SAFE-1b arming tests read the compose files and run the
scripts under `deploy/`. They used to take `parents[2]` of their own file —
right in a checkout and in a one-off container with the repo at `/repo`, but
in the dev container the backend is mounted alone at `/app`, so `parents[2]`
is `/`. There the neutrality scan SKIPPED ("frontend/src not present") and the
arming tests failed on a missing file, and both looked like environment noise.
That is how GS-1 put five installation literals past a test that existed to
stop exactly them (found 2026-10-10).

The dev compose now mounts the repo read-only at `/repo` and says so in
`BF2_REPO_ROOT`. Order: the file's own checkout when it is a whole repo, then
`BF2_REPO_ROOT`, else the checkout anyway (a backend-only copy, where the
tests that need more skip or fail as before).
"""
from __future__ import annotations

import os
from pathlib import Path


def _is_repo(path: Path) -> bool:
    return (path / "frontend").is_dir() and (path / "docker-compose.yml").is_file()


def find_repo_root() -> Path:
    here = Path(__file__).resolve().parents[2]   # tests/ -> backend/ -> repo
    if _is_repo(here):
        return here
    configured = os.getenv("BF2_REPO_ROOT", "").strip()
    if configured and _is_repo(Path(configured)):
        return Path(configured).resolve()
    return here


REPO = find_repo_root()
