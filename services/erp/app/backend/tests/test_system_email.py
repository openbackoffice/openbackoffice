"""Session 21 — the ERP's own outbound mailbox as a stored credential.

`erp@umberworks.example` sends the password-reset links and the HR notifications.
Until this round it lived only in `.env`, so changing it meant an SSH session;
now it follows the pattern the mailboxes (Session 18) and the AI key (Session 20)
already use.

The load-bearing assertions are the two about NOT leaking — the password never
comes back from its own endpoint, and its ciphertext never appears in the generic
settings list any module-holding user may read — plus the fallback chain, which
has to keep a fresh checkout with only `.env` set working unchanged.
"""
import pytest
from httpx import AsyncClient

from app.core.secrets import decrypt_secret
from app.services import system_email
from tests.conftest import auth_headers, create_user_via_api


@pytest.fixture
async def db(session_factory):
    """A session in THIS test's event loop (conftest pattern).

    Not `fixture_session`: that one is session-scoped and, as its docstring says,
    is for fixture setup only. Reading through it from inside a test leaves its
    connection checked out across the loop boundary, and the next test to tear
    down dies with "got Future attached to a different loop" — an error attributed
    to whichever test happens to be next, which is why it took a run against the
    pre-session tree to pin it on this file.
    """
    async with session_factory() as s:
        yield s


async def _login_headers(client: AsyncClient, email: str, password: str) -> dict:
    r = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def _reset(client: AsyncClient, headers: dict) -> None:
    r = await client.put("/api/v1/settings/system-email", headers=headers, json={
        "host": "", "user": "", "password": "", "from_email": "", "from_name": "",
    })
    assert r.status_code == 200, r.text


async def test_reading_the_system_email_is_admin_only(
    client: AsyncClient, admin_user, tenants
):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    await create_user_via_api(client, admin_headers, umber.id, "sysmail_plain@example.com")
    headers = await _login_headers(client, "sysmail_plain@example.com", "TestPass123")
    assert (await client.get("/api/v1/settings/system-email", headers=headers)).status_code == 403
    assert (await client.put("/api/v1/settings/system-email", headers=headers,
                             json={"host": "evil.test"})).status_code == 403
    assert (await client.get("/api/v1/settings/system-email",
                             headers=admin_headers)).status_code == 200


async def test_password_is_stored_encrypted_and_never_returned(
    client: AsyncClient, admin_user, db
):
    headers = auth_headers(admin_user)
    await _reset(client, headers)

    r = await client.put("/api/v1/settings/system-email", headers=headers, json={
        "host": "mail.example.test",
        "port": 587,
        "user": "erp@example.test",
        "password": "s3cret-erp-password",
        "from_name": "OpenBackoffice",
        "use_tls": True,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is True
    assert body["password_set"] is True
    assert body["password_from_settings"] is True
    # The value itself appears nowhere in the response, under any key.
    assert "s3cret-erp-password" not in r.text

    stored = await system_email.load_stored(db)
    ciphertext = stored[system_email.KEY_CREDENTIAL]
    assert ciphertext and ciphertext != "s3cret-erp-password"
    assert decrypt_secret(ciphertext) == "s3cret-erp-password"

    # And the resolved config — what the send path actually uses — reads it back.
    config = system_email.resolve_from(stored)
    assert config.password == "s3cret-erp-password"
    assert config.host == "mail.example.test" and config.port == 587
    # Sender address defaults to the username rather than to nothing.
    assert config.from_email == "erp@example.test"

    await _reset(client, headers)


async def test_ciphertext_never_reaches_the_generic_settings_list(
    client: AsyncClient, admin_user, tenants
):
    """`GET /settings` is readable by every user holding any module, and a
    ciphertext is still a credential's shadow. The `_enc` suffix is what keeps it
    out, so this pins the naming as behaviour rather than convention."""
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    await client.put("/api/v1/settings/system-email", headers=admin_headers,
                     json={"password": "leak-me-if-you-can"})

    r = await client.get("/api/v1/settings", headers=admin_headers)
    assert r.status_code == 200
    keys = [row["key"] for row in r.json()]
    assert system_email.KEY_CREDENTIAL not in keys
    assert "leak-me-if-you-can" not in r.text

    # And the generic writer refuses to be used as a back door into that key.
    r = await client.put(f"/api/v1/settings/{system_email.KEY_CREDENTIAL}",
                         headers=admin_headers, json={"value": "plaintext"})
    assert r.status_code == 400

    await _reset(client, admin_headers)


async def test_stored_values_shadow_the_environment_and_clearing_falls_back(
    client: AsyncClient, admin_user, monkeypatch
):
    """The environment stays a working fallback rather than a legacy path: that
    is what keeps a fresh checkout and this suite running without anyone first
    clicking through a settings screen."""
    from app.core.config import settings as app_config

    monkeypatch.setattr(app_config, "smtp_host", "env.example.test")
    monkeypatch.setattr(app_config, "smtp_user", "env-user@example.test")
    monkeypatch.setattr(app_config, "smtp_password", "env-password")

    headers = auth_headers(admin_user)
    await _reset(client, headers)

    r = await client.get("/api/v1/settings/system-email", headers=headers)
    assert r.json()["host"] == "env.example.test"
    assert r.json()["password_from_settings"] is False

    r = await client.put("/api/v1/settings/system-email", headers=headers,
                         json={"host": "db.example.test", "password": "db-password"})
    assert r.json()["host"] == "db.example.test"
    assert r.json()["password_from_settings"] is True

    # Omitting a field keeps it; only "" clears it back to the environment.
    r = await client.put("/api/v1/settings/system-email", headers=headers,
                         json={"from_name": "Renamed"})
    assert r.json()["host"] == "db.example.test"
    assert r.json()["password_from_settings"] is True

    r = await client.put("/api/v1/settings/system-email", headers=headers,
                         json={"host": "", "password": ""})
    assert r.json()["host"] == "env.example.test"
    assert r.json()["password_from_settings"] is False

    await _reset(client, headers)


async def test_port_is_validated(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    r = await client.put("/api/v1/settings/system-email", headers=headers,
                         json={"port": 99999})
    assert r.status_code == 422


async def test_test_send_refuses_while_unconfigured_and_reports_failures(
    client: AsyncClient, admin_user, monkeypatch
):
    """Unlike every other send path in this module, the test button reports its
    failure to the caller. Pressing it and being told "probably fine" would make
    it worse than useless."""
    from app.core.config import settings as app_config

    monkeypatch.setattr(app_config, "smtp_host", "")
    monkeypatch.setattr(app_config, "smtp_user", "")
    monkeypatch.setattr(app_config, "smtp_password", "")

    headers = auth_headers(admin_user)
    await _reset(client, headers)

    r = await client.post("/api/v1/settings/system-email/test", headers=headers, json={})
    assert r.status_code == 400
    assert "missing" in r.json()["detail"].lower()

    await client.put("/api/v1/settings/system-email", headers=headers, json={
        "host": "mail.example.test", "user": "erp@example.test", "password": "pw",
    })

    def _explode(config, to_address):  # noqa: ARG001
        raise OSError("connection refused")

    monkeypatch.setattr(system_email, "send_test_email", _explode)
    r = await client.post("/api/v1/settings/system-email/test", headers=headers, json={})
    assert r.status_code == 502
    assert "connection refused" in r.json()["detail"]

    sent: list = []
    monkeypatch.setattr(
        system_email, "send_test_email", lambda config, to: sent.append(to)
    )
    r = await client.post("/api/v1/settings/system-email/test", headers=headers, json={})
    assert r.status_code == 200
    # Defaults to the admin's own address — the only recipient who has certainly
    # agreed to receive it.
    assert sent == [admin_user.email] == [r.json()["to_address"]]

    await _reset(client, headers)


async def test_unreadable_password_reports_instead_of_pretending(monkeypatch):
    """After a SECRET_KEY rotation the account still resolves and still says who
    it is; it just cannot send, and the screen can explain why. Silently falling
    back to the environment would send from the wrong address instead."""
    config = system_email.resolve_from({
        system_email.KEY_HOST: "mail.example.test",
        system_email.KEY_USER: "erp@example.test",
        system_email.KEY_CREDENTIAL: "not-a-valid-fernet-token",
    })
    assert config.credentials_readable is False
    assert config.configured is False
    assert config.host == "mail.example.test"
    assert "re-enter" in system_email.describe_unconfigured(config).lower()
