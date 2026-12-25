"""BOT-1a (D198) — pairing a messenger account, and what the bot may then read.

What carries the weight here, in the order of the blueprint's gates:

1. **The bot never sees more than the user in the UI.** It reads with a `bot`
   token that resolves to the user's own row, so the module and company axes
   apply unchanged. Measured per route the bot uses, with a user who lacks the
   module: 403, never "fewer rows" (`test_bot_token_gets_403_per_missing_module`).
2. **Tenant isolation through the token** (`test_bot_token_sees_only_the_users_companies`).
3. **Revocation is immediate**: the next call with the token is a 401.
4. **Unarmed means silent**: no pairing code and no pairing while the
   `messenger` channel is not armed on this machine; the heartbeat says so.
"""
from datetime import datetime, timedelta

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.services import instance_arming, messenger_presence
from tests.conftest import auth_headers, create_user_via_api, create_user_with_modules
from tests.repo_root import REPO

SECRET = "s" * 48
BOT = {"X-Messenger-Secret": SECRET}


@pytest.fixture(autouse=True)
def bot_installed(monkeypatch):
    monkeypatch.setattr(settings, "messenger_bot_secret", SECRET)
    messenger_presence.reset()
    yield
    messenger_presence.reset()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def heartbeat(client: AsyncClient, **over) -> dict:
    body = {"messenger": "telegram", "token_present": True, "connected": True,
            "username": "probe_bot", "last_error": ""}
    body.update(over)
    r = await client.post("/api/v1/messenger/heartbeat", headers=BOT, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def pairing_code(client: AsyncClient, headers: dict) -> str:
    r = await client.post("/api/v1/messenger/pairing-codes", headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["code"]


async def pair(client: AsyncClient, code: str, account: str = "1001", display: str = "@probe"):
    return await client.post("/api/v1/messenger/pair", headers=BOT, json={
        "code": code, "messenger": "telegram", "account_id": account,
        "chat_id": account, "display": display,
    })


async def paired_token(client: AsyncClient, headers: dict, account: str) -> str:
    r = await pair(client, await pairing_code(client, headers), account=account)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def disarm_messenger() -> None:
    state = instance_arming.get_state()
    channels = {k: v for k, v in state["channels"].items() if k != "messenger"}
    instance_arming.set_state({**state, "channels": channels})


# ── The bot process and its secret ───────────────────────────────────────────

async def test_machine_routes_need_the_secret(client: AsyncClient):
    body = {"messenger": "telegram", "token_present": True}
    assert (await client.post("/api/v1/messenger/heartbeat", json=body)).status_code == 401
    r = await client.post("/api/v1/messenger/heartbeat",
                          headers={"X-Messenger-Secret": "t" * 48}, json=body)
    assert r.status_code == 401
    r = await client.post("/api/v1/messenger/pair", headers={"X-Messenger-Secret": "nope"}, json={
        "code": "x" * 43, "messenger": "telegram", "account_id": "1", "chat_id": "1"})
    assert r.status_code == 401


async def test_machine_routes_are_404_without_a_bot(client: AsyncClient, monkeypatch):
    monkeypatch.setattr(settings, "messenger_bot_secret", "")
    r = await client.post("/api/v1/messenger/heartbeat", headers=BOT,
                          json={"messenger": "telegram", "token_present": True})
    assert r.status_code == 404


async def test_heartbeat_answers_armed_and_timezone(client: AsyncClient):
    out = await heartbeat(client)
    assert out["armed"] is True
    assert out["timezone"]
    disarm_messenger()
    assert (await heartbeat(client))["armed"] is False


async def test_heartbeat_follows_strict_arming_even_in_observe_mode(client: AsyncClient, monkeypatch):
    """Observe mode lets other channels through with a log line. The bot must
    not: unarmed is silent, whatever ARMING_ENFORCE says."""
    monkeypatch.setattr(settings, "arming_enforce", False)
    disarm_messenger()
    assert (await heartbeat(client))["armed"] is False


# ── Pairing ──────────────────────────────────────────────────────────────────

async def test_pairing_gives_a_token_that_reads_as_the_user(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id, "bot_pair_ok@example.com",
        {"contacts": "manage"},
    )
    await heartbeat(client)
    r = await client.post("/api/v1/messenger/pairing-codes", headers=headers)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["link"] == f"https://t.me/probe_bot?start={body['code']}"
    assert body["qr_svg"].startswith("<?xml") or "<svg" in body["qr_svg"]

    paired = await pair(client, body["code"], account="2001")
    assert paired.status_code == 200, paired.text
    token = paired.json()["token"]
    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.status_code == 200
    assert me.json()["email"] == "bot_pair_ok@example.com"
    # The module LIST is the user's (it says "manage"); the cap at view lives in
    # `Permissions.has` and in `token_may_write`, not in this dict. Writing is
    # held by `test_bot_token_writes_nothing`.
    assert set(me.json()["modules"]) == {"contacts"}

    listed = await client.get("/api/v1/messenger/bindings", headers=headers)
    assert [b["display"] for b in listed.json()] == ["@probe"]


async def test_a_code_works_once(client: AsyncClient, admin_user):
    code = await pairing_code(client, auth_headers(admin_user))
    assert (await pair(client, code, account="2002")).status_code == 200
    again = await pair(client, code, account="2003")
    assert again.status_code == 400


async def test_only_the_newest_code_works(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    old = await pairing_code(client, headers)
    new = await pairing_code(client, headers)
    assert (await pair(client, old, account="2004")).status_code == 400
    assert (await pair(client, new, account="2004")).status_code == 200


async def test_an_expired_code_is_refused(client: AsyncClient, admin_user, fixture_session):
    from sqlmodel import select
    from app.core.security import hash_reset_token
    from app.models.messenger import MessengerPairingCode

    code = await pairing_code(client, auth_headers(admin_user))
    row = (await fixture_session.exec(
        select(MessengerPairingCode).where(MessengerPairingCode.code_hash == hash_reset_token(code))
    )).one()
    row.expires_at = datetime.utcnow() - timedelta(seconds=1)
    fixture_session.add(row)
    await fixture_session.commit()
    assert (await pair(client, code, account="2005")).status_code == 400


async def test_unarmed_refuses_codes_and_pairing(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    code = await pairing_code(client, headers)  # made while armed
    disarm_messenger()
    assert (await client.post("/api/v1/messenger/pairing-codes", headers=headers)).status_code == 409
    assert (await pair(client, code, account="2006")).status_code == 409


async def test_pairing_routes_refuse_tokens(client: AsyncClient, admin_user):
    """A lost phone's token must not mint a code for another phone, nor see or
    hide its own binding."""
    token = await paired_token(client, auth_headers(admin_user), account="2007")
    for method, path in (("POST", "/api/v1/messenger/pairing-codes"),
                         ("GET", "/api/v1/messenger/bindings"),
                         ("GET", "/api/v1/messenger/status")):
        r = await client.request(method, path, headers=bearer(token))
        assert r.status_code == 403, (path, r.text)


async def test_admins_cannot_issue_bot_tokens_by_hand(client: AsyncClient, admin_user):
    r = await client.post("/api/v1/api-tokens", headers=auth_headers(admin_user),
                          json={"user_id": admin_user.id, "label": "x", "scope": "bot"})
    assert r.status_code == 400


async def test_a_user_without_modules_gets_no_code(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id, "bot_no_modules@example.com", {},
    )
    assert (await client.post("/api/v1/messenger/pairing-codes", headers=headers)).status_code == 409


async def test_an_account_bound_to_someone_else_is_refused(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    other = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id, "bot_second@example.com", {"contacts": "view"},
    )
    await paired_token(client, auth_headers(admin_user), account="2008")
    r = await pair(client, await pairing_code(client, other), account="2008")
    assert r.status_code == 409


async def test_pairing_again_replaces_the_old_token(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    first = await paired_token(client, headers, account="2009")
    second = await paired_token(client, headers, account="2009")
    assert (await client.get("/api/v1/auth/me", headers=bearer(first))).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=bearer(second))).status_code == 200


# ── What the token may do ────────────────────────────────────────────────────

async def test_bot_token_writes_nothing(client: AsyncClient, admin_user):
    token = await paired_token(client, auth_headers(admin_user), account="2010")
    r = await client.post("/api/v1/tasks", headers=bearer(token), json={"title": "from the bot"})
    assert r.status_code == 403
    assert "read-only" in r.json()["detail"]


# Every read route the bot uses (blueprint services/bot/bot/capabilities.py),
# with the module that backs it.
BOT_ROUTES = [
    ("dashboard", "/api/v1/bridge/briefing?days=7"),
    ("dashboard", "/api/v1/calendar?days=7"),
    ("finance", "/api/v1/invoices?tenant=all"),
    ("rentals", "/api/v1/bookings"),
    ("contacts", "/api/v1/persons?search=a"),
]


@pytest.mark.parametrize("i,module,path", [(i, m, p) for i, (m, p) in enumerate(BOT_ROUTES)])
async def test_bot_token_gets_403_per_missing_module(client: AsyncClient, admin_user, tenants, i, module, path):
    """A bound user without the module gets a refusal, not fewer data."""
    umber, fern42 = tenants
    held = {m: "manage" for m in {"dashboard", "finance", "rentals", "contacts"} - {module}}
    if module == "dashboard":
        # The bridge answers for any module; its tasks half is the dashboard's.
        held = {"contacts": "manage"}
    headers = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id, f"bot_route_{i}@example.com",
        held, tenant_ids=[umber.id, fern42.id],
    )
    token = await paired_token(client, headers, account=f"300{i}")
    r = await client.get(path, headers=bearer(token))
    if path.startswith("/api/v1/bridge/"):
        assert r.status_code == 200, r.text
        assert r.json()["tasks_available"] is False
    else:
        assert r.status_code == 403, (path, r.status_code, r.text)
    # Control: the browser session of the same user is refused the same way,
    # so the bot sees exactly what the UI sees, not less by accident.
    ui = await client.get(path, headers=headers)
    assert ui.status_code == r.status_code


async def test_bot_token_sees_only_the_users_companies(client: AsyncClient, admin_user, tenants):
    umber, fern42 = tenants
    admin = auth_headers(admin_user)
    for tenant, last in ((umber.id, "BotIsoUmber"), (fern42.id, "BotIsoFarm")):
        r = await client.post("/api/v1/persons", headers=admin,
                              json={"first_name": "Iso", "last_name": last, "tenant_id": tenant})
        assert r.status_code == 201, r.text
    headers = await create_user_with_modules(
        client, admin, umber.id, "bot_iso@example.com", {"contacts": "view"}, tenant_ids=[umber.id],
    )
    token = await paired_token(client, headers, account="2011")
    r = await client.get("/api/v1/persons?search=BotIso", headers=bearer(token))
    assert r.status_code == 200
    names = {p["last_name"] for p in r.json()}
    assert names == {"BotIsoUmber"}


# ── Ending a binding ─────────────────────────────────────────────────────────

async def test_revoking_in_the_browser_kills_the_token_at_once(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    token = await paired_token(client, headers, account="2012")
    binding = next(b for b in (await client.get("/api/v1/messenger/bindings", headers=headers)).json()
                   if b["display"] == "@probe")
    r = await client.post(f"/api/v1/messenger/bindings/{binding['id']}/revoke", headers=headers)
    assert r.status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=bearer(token))).status_code == 401


async def test_someone_elses_binding_is_404_for_a_user(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    await paired_token(client, auth_headers(admin_user), account="2013")
    mine = await client.get("/api/v1/messenger/bindings?all=true", headers=auth_headers(admin_user))
    target = next(b for b in mine.json() if b["user_id"] == admin_user.id)
    other = await create_user_with_modules(
        client, auth_headers(admin_user), umber.id, "bot_snoop@example.com", {"contacts": "view"},
    )
    assert (await client.get("/api/v1/messenger/bindings?all=true", headers=other)).status_code == 403
    r = await client.post(f"/api/v1/messenger/bindings/{target['id']}/revoke", headers=other)
    assert r.status_code == 404


async def test_admin_revoke_in_api_access_ends_the_binding(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    token = await paired_token(client, headers, account="2014")
    before = len((await client.get("/api/v1/messenger/bindings", headers=headers)).json())
    # Newest first, so the first bot token is the one just minted.
    row = next(t for t in (await client.get("/api/v1/api-tokens", headers=headers)).json()
               if t["scope"] == "bot")
    assert (await client.post(f"/api/v1/api-tokens/{row['id']}/revoke", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=bearer(token))).status_code == 401
    after = len((await client.get("/api/v1/messenger/bindings", headers=headers)).json())
    assert after == before - 1
    # And the account can pair again, which a stale active row would block.
    assert (await pair(client, await pairing_code(client, headers), account="2014")).status_code == 200


async def test_unpair_from_the_messenger(client: AsyncClient, admin_user):
    token = await paired_token(client, auth_headers(admin_user), account="2015")
    r = await client.post("/api/v1/messenger/unpair", headers=BOT,
                          json={"messenger": "telegram", "account_id": "2015"})
    assert r.status_code == 200 and r.json()["revoked"] == 1
    assert (await client.get("/api/v1/auth/me", headers=bearer(token))).status_code == 401


async def test_a_deactivated_users_binding_dies_and_frees_the_account(client: AsyncClient, admin_user, tenants):
    umber, _ = tenants
    admin = auth_headers(admin_user)
    created = await create_user_via_api(client, admin, umber.id, "bot_leaver@example.com")
    login = await client.post("/api/v1/auth/login",
                              data={"username": "bot_leaver@example.com", "password": "TestPass123"})
    leaver = {"Authorization": f"Bearer {login.json()['access_token']}"}
    token = await paired_token(client, leaver, account="2016")
    await client.put(f"/api/v1/users/{created['id']}", headers=admin, json={"is_active": False})
    assert (await client.get("/api/v1/auth/me", headers=bearer(token))).status_code == 401
    # The phone can now be paired by someone else.
    assert (await pair(client, await pairing_code(client, admin), account="2016")).status_code == 200


# ── The channel ──────────────────────────────────────────────────────────────

async def test_probe_needs_a_fresh_heartbeat_with_a_token(client: AsyncClient, fixture_session):
    from app.services.arming_probes import probe_channel

    assert not (await probe_channel(fixture_session, "messenger")).ok
    await heartbeat(client, token_present=False)
    assert not (await probe_channel(fixture_session, "messenger")).ok
    await heartbeat(client)
    assert (await probe_channel(fixture_session, "messenger")).ok


def test_arm_script_lists_every_channel():
    """The host script once lacked `boltcard` for months (seen in three
    blueprint runs). It talks to the database only and has no other way to
    learn the list, so the two are held equal here."""
    # Not `parents[2]`: that is `/` in the dev container (see tests/repo_root).
    script = REPO / "deploy" / "bf2-arm.sh"
    line = next(l for l in script.read_text().splitlines() if l.startswith("CHANNELS="))
    assert line.split("=", 1)[1].strip('"').split() == list(instance_arming.CHANNEL_KEYS)
