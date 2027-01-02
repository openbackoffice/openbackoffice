"""A year's sheet filed again while the host is still uploading the last one.

Seen on 2027-01-01: 23 expenses in the ERP, 22 in the sheet, and the screen said
it was filed. Both versions share one job id, so the end of the first upload
removed the order for the second and its result marked the row as done.

The real backend half and the real host script run against each other here, with
an rclone that copies into a folder and can be held in the middle of an upload.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.accounting_filing import AccountingFiling
from app.services import accounting_filing as af
from tests.test_accounting_filing import UMBER_ROOT, no_filings_left_behind, outbox, roots  # noqa: F401
from tests.test_accounting_filing_host_script import SCRIPT

YEAR = 2033

pytestmark = pytest.mark.skipif(
    not SCRIPT.is_file(), reason="backend-only checkout: deploy/ is not here"
)


class Host:
    """The box: the script, and a folder that plays the cloud drive."""

    def __init__(self, tmp: Path, box: Path):
        self.box, self.drive, self.gate = box, tmp / "drive", tmp / "gate"
        self.drive.mkdir()
        self.rclone = tmp / "rclone"
        self.rclone.write_text(
            "#!/usr/bin/env bash\n"
            'cp "$2" "$DRIVE/${3##*/}.part"\n'          # what is read now is what arrives
            'if [ -d "$GATE" ]; then touch "$GATE/uploading"\n'
            '  while [ ! -e "$GATE/go" ]; do sleep 0.05; done; fi\n'
            '[ -z "$FAIL" ] || { echo "$FAIL" >&2; exit 1; }\n'
            'mv "$DRIVE/${3##*/}.part" "$DRIVE/${3##*/}"\n', encoding="utf-8")
        self.rclone.chmod(0o755)

    async def start(self, fail: str = ""):
        return await asyncio.create_subprocess_exec("bash", str(SCRIPT), env={
            **os.environ, "BF2_OUTBOX_DIR": str(self.box), "RCLONE_BIN": str(self.rclone),
            "DRIVE": str(self.drive), "GATE": str(self.gate), "FAIL": fail, "HOME": str(self.box),
            "BF2_FILING_ALLOWED_PREFIX": "onedrive:Company Documents/", "BF2_FILING_MAX_ATTEMPTS": "1",
        })

    async def run(self) -> None:
        assert await (await self.start()).wait() == 0

    async def run_overtaken_by(self, meanwhile, fail: str = "") -> None:
        """One run, with `meanwhile()` happening in the middle of its upload."""
        self.gate.mkdir()
        proc = await self.start(fail)
        for _ in range(200):
            if (self.gate / "uploading").exists():
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the upload never started")
        await meanwhile()
        (self.gate / "go").touch()
        assert await proc.wait() == 0
        (self.gate / "go").unlink()
        (self.gate / "uploading").unlink()
        self.gate.rmdir()

    def holds(self, name: str) -> bytes:
        return (self.drive / name).read_bytes()

    def job(self, filing_id: int) -> dict | None:
        path = self.box / "jobs" / f"{filing_id}.json"
        return json.loads(path.read_text()) if path.is_file() else None


@pytest.fixture
def host(tmp_path_factory, outbox) -> Host:  # noqa: F811
    return Host(tmp_path_factory.mktemp("host"), outbox)


@pytest.fixture(params=["expenses", "profit and loss"])
def sheet(request, fixture_session: AsyncSession, tenants, roots):  # noqa: F811
    """`await sheet(b"…")` files one version, the way the routes do it."""
    async def put(data: bytes) -> AccountingFiling:
        args = dict(tenant=tenants[0], year=YEAR, data=data, user_id=None)
        if request.param == "expenses":
            filing = await af.file_expense_sheet(fixture_session, **args)
        else:
            filing = await af.file_profit_loss_sheet(fixture_session, digest=data.hex(), **args)
        await fixture_session.commit()
        af.publish([filing])
        return filing
    return put


@pytest.mark.asyncio
async def test_a_version_filed_during_the_upload_still_arrives(fixture_session, sheet, host):
    filing = await sheet(b"22 expenses")
    name = filing.source

    await host.run_overtaken_by(lambda: sheet(b"23 expenses"))
    assert host.holds(name) == b"22 expenses"
    # Before anybody reads a filing: `sync()` would write a lost job again, but
    # only then, and the sheet is not to wait for somebody opening a page.
    assert (host.job(filing.id) or {}).get("revision") == filing.revision == 1
    await af.sync(fixture_session)
    await fixture_session.refresh(filing)
    assert filing.status == "queued", "the screen says filed, the folder holds the version before"
    assert host.job(filing.id), "the order for the newer version is gone"

    await host.run()
    assert host.holds(name) == b"23 expenses"
    await af.sync(fixture_session)
    await fixture_session.refresh(filing)
    assert filing.status == "filed"
    assert host.job(filing.id) is None and not list((host.box / "results").iterdir())
    assert not (host.box / "files" / str(filing.id)).exists()


@pytest.mark.asyncio
async def test_a_failure_of_the_version_before_is_not_the_newer_ones(fixture_session, sheet, host):
    filing = await sheet(b"22 expenses")
    await host.run_overtaken_by(lambda: sheet(b"23 expenses"), fail="i/o timeout")
    await af.sync(fixture_session)
    await fixture_session.refresh(filing)
    assert (filing.status, filing.error) == ("queued", None)
    await host.run()
    assert host.holds(filing.source) == b"23 expenses"


@pytest.mark.asyncio
async def test_a_result_read_after_the_next_version_leaves_its_file_alone(fixture_session, sheet, host):
    """The upload ended first, and nobody read its result until a newer version was filed."""
    filing = await sheet(b"22 expenses")
    await host.run()
    await sheet(b"23 expenses")
    await af.sync(fixture_session)
    await fixture_session.refresh(filing)
    assert filing.status == "queued"
    await host.run()
    assert host.holds(filing.source) == b"23 expenses"


@pytest.mark.asyncio
async def test_reading_a_result_waits_for_a_version_being_filed(
    fixture_session, session_factory, tenants, sheet, host,
):
    """Not committed yet, so its revision is not visible yet: reading the old
    result now would mark the row as filed and clear away the new bytes."""
    filing = await sheet(b"22 expenses")
    await host.run()
    kind = {"expense_sheet": af.file_expense_sheet, "profit_loss_sheet": af.file_profit_loss_sheet}[filing.kind]
    extra = {"digest": "x"} if filing.kind == "profit_loss_sheet" else {}
    async with session_factory() as other:
        newer = await kind(other, tenant=tenants[0], year=YEAR, data=b"23 expenses", user_id=None, **extra)
        reading = asyncio.create_task(af.sync(fixture_session))
        await asyncio.sleep(0.5)
        assert not reading.done(), "the result was taken in under the newer version"
        await other.commit()
        af.publish([newer])
        await reading
    await fixture_session.refresh(filing)
    assert filing.status == "queued"
    await host.run()
    assert host.holds(filing.source) == b"23 expenses"


@pytest.mark.asyncio
async def test_a_job_without_a_revision_is_finished_as_before(fixture_session, sheet, host):
    """What lies in the outbox on the day this is deployed."""
    filing = await sheet(b"22 expenses")
    filing.revision = 0
    fixture_session.add(filing)
    await fixture_session.commit()
    path = host.box / "jobs" / f"{filing.id}.json"
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "revision"}))
    await host.run()
    assert host.job(filing.id) is None
    await af.sync(fixture_session)
    await fixture_session.refresh(filing)
    assert filing.status == "filed"
