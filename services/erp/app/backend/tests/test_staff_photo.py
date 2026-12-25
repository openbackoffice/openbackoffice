"""Employee photo (D67, built in Session 16).

Small feature, one sharp edge: the photo must NOT be reachable the way a user
avatar is. An avatar sits on a public /media mount with no auth at all, which is
fine for a face its owner published inside the app and wrong for a field of
someone else's personnel file — the module that also holds ID numbers, bank
details and sick leave. So the tests below check the tenant wall and the
whitelist, not just the happy path.
"""
import pytest
from httpx import AsyncClient

from app.models.user import User
from tests.conftest import auth_headers

# Smallest valid PNG (1x1, transparent). Real bytes, so the MIME whitelist and
# the size check see something they could actually store.
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6360000002000100ffff03000006000557bfabd400"
    "00000049454e44ae426082"
)


async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    r = await client.post(
        "/api/v1/staff/employees",
        headers=headers,
        json={
            "first_name": "Photo",
            "last_name": "Subject",
            "employment_type": "permanent",
            "hire_date": "2024-01-01",
            **overrides,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_employee_starts_without_a_photo(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, first_name="NoPhoto")
    assert emp["has_photo"] is False
    # The stored path is never exposed — only the fact, and the authenticated route.
    assert "photo_path" not in emp
    assert (
        await client.get(f"/api/v1/staff/employees/{emp['id']}/photo", headers=headers)
    ).status_code == 404


@pytest.mark.asyncio
async def test_upload_fetch_and_delete_photo(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, first_name="Uploader")

    up = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/photo",
        headers=headers,
        files={"file": ("face.png", PNG_1X1, "image/png")},
    )
    assert up.status_code == 200, up.text
    assert up.json()["has_photo"] is True

    got = await client.get(f"/api/v1/staff/employees/{emp['id']}/photo", headers=headers)
    assert got.status_code == 200
    assert got.content == PNG_1X1

    gone = await client.delete(f"/api/v1/staff/employees/{emp['id']}/photo", headers=headers)
    assert gone.status_code == 200
    assert gone.json()["has_photo"] is False
    assert (
        await client.get(f"/api/v1/staff/employees/{emp['id']}/photo", headers=headers)
    ).status_code == 404


@pytest.mark.asyncio
async def test_photo_rejects_a_non_image(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, first_name="BadType")
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/photo",
        headers=headers,
        files={"file": ("payload.pdf", b"%PDF-1.7 not an image", "application/pdf")},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_photo_requires_auth(client: AsyncClient, admin_user: User):
    """The point of the whole design: no token, no photo. A user avatar would be
    served here without one."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, first_name="Anonymous")
    await client.post(
        f"/api/v1/staff/employees/{emp['id']}/photo",
        headers=headers,
        files={"file": ("face.png", PNG_1X1, "image/png")},
    )
    assert (await client.get(f"/api/v1/staff/employees/{emp['id']}/photo")).status_code == 401


@pytest.mark.asyncio
async def test_photo_is_tenant_bound(client: AsyncClient, admin_user: User, fern42_user: User):
    """Staff is class 4: a foreign tenant gets 404, not 403 — no headcount probing."""
    umber_headers = auth_headers(admin_user)
    farm_headers = auth_headers(fern42_user)
    emp = await _employee(client, umber_headers, first_name="Isolated")
    await client.post(
        f"/api/v1/staff/employees/{emp['id']}/photo",
        headers=umber_headers,
        files={"file": ("face.png", PNG_1X1, "image/png")},
    )

    assert (
        await client.get(f"/api/v1/staff/employees/{emp['id']}/photo", headers=farm_headers)
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/staff/employees/{emp['id']}/photo",
            headers=farm_headers,
            files={"file": ("face.png", PNG_1X1, "image/png")},
        )
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/staff/employees/{emp['id']}/photo", headers=farm_headers)
    ).status_code == 404
