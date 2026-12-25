import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api


@pytest.mark.asyncio
async def test_login_success(client: AsyncClient, admin_user):
    resp = await client.post(
        "/api/v1/auth/login",
        data={"username": "test_admin@example.com", "password": "testpass"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "access_token" in body
    assert "refresh_token" in body
    assert body["token_type"] == "bearer"


@pytest.mark.asyncio
async def test_login_wrong_password(client: AsyncClient, admin_user):
    resp = await client.post(
        "/api/v1/auth/login",
        data={"username": "test_admin@example.com", "password": "wrong"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_login_unknown_email(client: AsyncClient):
    resp = await client.post(
        "/api/v1/auth/login",
        data={"username": "nobody@example.com", "password": "x"},
    )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_me_requires_auth(client: AsyncClient):
    resp = await client.get("/api/v1/auth/me")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_me_returns_user(client: AsyncClient, admin_user):
    resp = await client.get("/api/v1/auth/me", headers=auth_headers(admin_user))
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == "test_admin@example.com"
    assert body["role"] == "admin"


@pytest.mark.asyncio
async def test_refresh_token(client: AsyncClient, admin_user):
    # Login to get tokens
    login = await client.post(
        "/api/v1/auth/login",
        data={"username": "test_admin@example.com", "password": "testpass"},
    )
    refresh_token = login.json()["refresh_token"]

    resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert resp.status_code == 200
    body = resp.json()
    assert "access_token" in body
    assert "refresh_token" in body
    # New refresh token must differ from original (token rotation)
    assert body["refresh_token"] != refresh_token


@pytest.mark.asyncio
async def test_logout(client: AsyncClient, admin_user):
    resp = await client.post("/api/v1/auth/logout", headers=auth_headers(admin_user))
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


# ── Forgot / reset password ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_forgot_password_unknown_email_still_returns_ok(client: AsyncClient):
    """No user enumeration: an unregistered email gets the same generic 200."""
    resp = await client.post("/api/v1/auth/forgot-password", json={"email": "nobody_here@example.com"})
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_forgot_password_dispatches_email_for_known_user(
    client: AsyncClient, admin_user, tenants, monkeypatch
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    user = await create_user_via_api(client, headers, umber.id, "forgot_flow@example.com")

    captured = {}

    # `config` is the resolved system-email account (Session 21) — the caller
    # reads it from the database and hands it in, so the stub has to accept it.
    def fake_send(to_email, to_name, token, config=None):
        captured["email"] = to_email
        captured["token"] = token

    monkeypatch.setattr("app.api.v1.auth.send_password_reset_email", fake_send)

    resp = await client.post("/api/v1/auth/forgot-password", json={"email": "forgot_flow@example.com"})
    assert resp.status_code == 200
    assert captured["email"] == "forgot_flow@example.com"
    assert captured["token"]  # non-empty


@pytest.mark.asyncio
async def test_reset_password_full_flow(client: AsyncClient, admin_user, tenants, monkeypatch):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    await create_user_via_api(
        client, headers, umber.id, "reset_flow@example.com", password="OldPassword123"
    )

    captured = {}
    monkeypatch.setattr(
        "app.api.v1.auth.send_password_reset_email",
        lambda to_email, to_name, token, config=None: captured.update(token=token),
    )
    await client.post("/api/v1/auth/forgot-password", json={"email": "reset_flow@example.com"})
    assert captured.get("token")

    resp = await client.post("/api/v1/auth/reset-password", json={
        "token": captured["token"], "new_password": "BrandNewPassword789",
    })
    assert resp.status_code == 200

    old_login = await client.post("/api/v1/auth/login", data={
        "username": "reset_flow@example.com", "password": "OldPassword123",
    })
    assert old_login.status_code == 401
    new_login = await client.post("/api/v1/auth/login", data={
        "username": "reset_flow@example.com", "password": "BrandNewPassword789",
    })
    assert new_login.status_code == 200

    # Token is single-use — replay must fail
    replay = await client.post("/api/v1/auth/reset-password", json={
        "token": captured["token"], "new_password": "AnotherPassword000",
    })
    assert replay.status_code == 400


@pytest.mark.asyncio
async def test_reset_password_invalid_token_rejected(client: AsyncClient):
    resp = await client.post("/api/v1/auth/reset-password", json={
        "token": "not-a-real-token", "new_password": "WhateverPassword123",
    })
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_reset_password_expired_token_rejected(
    client: AsyncClient, admin_user, tenants, monkeypatch
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    await create_user_via_api(client, headers, umber.id, "expired_flow@example.com")

    # Make the token expired the instant it's created, entirely through the public
    # API surface (touching fixture_session directly mid-test previously caused an
    # asyncpg "attached to a different loop" error — see conftest.py's event_loop notes).
    monkeypatch.setattr("app.api.v1.auth.PASSWORD_RESET_EXPIRES_HOURS", -1)

    captured = {}
    monkeypatch.setattr(
        "app.api.v1.auth.send_password_reset_email",
        lambda to_email, to_name, token, config=None: captured.update(token=token),
    )
    await client.post("/api/v1/auth/forgot-password", json={"email": "expired_flow@example.com"})

    resp = await client.post("/api/v1/auth/reset-password", json={
        "token": captured["token"], "new_password": "WhateverPassword123",
    })
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_reset_password_weak_password_rejected(
    client: AsyncClient, admin_user, tenants, monkeypatch
):
    umber, _ = tenants
    headers = auth_headers(admin_user)
    await create_user_via_api(client, headers, umber.id, "weakreset_flow@example.com")

    captured = {}
    monkeypatch.setattr(
        "app.api.v1.auth.send_password_reset_email",
        lambda to_email, to_name, token, config=None: captured.update(token=token),
    )
    await client.post("/api/v1/auth/forgot-password", json={"email": "weakreset_flow@example.com"})

    resp = await client.post("/api/v1/auth/reset-password", json={
        "token": captured["token"], "new_password": "weak",
    })
    assert resp.status_code == 400
