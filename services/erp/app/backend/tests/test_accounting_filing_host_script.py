"""The retry budget of `deploy/bf2-accounting-filing.sh` (EXP-1c, 2026-12-13).

WHY THIS RUNS THE SCRIPT INSTEAD OF READING IT
----------------------------------------------
The thing that was wrong on 2026-12-11 was not a sentence in the script, it
was its arithmetic: five tries at one a minute, against an OneDrive lock that
lasted ninety. A test that greps for `MAX_ATTEMPTS=8` would pass over a
`due_now` that never says no, which is the half that turns eight tries into
eight minutes.

So the script is executed with a fake `rclone` that always fails, and what is
measured is WHEN it gets called. The same pattern the SAFE-1b arming tests
use (`tests/test_instance_arming.py`), and the reason is the same: a host
script is the one kind of code in this repo that nothing else exercises.

The clock is not moved. The ladder is walked by backdating the attempts file,
which is precisely the input `due_now` reads, so the arithmetic under test is
the real one.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.repo_root import REPO

SCRIPT = REPO / "deploy" / "bf2-accounting-filing.sh"

#: The decision, written out rather than imported from the script: the gap
#: after n failed tries, in minutes. Seven gaps between eight tries is
#: 1+2+4+8+16+32+60 = 123 minutes, which is the budget the operator chose on
#: 2026-12-13 ("wachsender Abstand bis etwa eine Stunde"). If the script ever
#: disagrees with this list, one of the two is wrong and the test says which.
LADDER = {1: 1, 2: 2, 3: 4, 4: 8, 5: 16, 6: 32, 7: 60, 8: 60}

TARGET = (
    "onedrive:Company Documents/Umber Works/Accounting/2026/Expenses_2026.xlsx"
)

pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file(), reason="backend-only checkout: deploy/ is not here"
)


@pytest.fixture
def outbox(tmp_path: Path) -> Path:
    """An outbox holding exactly one `replace` job for the year's sheet.

    `replace` on purpose: it is the action the sheet uses, the one the lock of
    2026-12-11 hit, and the only one that reaches rclone without listing the
    target folder first, so the fake below needs to answer one command.
    """
    box = tmp_path / "outbox"
    (box / "jobs").mkdir(parents=True)
    (box / "files" / "1").mkdir(parents=True)
    (box / "files" / "1" / "Expenses_2026.xlsx").write_bytes(b"PK\x03\x04 not really")
    (box / "jobs" / "1.json").write_text(json.dumps({
        "id": 1, "action": "replace", "source": "Expenses_2026.xlsx", "target": TARGET,
    }), encoding="utf-8")
    return box


@pytest.fixture
def fake_rclone(tmp_path: Path) -> Path:
    """An rclone that records being called and always fails.

    The failure text comes from the environment, so the same binary plays a
    lock and a timeout without two scripts drifting apart.
    """
    path = tmp_path / "rclone"
    path.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >> "$RCLONE_CALLS"\n'
        'printf "%s\\n" "$FAKE_RCLONE_ERROR" >&2\n'
        "exit 1\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _env(
    outbox: Path, fake_rclone: Path, *, error: str, max_attempts: int | None = None
) -> dict:
    """`max_attempts=None` leaves the script on its OWN default.

    Which is the point for the budget test: an override in the environment
    would let somebody set the default back to five and keep every test green,
    and five was the bug.
    """
    env = dict(os.environ)
    env.update({
        "BF2_OUTBOX_DIR": str(outbox),
        "RCLONE_BIN": str(fake_rclone),
        "RCLONE_CALLS": str(outbox.parent / "calls.log"),
        "FAKE_RCLONE_ERROR": error,
        # The re-exec through flock carries the environment, but not a lock
        # left behind by a previous run in the same tmp dir.
        "HOME": str(outbox.parent),
        # Said here, not left to the script's default: that one names the
        # folder of the installation it was written for.
        "BF2_FILING_ALLOWED_PREFIX": "onedrive:Company Documents/",
    })
    env.pop("BF2_FILING_MAX_ATTEMPTS", None)
    env.pop("BF2_FILING_BACKOFF_CAP_MINUTES", None)
    if max_attempts is not None:
        env["BF2_FILING_MAX_ATTEMPTS"] = str(max_attempts)
    return env


def _run(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(SCRIPT)], capture_output=True, text=True, env=env,
    )


def _calls(env: dict) -> int:
    log = Path(env["RCLONE_CALLS"])
    return len(log.read_text(encoding="utf-8").splitlines()) if log.is_file() else 0


def _attempts(outbox: Path) -> tuple[int, int, int]:
    n, first, last = outbox.joinpath("attempts", "1").read_text().split()[:3]
    return int(n), int(first), int(last)


def _backdate(outbox: Path, minutes: int) -> None:
    """Pretend the last try was `minutes` ago, the one input `due_now` reads."""
    n, first, last = _attempts(outbox)
    outbox.joinpath("attempts", "1").write_text(
        f"{n} {first - minutes * 60} {last - minutes * 60}\n", encoding="utf-8"
    )


def _result(outbox: Path) -> dict | None:
    path = outbox / "results" / "1.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


# ── The budget ───────────────────────────────────────────────────────────────

def test_a_refused_job_is_not_tried_again_the_very_next_minute(outbox, fake_rclone):
    """The old behaviour, and the whole bug: the timer fires every minute, so
    without a gap the five tries were spent in five minutes.

    What is asserted is that rclone is NOT called a second time, not merely
    that the job survives. A run that calls OneDrive and ignores the answer
    spends the budget just the same.
    """
    env = _env(outbox, fake_rclone, error="423 Locked: resourceLocked")
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert _calls(env) == 1
    assert _attempts(outbox)[0] == 1

    # The next minute, and the one after.
    _run(env)
    _run(env)
    assert _calls(env) == 1, "the job was tried again without waiting"
    assert _attempts(outbox)[0] == 1, "a run that did nothing still counted a try"
    assert _result(outbox) is None, "given up while the gap had not elapsed"
    assert (outbox / "jobs" / "1.json").is_file()


@pytest.mark.parametrize("n", sorted(LADDER))
def test_the_gap_after_each_failed_try_is_the_one_that_was_decided(n, outbox, fake_rclone):
    """Both sides of every rung: one minute short is too early, the gap itself
    is due. Off by one in either direction is a different budget."""
    env = _env(outbox, fake_rclone, error="connection reset by peer", max_attempts=99)
    # Get the counter to n, jumping each gap. Backdating BEFORE the run, never
    # after: a backdate after the last run would leave the clock a day in the
    # past, and every rung below would then read as due no matter what the
    # script does. (Measured: that is what the first version of this test did,
    # and it failed on all eight rungs against a correct script.)
    for i in range(n):
        if i:
            _backdate(outbox, 24 * 60)
        _run(env)
    assert _attempts(outbox)[0] == n
    before = _calls(env)

    gap = LADDER[n]
    _backdate(outbox, gap - 1)
    _run(env)
    assert _calls(env) == before, f"tried after {gap - 1} min, the gap is {gap}"

    _backdate(outbox, 1)  # now the full gap has passed
    _run(env)
    assert _calls(env) == before + 1, f"not tried after the full {gap} min"


def test_the_whole_budget_is_about_two_hours_and_then_it_gives_up(outbox, fake_rclone):
    """Eight tries over the ladder, and the sum is what the comment claims.

    The number matters because it was chosen against a measurement: OneDrive
    held the sheet for ninety minutes on 2026-12-11, so a budget has to be
    longer than that or the next identical lock ends the same way.

    Runs on the script's OWN default, with no `BF2_FILING_MAX_ATTEMPTS` in the
    environment, so this is the only test that can tell a default of five from
    a default of eight.
    """
    env = _env(outbox, fake_rclone, error="423 Locked: resourceLocked")
    assert "BF2_FILING_MAX_ATTEMPTS" not in env
    spent = 0
    for n in range(1, 9):
        _run(env)
        assert _calls(env) == n, f"try {n} did not reach OneDrive"
        if n < 8:
            assert _result(outbox) is None, f"gave up after {n} of 8 tries"
            _backdate(outbox, LADDER[n])
            spent += LADDER[n]

    assert spent == 123, spent
    assert spent > 90, "shorter than the lock this budget was measured against"
    result = _result(outbox)
    assert result is not None, "eight tries and still no answer for the ERP"
    assert result["status"] == "failed"
    # And it is off the queue, so the next minute does not start over.
    assert not (outbox / "jobs" / "1.json").is_file()
    assert not (outbox / "attempts" / "1").is_file()


# ── The sentence on the screen ───────────────────────────────────────────────

def test_a_locked_file_is_reported_as_a_file_somebody_has_to_close(outbox, fake_rclone):
    """The error the ERP shows is the only thing a person sees, and for a lock
    the step that clears it is nowhere in the API text.

    the operator reproduced it on 2026-12-13 by leaving the sheet open in Excel: the
    filing reported the lock, and after closing the file "Try again" went
    straight through. That is the sentence, and there is no code path that
    replaces it: 423 refuses a rename exactly as it refuses a write, so
    uploading under a helper name and renaming it into place cannot work.
    """
    env = _env(outbox, fake_rclone, error="423 Locked: resourceLocked", max_attempts=2)
    _run(env)
    _backdate(outbox, LADDER[1])
    _run(env)

    error = (_result(outbox) or {})["error"]
    assert "Excel" in error, error
    assert "Close it" in error, error
    assert "Try again" in error, error
    # It does not lead with the API code, which is where people stop reading.
    assert not error.startswith("423")
    assert "resourceLocked" not in error
    for dash in ("—", "–"):
        assert dash not in error


def test_a_network_error_is_not_reported_as_a_lock(outbox, fake_rclone):
    """The other half of the classification. Telling somebody to close a file
    in Excel when the box lost its connection sends them looking for a window
    that is not open, and the real cause goes unread.
    """
    env = _env(
        outbox, fake_rclone,
        error="Failed to copy: Post dial tcp: i/o timeout after 423 bytes",
        max_attempts=2,
    )
    _run(env)
    _backdate(outbox, LADDER[1])
    _run(env)

    error = (_result(outbox) or {})["error"]
    assert "Excel" not in error, error
    assert "tries" in error and "minutes" in error, error
    assert "i/o timeout" in error, error


def test_an_attempts_file_from_the_old_version_is_due_at_once(outbox, fake_rclone):
    """The state of the box on the day this is deployed: a job mid-ladder with
    an attempts file holding one bare number and no timestamps.

    It has to be tried, not frozen. An upgrade that strands the jobs already
    in the outbox is an upgrade that breaks exactly the case it was written
    for, and nobody would see it: the screen says "Queued".
    """
    env = _env(outbox, fake_rclone, error="423 Locked: resourceLocked")
    (outbox / "attempts").mkdir(parents=True, exist_ok=True)
    (outbox / "attempts" / "1").write_text("3\n", encoding="utf-8")

    _run(env)
    assert _calls(env) == 1, "a job from the old format was left waiting forever"
    # And it is now carrying the new three-number form, counting on from 3.
    n, first, last = _attempts(outbox)
    assert n == 4
    assert first > 0 and last > 0


# ── Which folders it may write into ──────────────────────────────────────────

def _retarget(outbox: Path, target: str) -> None:
    job = outbox / "jobs" / "1.json"
    data = json.loads(job.read_text(encoding="utf-8"))
    data["target"] = target
    job.write_text(json.dumps(data), encoding="utf-8")


FOLDERS = "onedrive:Books/Acme\nnas:/volume1/books/Beta\n/srv/books/Gamma\n"


@pytest.mark.parametrize("target", [
    "onedrive:Books/Acme/2026/Expenses_2026.xlsx",
    "nas:/volume1/books/Beta/2026/Expenses_2026.xlsx",
    "/srv/books/Gamma/2026/Expenses_2026.xlsx",
])
def test_every_folder_on_the_list_is_filed_into(target, outbox, fake_rclone):
    """One folder per company, each on a storage of its own."""
    env = _env(outbox, fake_rclone, error="timeout")
    env["BF2_FILING_ALLOWED_FOLDERS"] = FOLDERS
    _retarget(outbox, target)
    _run(env)
    assert _calls(env) == 1, "an allowed folder was refused"


@pytest.mark.parametrize("folders, target", [
    # Next to an allowed folder, and starting with its name.
    (FOLDERS, "onedrive:Books/Acme Two/2026/Expenses_2026.xlsx"),
    (FOLDERS, "onedrive:Private/2026/Expenses_2026.xlsx"),
    (FOLDERS, "onedrive:Books/Acme/../Private/Expenses_2026.xlsx"),
    # An empty list allows nothing, and does not fall back to the default.
    ("", TARGET),
    # A whole drive or the whole disk is not a folder.
    ("onedrive:", "onedrive:Private/Expenses_2026.xlsx"),
    ("/", "/etc/Expenses_2026.xlsx"),
])
def test_anything_else_is_refused_without_touching_the_storage(
    folders, target, outbox, fake_rclone
):
    env = _env(outbox, fake_rclone, error="timeout")
    env["BF2_FILING_ALLOWED_FOLDERS"] = folders
    _retarget(outbox, target)
    _run(env)
    assert _calls(env) == 0, "rclone was called for a folder nobody allowed"
    result = _result(outbox) or {}
    assert result["status"] == "failed"
    assert "Connect the folder on the server" in result["error"]


def test_without_a_list_the_single_prefix_still_decides(outbox, fake_rclone):
    """The box that was set up before the list existed keeps its behaviour."""
    env = _env(outbox, fake_rclone, error="timeout")
    env.pop("BF2_FILING_ALLOWED_FOLDERS", None)
    _run(env)
    assert _calls(env) == 1
