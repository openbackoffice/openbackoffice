"""Session 24-PRE-2 — the backup panel reads a file it does not write.

The producer is `deploy/bf2-backup-db.sh` on the host; these tests pin the
CONSUMER against the shape that script actually emits. The sample below was
copied from a real run on the the production box (2026-08-02, against the live database
and artefact tree) rather than invented here — a fixture that agrees with my
assumptions and not with the script would test nothing.
"""
import json

import pytest
from httpx import AsyncClient

from app.services import backup_status
from tests.conftest import auth_headers

# Trimmed from the real output; the numbers are the ones that run produced.
REAL_SAMPLE = {
    "schema": 1,
    "ran_at": 1785699090,
    "outcome": "ok",
    "warnings": 0,
    "encryption": True,
    "retain_days": 7,
    "chains": {
        "database": {
            "present": True, "file": "2026-08-02.sql.gz.age",
            "at": 1785699090, "bytes": 4925022, "encrypted": True,
        },
        "artefacts": {
            "present": True, "file": "2026-08-02.tar.gz.age",
            "at": 1785699090, "bytes": 22834493, "encrypted": True,
        },
        "intake": {
            "present": True, "file": "2026-08-02.tar.gz.age",
            "at": 1785699090, "bytes": 534892, "encrypted": True,
        },
        "secrets": {
            "present": True, "file": "2026-08-02.env.age",
            "at": 1785699090, "bytes": 553, "encrypted": True,
        },
    },
}


# NIGHT-2 (2026-11-08): the artefact row since the weekly full + nightly diff.
# Verbatim from `bf2-backup-db.sh` run on the the test box against its own stack (full,
# then two diffs the same day) — the same rule as above: the producer's real
# output, not a shape typed from memory.
REAL_SAMPLE_NIGHT2 = json.loads(
    '{"schema":1,"ran_at":1794142146,"outcome":"ok","warnings":0,"encryption":true,'
    '"retain_days":7,"chains":{"database":{"present":true,"file":"2026-11-08.sql.gz.age",'
    '"at":1794142146,"bytes":40077,"encrypted":true},"artefacts":{"present":true,'
    '"file":"2026-11-08.diff-2026-11-08.tar.gz.age","at":1794142146,"bytes":301327,'
    '"encrypted":true,"kind":"diff","base":{"file":"2026-11-08.tar.gz.age",'
    '"at":1794142138,"bytes":403837,"encrypted":true}},"intake":{"present":false},'
    '"secrets":{"present":true,"file":"2026-11-08.env.age","at":1794142146,"bytes":217,'
    '"encrypted":true}}}'
)


@pytest.fixture
def status_dir(tmp_path, monkeypatch):
    from app.core import config

    monkeypatch.setattr(config.settings, "ops_status_path", str(tmp_path))
    return tmp_path


def _write(status_dir, payload):
    (status_dir / backup_status.STATUS_FILENAME).write_text(
        json.dumps(payload), encoding="utf-8"
    )


def test_no_path_configured_says_so_rather_than_looking_healthy(monkeypatch):
    """A development copy has no chain. It must not render as a green tick, and
    it must not render as a failure either — neither is true."""
    from app.core import config

    monkeypatch.setattr(config.settings, "ops_status_path", "")
    status = backup_status.read()
    assert status.available is False
    assert "no backup chain" in status.detail


def test_missing_file_is_distinct_from_stale(status_dir):
    """"We have not heard from it" and "we heard from it and it was old" call
    for different reactions, so they are different states."""
    status = backup_status.read()
    assert status.available is False
    assert "has not reported yet" in status.detail


def test_the_real_sample_parses(status_dir):
    _write(status_dir, REAL_SAMPLE)
    status = backup_status.read()
    assert status.available is True
    assert status.outcome == "ok"
    assert status.encryption is True
    assert status.retain_days == 7
    assert [c.key for c in status.chains] == [
        "database", "artefacts", "intake", "secrets"
    ]
    db = status.chains[0]
    assert db.present and db.encrypted and db.bytes == 4925022
    assert db.label == "Database dump"


def test_a_diff_restore_point_names_its_full(status_dir):
    """NIGHT-2: a diff is only half a restore point. The panel has to be able
    to say which full it needs and how old that is — the 300 KB diff alone
    would make a week-old 400 MB full invisible."""
    _write(status_dir, REAL_SAMPLE_NIGHT2)
    art = next(c for c in backup_status.read().chains if c.key == "artefacts")
    assert art.kind == "diff"
    assert art.file == "2026-11-08.diff-2026-11-08.tar.gz.age"
    assert art.bytes == 301327
    assert art.base_file == "2026-11-08.tar.gz.age"
    assert art.base_bytes == 403837
    assert art.base_at is not None and int(art.base_at.timestamp()) == 1794142138


def test_a_pre_night2_status_has_no_kind(status_dir):
    """A status file written before the deploy (or by a box that never got it)
    has neither key. That must read as "not reported", not as a full."""
    _write(status_dir, REAL_SAMPLE)
    art = next(c for c in backup_status.read().chains if c.key == "artefacts")
    assert art.kind is None
    assert art.base_file is None and art.base_at is None


def test_an_unknown_kind_is_not_passed_through(status_dir):
    odd = json.loads(json.dumps(REAL_SAMPLE_NIGHT2))
    odd["chains"]["artefacts"]["kind"] = "incremental"
    odd["chains"]["artefacts"]["base"] = "not-a-dict"
    _write(status_dir, odd)
    art = next(c for c in backup_status.read().chains if c.key == "artefacts")
    assert art.kind is None
    assert art.base_file is None


def test_an_old_run_reads_as_stale(status_dir):
    """48 hours, not 24: the box is off overnight and one missed evening is a
    power cut, not a broken backup."""
    old = json.loads(json.dumps(REAL_SAMPLE))
    ancient = REAL_SAMPLE["ran_at"] - 10 * 24 * 3600
    old["ran_at"] = ancient
    for chain in old["chains"].values():
        chain["at"] = ancient
    _write(status_dir, old)
    assert all(c.stale for c in backup_status.read().chains)


def test_a_missing_chain_is_not_stale_by_accident(status_dir):
    """`present: false` and "48 hours old" are different sentences. Both end up
    flagged, but the panel must say which."""
    partial = json.loads(json.dumps(REAL_SAMPLE))
    partial["chains"]["intake"] = {"present": False}
    _write(status_dir, partial)
    intake = next(c for c in backup_status.read().chains if c.key == "intake")
    assert intake.present is False
    assert intake.at is None
    assert intake.stale is True  # unknown age counts as stale, not as fresh


def test_a_corrupt_file_cannot_take_the_settings_screen_down(status_dir):
    """Reporting is not allowed to be the thing that breaks."""
    (status_dir / backup_status.STATUS_FILENAME).write_text("{ truncated", encoding="utf-8")
    status = backup_status.read()
    assert status.available is False
    assert "could not be read" in status.detail


@pytest.mark.asyncio
async def test_endpoint_serves_the_panel_shape(
    client: AsyncClient, admin_user, status_dir
):
    _write(status_dir, REAL_SAMPLE)
    r = await client.get("/api/v1/settings/backup-status", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert body["stale_after_hours"] == backup_status.STALE_AFTER_HOURS
    assert len(body["chains"]) == 4
    # Nothing that could be fetched or decrypted: no path, no key, no download.
    # Asserted rather than assumed, because the backup IS the whole database and
    # a field added later would leak it through a screen nobody re-reads.
    serialised = r.text.lower()
    for forbidden in ("/home/", "age-secret", "recipient", "password", "secret_key"):
        assert forbidden not in serialised


@pytest.mark.asyncio
async def test_endpoint_serves_the_diff_and_its_base(
    client: AsyncClient, admin_user, status_dir
):
    _write(status_dir, REAL_SAMPLE_NIGHT2)
    r = await client.get("/api/v1/settings/backup-status", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    art = next(c for c in r.json()["chains"] if c["key"] == "artefacts")
    assert art["kind"] == "diff"
    assert art["base_file"] == "2026-11-08.tar.gz.age"
    assert art["base_bytes"] == 403837
    assert art["base_at"] is not None
    db = next(c for c in r.json()["chains"] if c["key"] == "database")
    assert db["kind"] is None and db["base_file"] is None


@pytest.mark.asyncio
async def test_backup_status_is_admin_only(client: AsyncClient, fern42_user, status_dir):
    _write(status_dir, REAL_SAMPLE)
    r = await client.get("/api/v1/settings/backup-status", headers=auth_headers(fern42_user))
    assert r.status_code == 403, r.text
