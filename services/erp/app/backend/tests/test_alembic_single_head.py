"""One alembic head, measured in the suite instead of on the box.

2026-12-20 cost the production ERP an outage: two sessions branched from the
same revision on the same day, both PRs were green on their own, and the moment
the second merged, `main` had two heads. `docker-compose.prod.yml` starts the
backend with `alembic upgrade head && uvicorn`, so an ambiguous `head` means
alembic exits non-zero, uvicorn never starts and the container restarts in a
loop. Merge migration `f6d2b4a9c713` joined them.

Nothing in the repo noticed. A per-branch `alembic heads` cannot notice either:
each branch really does have one head, and the second one only becomes a fork
when it meets the first on main. What CAN notice is this file, on the branch
that is about to be merged, because the fork is already in its files — the
other chain arrived with the last rebase or merge from main.

Reads the files, not the database: this has to hold for a fresh clone with no
database at all, and it must not depend on which revisions happen to be
applied here.
"""
import re
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"

#: `revision = "x"` and `revision: str = "x"` are both in use here.
_REVISION = re.compile(r"^revision(?::\s*str)?\s*=\s*(.+)$", re.MULTILINE)
_DOWN = re.compile(r"^down_revision(?::\s*[^=]+)?\s*=\s*(.+)$", re.MULTILINE)
_IDS = re.compile(r"['\"]([0-9a-zA-Z_]{8,})['\"]")


def _graph() -> tuple[dict[str, Path], dict[str, set[str]]]:
    revisions: dict[str, Path] = {}
    parents: dict[str, set[str]] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        rev = _REVISION.search(text)
        if rev is None:
            continue
        ids = _IDS.findall(rev.group(1))
        assert len(ids) == 1, f"{path.name}: one revision id, found {ids}"
        down = _DOWN.search(text)
        # A tuple for a merge revision, one id for the usual case, None for the
        # very first migration.
        revisions[ids[0]] = path
        parents[ids[0]] = set(_IDS.findall(down.group(1))) if down else set()
    return revisions, parents


def test_exactly_one_head():
    """The one that would have turned 2026-12-20 red before the push."""
    revisions, parents = _graph()
    assert revisions, "no migrations found at all — wrong path?"
    claimed = {p for ps in parents.values() for p in ps}
    heads = sorted(set(revisions) - claimed)
    assert len(heads) == 1, (
        "alembic has more than one head, so `alembic upgrade head` cannot run and the "
        "backend container will not start: "
        + ", ".join(f"{h} ({revisions[h].name})" for h in heads)
        + ". Add a merge revision whose down_revision is the tuple of these."
    )


def test_every_parent_exists():
    """A down_revision pointing at a file somebody deleted or renamed breaks
    the walk just as badly, and reads as "multiple heads" too."""
    revisions, parents = _graph()
    for rev, ps in parents.items():
        for parent in ps:
            assert parent in revisions, (
                f"{revisions[rev].name} points at down_revision {parent}, which no file defines"
            )


def test_no_revision_id_twice():
    """A duplicate id cannot be seen in the graph above (the later file would
    win), so the ids are counted as they are written."""
    seen: dict[str, str] = {}
    for path in sorted(VERSIONS.glob("*.py")):
        rev = _REVISION.search(path.read_text(encoding="utf-8"))
        if rev is None:
            continue
        rid = _IDS.findall(rev.group(1))[0]
        assert rid not in seen, f"revision {rid} is defined twice: {seen[rid]} and {path.name}"
        seen[rid] = path.name
