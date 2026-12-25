"""UPD-1: Settings → Instance → Updates.

The two lines that must hold: only an admin, and only from the LAN or the
tailnet — never through the public tunnel — can make the host run anything.
Everything else here is the bookkeeping that keeps the button honest (already
running, nothing to do, a host that is not listening).
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.core.database import get_session
from app.main import app
from tests.conftest import auth_headers

URL = "/api/v1/instance/updates"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _status(now: datetime, *, security=2, other=1, kernel=1, behind=3, apt_run=None,
            first_seen: datetime | None = None) -> dict:
    seen = _iso(first_seen or now)
    packages = (
        [{"name": f"libsec{i}", "from": "1", "to": "2", "kind": "security", "first_seen": seen} for i in range(security)]
        + [{"name": f"tool{i}", "from": "1", "to": "2", "kind": "other", "first_seen": seen} for i in range(other)]
        + [{"name": "linux-generic", "from": "6.8.0.147", "to": "6.8.0.149", "kind": "kernel", "first_seen": seen}] * kernel
    )
    return {
        "generated_at": _iso(now),
        "apt": {
            "ok": True, "packages": packages,
            "counts": {"security": security, "other": other, "kernel": kernel},
            "running_kernel": "6.8.0-147-generic", "newest_installed_kernel": "6.8.0-147-generic",
            "reboot_required": False, "reboot_required_by": [],
        },
        "bf2": {
            "ok": True, "error": None, "deployed": "a" * 40, "latest": "b" * 40, "behind": behind,
            "commits": [{"sha": "bbbbbbb", "date": _iso(now), "subject": "feat: something"}] * behind,
        },
        "runs": {"apt": {"state": apt_run, "log": []}, "bf2": {"state": None, "log": []}},
    }


@pytest.fixture
def updates_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "updates_path", str(tmp_path))
    return tmp_path


def _write_status(directory, status: dict) -> None:
    (directory / "status.json").write_text(json.dumps(status))


@pytest_asyncio.fixture
async def public_client(session_factory):
    """A client whose requests arrive from a PUBLIC address — what Caddy hands
    uvicorn for a request through the tunnel."""
    async def override_get_session():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = override_get_session
    transport = ASGITransport(app=app, client=("203.0.113.7", 40000))
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_not_configured(client, admin_user, monkeypatch):
    monkeypatch.setattr(settings, "updates_path", "")
    h = auth_headers(admin_user)
    r = await client.get(URL, headers=h)
    assert r.status_code == 200 and r.json()["configured"] is False
    r = await client.post(f"{URL}/apt", headers=h)
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_status_is_read(client, admin_user, updates_dir):
    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    body = (await client.get(URL, headers=auth_headers(admin_user))).json()
    assert body["configured"] and not body["stale"]
    assert (body["apt"]["security"], body["apt"]["other"], body["apt"]["kernel"]) == (2, 1, 1)
    assert body["bf2"]["behind"] == 3
    assert body["runs"]["apt"]["state"] == "idle"
    assert body["start_refused"] is None  # the test client is loopback


@pytest.mark.asyncio
async def test_old_status_is_stale(client, admin_user, updates_dir):
    _write_status(updates_dir, _status(datetime.now(timezone.utc) - timedelta(hours=4)))
    body = (await client.get(URL, headers=auth_headers(admin_user))).json()
    assert body["stale"] is True


@pytest.mark.asyncio
async def test_non_admin_is_refused(client, fern42_user, updates_dir):
    """`fern42_user` holds every module at manage — and is not an admin."""
    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    h = auth_headers(fern42_user)
    assert (await client.get(URL, headers=h)).status_code == 403
    assert (await client.post(f"{URL}/apt", headers=h)).status_code == 403
    assert not (updates_dir / "apt.request").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("target,filename", [("apt", "apt.request"), ("bf2", "deploy.request")])
async def test_lan_admin_writes_the_request(client, admin_user, updates_dir, target, filename):
    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    r = await client.post(f"{URL}/{target}", headers=auth_headers(admin_user))
    assert r.status_code == 202, r.text
    assert (updates_dir / filename).exists()
    assert r.json()["runs"][target]["state"] == "requested"
    # A second click while the first waits is refused, not queued.
    again = await client.post(f"{URL}/{target}", headers=auth_headers(admin_user))
    assert again.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["Cf-Connecting-Ip", "Cf-Ray"])
async def test_tunnel_header_refuses(client, admin_user, updates_dir, header):
    """Even from a private address: Cloudflare's header means "came through the tunnel"."""
    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    h = {**auth_headers(admin_user), header: "198.51.100.4"}
    r = await client.post(f"{URL}/apt", headers=h)
    assert r.status_code == 403
    assert not (updates_dir / "apt.request").exists()
    assert (await client.get(URL, headers=h)).json()["start_refused"]


@pytest.mark.asyncio
async def test_public_address_refuses(public_client, admin_user, updates_dir):
    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    h = auth_headers(admin_user)
    r = await public_client.post(f"{URL}/bf2", headers=h)
    assert r.status_code == 403
    assert not (updates_dir / "deploy.request").exists()
    body = (await public_client.get(URL, headers=h)).json()
    assert body["start_refused"] and body["configured"]  # reading is fine, starting is not


@pytest.mark.asyncio
async def test_running_blocks_and_a_dead_run_does_not(client, admin_user, updates_dir):
    now = datetime.now(timezone.utc)
    h = auth_headers(admin_user)
    running = {"state": "running", "started_at": _iso(now - timedelta(minutes=2)),
               "finished_at": None, "exit_code": None}
    _write_status(updates_dir, _status(now, apt_run=running))
    assert (await client.get(URL, headers=h)).json()["runs"]["apt"]["state"] == "running"
    assert (await client.post(f"{URL}/apt", headers=h)).status_code == 409

    # Started two hours ago and never finished: the run died (power, OOM). It
    # must not hold the button for ever.
    dead = {**running, "started_at": _iso(now - timedelta(hours=2))}
    _write_status(updates_dir, _status(now, apt_run=dead))
    assert (await client.get(URL, headers=h)).json()["runs"]["apt"]["state"] == "failed"
    assert (await client.post(f"{URL}/apt", headers=h)).status_code == 202


@pytest.mark.asyncio
async def test_deploy_state_is_read_from_its_own_file(client, admin_user, updates_dir):
    """The bf2 runner writes next to the request; the page must see it before
    the next status.json, because the deploy restarts this very process."""
    now = datetime.now(timezone.utc)
    _write_status(updates_dir, _status(now))
    (updates_dir / "deploy-state.json").write_text(json.dumps({
        "state": "running", "started_at": _iso(now), "finished_at": None,
        "exit_code": None, "from": "aaaaaaa", "to": None,
    }))
    body = (await client.get(URL, headers=auth_headers(admin_user))).json()
    assert body["runs"]["bf2"]["state"] == "running"


@pytest.mark.asyncio
async def test_nothing_to_do_is_refused(client, admin_user, updates_dir):
    h = auth_headers(admin_user)
    _write_status(updates_dir, _status(datetime.now(timezone.utc), security=0, other=0, kernel=1, behind=0))
    r = await client.post(f"{URL}/apt", headers=h)
    assert r.status_code == 409 and "kernel" in r.json()["detail"].lower()
    assert (await client.post(f"{URL}/bf2", headers=h)).status_code == 409


@pytest.mark.asyncio
async def test_unanswered_request_says_so(client, admin_user, updates_dir):
    """A request nobody picks up means the host units are not installed — the
    page must say that rather than show "requested" for ever."""
    import os
    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    req = updates_dir / "apt.request"
    req.write_text("{}")
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).timestamp()
    os.utime(req, (old, old))
    body = (await client.get(URL, headers=auth_headers(admin_user))).json()
    assert body["runs"]["apt"]["state"] == "not_picked_up"
    # …and it does not block a new attempt.
    assert (await client.post(f"{URL}/apt", headers=auth_headers(admin_user))).status_code == 202


# ── The bell (UPD-1 feedback round, the operator 2026-11-01) ───────────────────────

BELL = "/api/v1/notifications"


def _updates_feed(body: dict) -> dict | None:
    return next((s for s in body["sources"] if s["key"] == "updates"), None)


@pytest.mark.asyncio
async def test_bell_shows_updates_to_an_admin(client, admin_user, updates_dir):
    now = datetime.now(timezone.utc)
    _write_status(updates_dir, _status(now, security=2, other=1, behind=3))
    feed = _updates_feed((await client.get(BELL, headers=auth_headers(admin_user))).json())
    assert feed and feed["available"]
    by_key = {i["key"]: i for i in feed["items"]}
    assert by_key["updates:apt"]["title"] == "3 operating system updates available"
    assert by_key["updates:apt"]["severity"] == "warn"  # security among them
    assert by_key["updates:bf2"]["title"] == "OpenBackoffice: 3 new changes on main"
    assert all(i["url"] == "/settings/instance" for i in feed["items"])
    # The kernel is not a bell line: it is not something to act on from a desk.
    assert not any("kernel" in i["title"].lower() for i in feed["items"])


@pytest.mark.asyncio
async def test_bell_time_is_first_seen_not_the_hourly_status(client, admin_user, updates_dir):
    """Otherwise the same pending packages would mark the bell unread every hour."""
    now = datetime.now(timezone.utc)
    seen = now - timedelta(days=2)
    _write_status(updates_dir, _status(now, security=0, other=1, behind=0, first_seen=seen))
    feed = _updates_feed((await client.get(BELL, headers=auth_headers(admin_user))).json())
    item = next(i for i in feed["items"] if i["key"] == "updates:apt")
    assert item["since"].startswith(seen.strftime("%Y-%m-%dT%H:%M"))
    assert item["severity"] == "info"


@pytest.mark.asyncio
async def test_bell_says_when_a_run_failed(client, admin_user, updates_dir):
    now = datetime.now(timezone.utc)
    failed = {"state": "failed", "started_at": _iso(now), "finished_at": _iso(now), "exit_code": 100}
    _write_status(updates_dir, _status(now, apt_run=failed))
    feed = _updates_feed((await client.get(BELL, headers=auth_headers(admin_user))).json())
    assert any(i["key"] == "updates:apt-failed" and i["severity"] == "warn" for i in feed["items"])


@pytest.mark.asyncio
async def test_bell_and_its_settings_do_not_offer_updates_to_non_admins(
    client, admin_user, tenants, updates_dir
):
    """Not even as "not available": there is no module a non-admin could be given."""
    from app.core.permissions import MODULES
    from tests.conftest import create_user_with_modules

    _write_status(updates_dir, _status(datetime.now(timezone.utc)))
    umber, fern42 = tenants
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id, "upd1-bell-user@example.com",
        modules={m: "manage" for m in MODULES}, tenant_ids=[umber.id, fern42.id],
    )
    assert _updates_feed((await client.get(BELL, headers=headers)).json()) is None
    settings_body = (await client.get(f"{BELL}/settings", headers=headers)).json()
    assert "updates" not in [s["key"] for s in settings_body["sources"]]

    # Saving their (update-less) choice must not store "updates" as switched off:
    # promoted to admin later, they would find it silently muted (FB9-1).
    shown = [s["key"] for s in settings_body["sources"]]
    r = await client.put(f"{BELL}/settings", headers=headers, json={"sources": shown, "digest": "off"})
    assert r.status_code == 200, r.text
    from app.models.user import User
    from sqlmodel import select
    from app.core import database
    async with database.AsyncSessionLocal() as s:
        user = (await s.exec(select(User).where(User.email == "upd1-bell-user@example.com"))).first()
        assert "updates" not in (user.notification_sources_off or [])
