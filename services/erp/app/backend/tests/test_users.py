"""Tests for user management: admin list/create/edit, self-service, tenant switch."""
import io

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers, create_user_via_api
from app.core.security import create_access_token
from app.models.user import User


@pytest.fixture(scope="module")
def umber_headers(admin_user: User) -> dict:
    return auth_headers(admin_user)


def headers_for(user_id: int) -> dict:
    """Like auth_headers, but for a freshly created user we only have the id/dict for
    (created_user_via_api returns a plain dict, not a User ORM instance)."""
    return {"Authorization": f"Bearer {create_access_token(str(user_id))}"}


# ── Admin: list/create ───────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_list_users_requires_admin(client: AsyncClient, fern42_user: User):
    r = await client.get("/api/v1/users", headers=auth_headers(fern42_user))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_list_users_as_admin(client: AsyncClient, umber_headers, admin_user: User):
    r = await client.get("/api/v1/users", headers=umber_headers)
    assert r.status_code == 200
    emails = [u["email"] for u in r.json()]
    assert admin_user.email in emails


@pytest.mark.asyncio
async def test_create_user_rejects_weak_password(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    r = await client.post("/api/v1/users", headers=umber_headers, json={
        "email": "weakpass@example.com", "name": "Weak Pass", "role": "user",
        "default_tenant_id": umber.id, "password": "short",
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_create_user_succeeds(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "newuser_create@example.com")
    assert user["email"] == "newuser_create@example.com"
    assert user["is_active"] is True
    assert user["avatar_url"] is None


@pytest.mark.asyncio
async def test_create_user_duplicate_email_conflicts(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    await create_user_via_api(client, umber_headers, umber.id, "dupe_user@example.com")
    r = await client.post("/api/v1/users", headers=umber_headers, json={
        "email": "dupe_user@example.com", "name": "Dupe Again", "role": "user",
        "default_tenant_id": umber.id, "password": "TestPass123",
    })
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_create_user_requires_admin(client: AsyncClient, fern42_user: User, tenants):
    umber, _ = tenants
    r = await client.post("/api/v1/users", headers=auth_headers(fern42_user), json={
        "email": "shouldnotexist@example.com", "name": "X", "role": "user",
        "default_tenant_id": umber.id, "password": "TestPass123",
    })
    assert r.status_code == 403


# ── Admin: edit ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_update_user_fields(client: AsyncClient, umber_headers, tenants):
    umber, fern42 = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "editme@example.com")
    r = await client.put(f"/api/v1/users/{user['id']}", headers=umber_headers, json={
        "name": "Edited Name", "default_tenant_id": fern42.id,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "Edited Name"
    assert body["default_tenant_id"] == fern42.id


@pytest.mark.asyncio
async def test_update_user_unknown_tenant_404(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "badtenant@example.com")
    r = await client.put(f"/api/v1/users/{user['id']}", headers=umber_headers, json={
        "default_tenant_id": 999999,
    })
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_admin_cannot_deactivate_self(client: AsyncClient, umber_headers, admin_user: User):
    r = await client.put(f"/api/v1/users/{admin_user.id}", headers=umber_headers, json={
        "is_active": False,
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_admin_cannot_demote_self(client: AsyncClient, umber_headers, admin_user: User):
    r = await client.put(f"/api/v1/users/{admin_user.id}", headers=umber_headers, json={
        "role": "user",
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_admin_can_deactivate_other_user_and_login_is_blocked(
    client: AsyncClient, umber_headers, tenants
):
    umber, _ = tenants
    user = await create_user_via_api(
        client, umber_headers, umber.id, "deactivateme@example.com", password="TestPass123"
    )
    r = await client.put(f"/api/v1/users/{user['id']}", headers=umber_headers, json={
        "is_active": False,
    })
    assert r.status_code == 200
    assert r.json()["is_active"] is False

    login = await client.post("/api/v1/auth/login", data={
        "username": "deactivateme@example.com", "password": "TestPass123",
    })
    assert login.status_code == 401


# ── Admin: set another user's password ────────────────────────────────────────

@pytest.mark.asyncio
async def test_admin_set_password(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(
        client, umber_headers, umber.id, "pwsetbyadmin@example.com", password="OldPassword123"
    )
    r = await client.put(f"/api/v1/users/{user['id']}/password", headers=umber_headers, json={
        "new_password": "BrandNewPassword456",
    })
    assert r.status_code == 200

    old_login = await client.post("/api/v1/auth/login", data={
        "username": "pwsetbyadmin@example.com", "password": "OldPassword123",
    })
    assert old_login.status_code == 401
    new_login = await client.post("/api/v1/auth/login", data={
        "username": "pwsetbyadmin@example.com", "password": "BrandNewPassword456",
    })
    assert new_login.status_code == 200


@pytest.mark.asyncio
async def test_admin_set_password_weak_rejected(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "weakpwtarget@example.com")
    r = await client.put(f"/api/v1/users/{user['id']}/password", headers=umber_headers, json={
        "new_password": "weak",
    })
    assert r.status_code == 400


# ── Self-service: change own password ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_change_own_password_wrong_current(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(
        client, umber_headers, umber.id, "selfpw_wrongcurrent@example.com", password="CorrectPass123"
    )
    headers = headers_for(user["id"])
    r = await client.put("/api/v1/users/me/password", headers=headers, json={
        "current_password": "WrongOne", "new_password": "NewOnePass123",
    })
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_change_own_password_success(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(
        client, umber_headers, umber.id, "selfpw_success@example.com", password="CorrectPass123"
    )
    headers = headers_for(user["id"])
    r = await client.put("/api/v1/users/me/password", headers=headers, json={
        "current_password": "CorrectPass123", "new_password": "FreshNewPass456",
    })
    assert r.status_code == 200

    old_login = await client.post("/api/v1/auth/login", data={
        "username": "selfpw_success@example.com", "password": "CorrectPass123",
    })
    assert old_login.status_code == 401
    new_login = await client.post("/api/v1/auth/login", data={
        "username": "selfpw_success@example.com", "password": "FreshNewPass456",
    })
    assert new_login.status_code == 200


# ── Self-service: avatar upload ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_avatar_upload_rejects_bad_content_type(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "avatarbad@example.com")
    headers = headers_for(user["id"])
    r = await client.post(
        "/api/v1/users/me/avatar", headers=headers,
        files={"file": ("evil.txt", io.BytesIO(b"not an image"), "text/plain")},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_avatar_upload_success(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "avatarok@example.com")
    headers = headers_for(user["id"])
    r = await client.post(
        "/api/v1/users/me/avatar", headers=headers,
        files={"file": ("me.png", io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 100), "image/png")},
    )
    assert r.status_code == 200
    assert r.json()["avatar_url"].startswith("/media/avatars/")

    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["avatar_url"] == r.json()["avatar_url"]


# ── Self-service: tenant switch ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_switch_tenant(client: AsyncClient, umber_headers, tenants):
    umber, fern42 = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "switcher@example.com")
    headers = headers_for(user["id"])

    r = await client.patch("/api/v1/users/me/tenant", headers=headers, json={"tenant_id": fern42.id})
    assert r.status_code == 200
    assert r.json()["default_tenant_id"] == fern42.id

    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["default_tenant_id"] == fern42.id


@pytest.mark.asyncio
async def test_switch_tenant_unknown_id_404(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "switcherbad@example.com")
    headers = headers_for(user["id"])
    r = await client.patch("/api/v1/users/me/tenant", headers=headers, json={"tenant_id": 999999})
    assert r.status_code == 404


# ── Self-service: profile / signature fields (Session 8) ─────────────────────

@pytest.mark.asyncio
async def test_update_own_profile_signature_fields(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "profiler@example.com")
    headers = headers_for(user["id"])

    r = await client.patch("/api/v1/users/me/profile", headers=headers, json={
        "job_title": "Guest Relations", "phone": "+27 82 123 4567",
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job_title"] == "Guest Relations"
    assert body["phone"] == "+27 82 123 4567"

    # /auth/me carries the fields too — the frontend signature preview reads them there
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["job_title"] == "Guest Relations"
    assert me.json()["phone"] == "+27 82 123 4567"


@pytest.mark.asyncio
async def test_update_own_profile_empty_string_clears(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "profileclear@example.com")
    headers = headers_for(user["id"])

    await client.patch("/api/v1/users/me/profile", headers=headers, json={"job_title": "Temp"})
    r = await client.patch("/api/v1/users/me/profile", headers=headers, json={"job_title": "  "})
    assert r.status_code == 200
    # NULL, not blank — the signature renderer skips unset lines entirely
    assert r.json()["job_title"] is None


@pytest.mark.asyncio
async def test_update_own_profile_rejects_unknown_fields(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "profilestrict@example.com")
    headers = headers_for(user["id"])
    # extra='forbid': name/email stay admin-only — smuggling them in must 422
    r = await client.patch("/api/v1/users/me/profile", headers=headers, json={"name": "Hax"})
    assert r.status_code == 422


# ── Self-service: appearance (Session 14-D) ──────────────────────────────────

@pytest.mark.asyncio
async def test_appearance_defaults_are_dark_and_125(client: AsyncClient, umber_headers, tenants):
    """A fresh account lands on the readable setting without touching anything."""
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "appearance-default@example.com")
    me = await client.get("/api/v1/auth/me", headers=headers_for(user["id"]))
    assert me.json()["theme"] == "dark"
    assert me.json()["text_scale"] == 125


@pytest.mark.asyncio
async def test_update_own_appearance(client: AsyncClient, umber_headers, tenants):
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "appearance-set@example.com")
    headers = headers_for(user["id"])

    r = await client.patch("/api/v1/users/me/appearance", headers=headers,
                           json={"theme": "light", "text_scale": 150})
    assert r.status_code == 200
    assert r.json()["theme"] == "light"
    assert r.json()["text_scale"] == 150
    # The response replaces the frontend's whole user object, so it has to carry
    # the permission fields too — a partial shape would strip the user of every
    # module the moment they switch theme.
    assert "modules" in r.json() and "allowed_tenant_ids" in r.json()

    # It persisted, and /auth/me is what the app reads on reload.
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.json()["theme"] == "light"
    assert me.json()["text_scale"] == 150


@pytest.mark.asyncio
async def test_update_own_appearance_partial(client: AsyncClient, umber_headers, tenants):
    """Setting one field leaves the other alone (the theme toggle sends only theme)."""
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "appearance-partial@example.com")
    headers = headers_for(user["id"])

    await client.patch("/api/v1/users/me/appearance", headers=headers, json={"text_scale": 100})
    r = await client.patch("/api/v1/users/me/appearance", headers=headers, json={"theme": "light"})
    assert r.status_code == 200
    assert r.json()["theme"] == "light"
    assert r.json()["text_scale"] == 100


@pytest.mark.asyncio
@pytest.mark.parametrize("payload,slug", [
    ({"theme": "neon"}, "theme"),          # unknown theme
    ({"text_scale": 500}, "scale"),        # off the allowed ladder
    ({"text_scale": "125"}, "str"),        # string where an int belongs
    ({"themee": "light"}, "typo"),         # extra='forbid' catches the misspelling
])
async def test_update_own_appearance_rejects_junk(client: AsyncClient, umber_headers, tenants, payload, slug):
    """Literal-typed fields, so an unreadable screen cannot be set over the API."""
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, f"appearance-junk-{slug}@example.com")
    r = await client.patch("/api/v1/users/me/appearance", headers=headers_for(user["id"]), json=payload)
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_appearance_needs_no_module(client: AsyncClient, umber_headers, tenants):
    """Deny-by-default (D45) must not lock a user out of making the app readable.

    A new account has no module at all, and the `/me`-only employee logins from
    D47 never get one — appearance still has to work for them.
    """
    umber, _ = tenants
    user = await create_user_via_api(client, umber_headers, umber.id, "appearance-nomodule@example.com")
    headers = headers_for(user["id"])
    await client.put(f"/api/v1/users/{user['id']}/permissions", headers=umber_headers,
                     json={"modules": {}, "tenant_ids": [umber.id], "role_preset": None})

    r = await client.patch("/api/v1/users/me/appearance", headers=headers, json={"theme": "light"})
    assert r.status_code == 200
    assert r.json()["modules"] == {}
