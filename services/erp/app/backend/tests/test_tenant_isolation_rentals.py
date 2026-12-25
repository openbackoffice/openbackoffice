"""
Tenant isolation on the Rentals routers (F1, security review 2026-12).

Rentals is a documented CROSS-TENANT module, but cross-tenant means "ignores the
ACTIVE company", never "visible to everyone": the `user_tenant_permissions` gate
still runs (CLAUDE.md, Rechte-Achse). Several guest-automation and checklist
routes fetched a row by id and acted WITHOUT that gate, while their siblings
used it. A user holding `rentals` for one company only could read, change, send
and delete another company's booking automation and templates.

These tests pin the gate on each repaired route. The attacker is a `role=user`
account with `rentals: manage` and ONLY Umber; the target is a Fern42 booking and
Fern42-pinned templates. A refused by-id read answers 404 (anti-enumeration,
`assert_tenant_allowed`), not 403.

The send route is asserted to refuse BEFORE the mail path: `on_booking` is always
an offered manual touchpoint, so the request passes the two shape checks and the
tenant gate is the next thing it meets. A regression to the unguarded helper would
let it through to the "no guest email"/send logic and answer something other than
404 — which is exactly what these catch.
"""
import uuid
from datetime import date, timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.models.checklist import ChecklistTemplate
from app.models.property import Property
from tests.conftest import auth_headers, create_user_with_modules


async def _make_booking(client: AsyncClient, headers: dict, property_id: int) -> dict:
    start = date.today() + timedelta(days=10)
    r = await client.post("/api/v1/bookings", headers=headers, json={
        "property_id": property_id,
        "check_in": start.isoformat(),
        "check_out": (start + timedelta(days=5)).isoformat(),
        # A real address (FB8): no mail is ever sent here — every send-ish test
        # asserts the tenant refusal, which fires before the mail path.
        "guest_email": "tobias@umberworks.example",
        "guest_name": "Farm Guest",
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest_asyncio.fixture
async def f1(client, admin_user, fern42_user, tenants, session_factory):
    """One Fern42 booking + a Fern42-pinned checklist and guest template, plus a
    user who holds ONLY Umber (and the rentals module). Fresh per test, so the
    destructive deletes below do not bleed between tests."""
    umber, fern42 = tenants
    admin_h = auth_headers(admin_user)
    fern42_h = auth_headers(fern42_user)  # legitimate Fern42 holder (positive control)

    umber_only_h = await create_user_with_modules(
        client, admin_h, umber.id,
        f"sec-f1-{uuid.uuid4().hex[:8]}@example.com",
        modules={"rentals": "manage"}, tenant_ids=[umber.id],
    )

    async with session_factory() as db:
        prop = Property(tenant_id=fern42.id, name="F1 Fern42 Unit", type="studio")
        db.add(prop)
        await db.commit()
        await db.refresh(prop)
        chk = ChecklistTemplate(property_id=prop.id, name="F1 fern42 checklist", kind="booking")
        db.add(chk)
        await db.commit()
        await db.refresh(chk)
        prop_id, chk_id = prop.id, chk.id

    booking = await _make_booking(client, fern42_h, prop_id)

    gt = await client.put(
        "/api/v1/guest-templates", headers=fern42_h,
        json={
            "property_id": prop_id, "touchpoint": "on_booking",
            "subject": "Hi {{guest_first_name}}",
            "body_html": "<p>Hello {{guest_name}}</p>",
        },
    )
    assert gt.status_code == 200, gt.text

    return {
        "umber_only_h": umber_only_h, "fern42_h": fern42_h, "admin_h": admin_h,
        "booking_id": booking["id"], "chk_id": chk_id, "gt_id": gt.json()["id"],
    }


@pytest.mark.asyncio
async def test_automation_get_is_tenant_scoped(client: AsyncClient, f1):
    r = await client.get(
        f"/api/v1/bookings/{f1['booking_id']}/automation", headers=f1["umber_only_h"]
    )
    assert r.status_code == 404, r.text
    ok = await client.get(
        f"/api/v1/bookings/{f1['booking_id']}/automation", headers=f1["fern42_h"]
    )
    assert ok.status_code == 200, ok.text


@pytest.mark.asyncio
async def test_automation_patch_is_tenant_scoped(client: AsyncClient, f1):
    r = await client.patch(
        f"/api/v1/bookings/{f1['booking_id']}/automation",
        headers=f1["umber_only_h"], json={"mode": "off"},
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_automation_preview_is_tenant_scoped(client: AsyncClient, f1):
    r = await client.get(
        f"/api/v1/bookings/{f1['booking_id']}/automation/preview/on_booking",
        headers=f1["umber_only_h"],
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_automation_mark_sent_is_tenant_scoped(client: AsyncClient, f1):
    r = await client.post(
        f"/api/v1/bookings/{f1['booking_id']}/automation/mark-sent/on_booking",
        headers=f1["umber_only_h"],
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_automation_send_refuses_before_the_mail_path(client: AsyncClient, f1):
    r = await client.post(
        f"/api/v1/bookings/{f1['booking_id']}/automation/send/on_booking",
        headers=f1["umber_only_h"], json={},
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_checklist_template_delete_is_tenant_scoped(client: AsyncClient, f1):
    r = await client.delete(
        f"/api/v1/checklists/templates/{f1['chk_id']}", headers=f1["umber_only_h"]
    )
    assert r.status_code == 404, r.text
    ok = await client.delete(
        f"/api/v1/checklists/templates/{f1['chk_id']}", headers=f1["fern42_h"]
    )
    assert ok.status_code == 204, ok.text


@pytest.mark.asyncio
async def test_guest_template_delete_is_tenant_scoped(client: AsyncClient, f1):
    r = await client.delete(
        f"/api/v1/guest-templates/{f1['gt_id']}", headers=f1["umber_only_h"]
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_guest_template_list_hides_other_company(client: AsyncClient, f1):
    r = await client.get("/api/v1/guest-templates", headers=f1["umber_only_h"])
    assert r.status_code == 200, r.text
    assert f1["gt_id"] not in {t["id"] for t in r.json()["templates"]}
    ok = await client.get("/api/v1/guest-templates", headers=f1["fern42_h"])
    assert f1["gt_id"] in {t["id"] for t in ok.json()["templates"]}
