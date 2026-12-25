"""Session 10: dashboard widget config + cashflow/outstanding endpoints +
the follow-up-to-task consolidation.

Tenant semantics under test: the dashboard is a cross-tenant aggregation
surface — cashflow/outstanding return BOTH companies to any user, split per
tenant, never filtered by the caller's active company.
"""
from datetime import date, timedelta

import pytest
from httpx import AsyncClient

from app.models.user import User
from tests.conftest import auth_headers


async def _make_person(client: AsyncClient, headers: dict, first="Cash", last="Flow") -> int:
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": first, "last_name": last,
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _make_invoice(
    client: AsyncClient, headers: dict, person_id: int, tenant_id: int,
    unit_price: float, due_in_days: int, status: str = "sent",
) -> int:
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "tenant_id": tenant_id,
        "issue_date": date.today().isoformat(),
        "due_date": (date.today() + timedelta(days=due_in_days)).isoformat(),
        "line_items": [{"description": "Widget test", "quantity": 1, "unit_price": unit_price}],
    })
    assert r.status_code == 201, r.text
    inv_id = r.json()["id"]
    if status != "draft":
        s = await client.put(f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": "sent"})
        assert s.status_code == 200, s.text
    if status == "reminded":
        s = await client.put(f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": status})
        assert s.status_code == 200, s.text
    if status == "paid":
        # D80: settling is recording the money, not setting a status. Pay the
        # full total so the invoice derives to paid and leaves the cashflow.
        total = r.json()["total_amount"]
        p = await client.post(f"/api/v1/invoices/{inv_id}/payments", headers=headers, json={
            "amount": total, "paid_on": date.today().isoformat(),
        })
        assert p.status_code == 201, p.text
    return inv_id


async def _make_incoming(
    client: AsyncClient, headers: dict, tenant_id: int,
    amount: float, due_in_days: int, status: str = "approved",
) -> int:
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={
        "counterparty_name": "Test Supplier",
        "tenant_id": tenant_id,
        "amount": amount,
        "issue_date": date.today().isoformat(),
        "due_date": (date.today() + timedelta(days=due_in_days)).isoformat(),
        "line_items": [],
    })
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]
    if status != "draft":
        s = await client.put(
            f"/api/v1/incoming-invoices/{doc_id}/status", headers=headers,
            json={"status": "approved"},
        )
        assert s.status_code == 200, s.text
    if status == "paid":
        # D80, same as outgoing: paid is money recorded, not a status set.
        p = await client.post(f"/api/v1/incoming-invoices/{doc_id}/payments", headers=headers, json={
            "amount": str(amount), "paid_on": date.today().isoformat(),
        })
        assert p.status_code == 201, p.text
    return doc_id


def _tenant_block(payload: dict, tenant_id: int) -> dict:
    return next(t for t in payload["tenants"] if t["tenant_id"] == tenant_id)


# ---------------------------------------------------------------- config


@pytest.mark.asyncio
async def test_config_defaults_without_saved_row(client: AsyncClient, admin_user: User):
    r = await client.get("/api/v1/dashboard/config", headers=auth_headers(admin_user))
    assert r.status_code == 200
    widgets = r.json()["widgets"]
    keys = [w["key"] for w in widgets]
    # Session 24-ONB: the default is the operator’s own layout, five operational
    # widgets in this exact order. Pinned as a LIST rather than spot-checks
    # because the point of the change was the order and the count, and a test
    # that only asserts membership would not have noticed the old default.
    assert [w["key"] for w in widgets if w["enabled"]] == [
        "calendar", "email", "outstanding", "bookings", "tasks",
    ]
    by_key = {w["key"]: w["enabled"] for w in widgets}
    # The three that were on before and are deliberately off now.
    assert by_key["stat_tiles"] is False
    assert by_key["staff_inbox"] is False
    assert by_key["cashflow"] is False
    assert by_key["pos"] is False
    # `tasks` overrides the frontend registry's defaultSpan of 2 so it shares a
    # row with `bookings`. Without this the default board renders a full-width
    # task manager under a half-width bookings card.
    spans = {w["key"]: w["span"] for w in widgets}
    assert spans["tasks"] == 1
    assert spans["calendar"] is None  # registry default (full width)
    # Session 22-B: `company_ai` was removed from the registry (D134 — the
    # company assistant became the in-channel AI). `streams` kept its key and
    # became the Collaboration widget; `board` is new. Both ship off, like pos.
    assert "company_ai" not in by_key
    assert by_key["streams"] is False
    assert by_key["board"] is False


@pytest.mark.asyncio
async def test_config_put_persists_order_and_toggles(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    r = await client.get("/api/v1/dashboard/config", headers=headers)
    widgets = r.json()["widgets"]

    # Move calendar to the front, switch stat_tiles off, switch pos on.
    reordered = (
        [{"key": "calendar", "enabled": True}]
        + [
            {"key": w["key"], "enabled": (w["key"] != "stat_tiles" and w["enabled"]) or w["key"] == "pos"}
            for w in widgets if w["key"] != "calendar"
        ]
    )
    put = await client.put("/api/v1/dashboard/config", headers=headers, json={"widgets": reordered})
    assert put.status_code == 200, put.text

    saved = (await client.get("/api/v1/dashboard/config", headers=headers)).json()["widgets"]
    assert saved[0]["key"] == "calendar"
    by_key = {w["key"]: w["enabled"] for w in saved}
    assert by_key["stat_tiles"] is False
    assert by_key["pos"] is True


@pytest.mark.asyncio
async def test_config_is_per_user(client: AsyncClient, admin_user: User, fern42_user: User):
    # fern42_user customized their board in the test above; admin still has defaults.
    r = await client.get("/api/v1/dashboard/config", headers=auth_headers(admin_user))
    assert r.json()["widgets"][0]["key"] == "calendar"


@pytest.mark.asyncio
async def test_config_rejects_unknown_and_duplicate_keys(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    bad = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "bitcoin_ticker", "enabled": True}],
    })
    assert bad.status_code == 422

    dup = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "tasks", "enabled": True}, {"key": "tasks", "enabled": False}],
    })
    assert dup.status_code == 422


@pytest.mark.asyncio
async def test_config_span_and_settings_persist(client: AsyncClient, fern42_user: User, tenants):
    """Feedback round 2026-07-25: per-widget width + settings (calendar view,
    company filter on the money widgets) survive the round trip."""
    umber, _ = tenants
    headers = auth_headers(fern42_user)
    base = (await client.get("/api/v1/dashboard/config", headers=headers)).json()["widgets"]
    for w in base:
        if w["key"] == "calendar":
            w["span"] = 2
            w["settings"] = {"view": "week"}
        if w["key"] == "outstanding":
            w["span"] = 1
            w["settings"] = {"companies": umber.id}
    put = await client.put("/api/v1/dashboard/config", headers=headers, json={"widgets": base})
    assert put.status_code == 200, put.text

    saved = {w["key"]: w for w in (await client.get("/api/v1/dashboard/config", headers=headers)).json()["widgets"]}
    assert saved["calendar"]["span"] == 2
    assert saved["calendar"]["settings"] == {"view": "week"}
    assert saved["outstanding"]["span"] == 1
    assert saved["outstanding"]["settings"] == {"companies": umber.id}
    # Untouched widgets keep null span/settings (frontend defaults apply).
    assert saved["email"]["span"] is None


@pytest.mark.asyncio
async def test_config_rejects_bad_span_and_settings(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    bad_span = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "tasks", "enabled": True, "span": 3}],
    })
    assert bad_span.status_code == 422

    unknown_setting = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "calendar", "enabled": True, "settings": {"theme": "dark"}}],
    })
    assert unknown_setting.status_code == 422

    bad_value = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "calendar", "enabled": True, "settings": {"view": "year"}}],
    })
    assert bad_value.status_code == 422

    setting_on_settingless_widget = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "tasks", "enabled": True, "settings": {"view": "week"}}],
    })
    assert setting_on_settingless_widget.status_code == 422


@pytest.mark.asyncio
async def test_config_appends_missing_keys_after_partial_save(client: AsyncClient, admin_user: User):
    """A stored config from an older frontend (fewer keys) must not lose the
    newer widgets: missing registry keys are appended with their defaults."""
    headers = auth_headers(admin_user)
    put = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "tasks", "enabled": True}],
    })
    assert put.status_code == 200
    widgets = put.json()["widgets"]
    keys = [w["key"] for w in widgets]
    assert keys[0] == "tasks"
    assert "cashflow" in keys and "streams" in keys
    # Restore defaults for the other tests (admin_user is session-scoped).
    # Derived from WIDGET_DEFAULTS rather than retyped: the hand-written copy
    # that stood here was already one edit away from silently restoring a
    # layout that is no longer the default, which is exactly the leak between
    # tests a session-scoped fixture makes expensive to debug.
    from app.api.v1.dashboard import WIDGET_DEFAULTS

    restore = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [
            {"key": k, "enabled": e, "span": s} for k, e, s in WIDGET_DEFAULTS
        ],
    })
    assert restore.status_code == 200


@pytest.mark.asyncio
async def test_config_survives_a_key_the_registry_dropped(
    client: AsyncClient, fern42_user: User, session_factory,
):
    """A saved layout naming a removed widget still loads (Session 22-B).

    `company_ai` was removed from the registry in this session's closing step,
    and the operator’s prompt said to VERIFY rather than assume that stored configs
    carrying it pass through cleanly. They do, and this is why: `_normalize`
    keeps only keys that are still in `visible`, so the stale entry is dropped
    on READ without rewriting the row — restoring the key would restore the
    widget in place. The same path protects every future removal.
    """
    headers = auth_headers(fern42_user)
    # Write a layout the way a pre-22-B client would have. The endpoint itself
    # rejects unknown keys, so the stale row is planted directly.
    put = await client.put("/api/v1/dashboard/config", headers=headers, json={
        "widgets": [{"key": "tasks", "enabled": True}, {"key": "calendar", "enabled": False}],
    })
    assert put.status_code == 200

    from sqlmodel import select

    from app.models.dashboard_config import UserDashboardConfig

    # Own session from the factory — never the session-scoped `fixture_session`,
    # whose state leaks into whichever test runs next (Session 21's teardown
    # finding).
    async with session_factory() as session:
        row = (
            await session.exec(
                select(UserDashboardConfig).where(UserDashboardConfig.user_id == fern42_user.id)
            )
        ).first()
        assert row is not None
        row.widgets = [
            {"key": "company_ai", "enabled": True},
            {"key": "tasks", "enabled": True},
            {"key": "calendar", "enabled": False},
        ]
        session.add(row)
        await session.commit()

    r = await client.get("/api/v1/dashboard/config", headers=headers)
    assert r.status_code == 200
    widgets = r.json()["widgets"]
    keys = [w["key"] for w in widgets]
    assert "company_ai" not in keys
    # The rest of the saved layout is untouched: order and toggles survive.
    assert keys[0] == "tasks"
    by_key = {w["key"]: w["enabled"] for w in widgets}
    assert by_key["calendar"] is False
    assert by_key["tasks"] is True


# ---------------------------------------------------------------- cashflow


@pytest.mark.asyncio
async def test_cashflow_known_numbers_per_company(client: AsyncClient, admin_user: User, tenants):
    """Delta-based: other test modules seed invoices into the shared test DB,
    so we snapshot before/after and assert on the difference + on our own
    items (by id) instead of absolute totals."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Cashflow", "Probe")

    before = (await client.get("/api/v1/dashboard/cashflow", headers=headers)).json()

    # Umber: R100 due in 3d (counts), R50 overdue since 10d (counts — old
    # overdue is still expected money), R999 due in 30d (outside window),
    # R77 draft (never counts), R60 paid (never counts).
    inv_current = await _make_invoice(client, headers, person_id, umber.id, 100, 3)
    inv_overdue = await _make_invoice(client, headers, person_id, umber.id, 50, -10)
    await _make_invoice(client, headers, person_id, umber.id, 999, 30)
    await _make_invoice(client, headers, person_id, umber.id, 77, 3, status="draft")
    await _make_invoice(client, headers, person_id, umber.id, 60, 3, status="paid")
    # Umber outgoing: R40 approved due in 5d (counts), R500 draft (not released
    # -> never counts), R30 approved due in 30d (outside window).
    await _make_incoming(client, headers, umber.id, 40, 5)
    await _make_incoming(client, headers, umber.id, 500, 5, status="draft")
    await _make_incoming(client, headers, umber.id, 30, 30)

    # Fern42 stays separate: R200 due tomorrow. VAT off -> total is the raw 200.
    await _make_invoice(client, headers, person_id, fern42.id, 200, 1)

    r = await client.get("/api/v1/dashboard/cashflow", headers=headers)
    assert r.status_code == 200
    payload = r.json()
    assert payload["window_days"] == 7

    u_before, u_after = _tenant_block(before, umber.id), _tenant_block(payload, umber.id)
    # Umber is VAT-registered (15%): 100 -> 115, 50 -> 57.50.
    assert float(u_after["incoming"]["total"]) - float(u_before["incoming"]["total"]) == pytest.approx(115 + 57.5)
    assert float(u_after["outgoing"]["total"]) - float(u_before["outgoing"]["total"]) == pytest.approx(40)
    assert float(u_after["net"]) - float(u_before["net"]) == pytest.approx(115 + 57.5 - 40)
    ours = {i["id"]: i for i in u_after["incoming"]["items"] if i["kind"] == "invoice"}
    assert ours[inv_current]["overdue"] is False
    assert ours[inv_overdue]["overdue"] is True
    assert ours[inv_current]["contact_name"] == "Cashflow Probe"

    f_before, f_after = _tenant_block(before, fern42.id), _tenant_block(payload, fern42.id)
    assert float(f_after["incoming"]["total"]) - float(f_before["incoming"]["total"]) == pytest.approx(200)
    assert float(f_after["outgoing"]["total"]) - float(f_before["outgoing"]["total"]) == pytest.approx(0)


@pytest.mark.asyncio
async def test_cashflow_is_cross_tenant_for_any_user(client: AsyncClient, fern42_user: User, tenants):
    """A Fern42-default user still sees the Umber column — the widget splits
    per company instead of filtering by the caller's active tenant."""
    umber, fern42 = tenants
    r = await client.get("/api/v1/dashboard/cashflow", headers=auth_headers(fern42_user))
    assert r.status_code == 200
    tenant_ids = {t["tenant_id"] for t in r.json()["tenants"]}
    assert tenant_ids == {umber.id, fern42.id}
    u = _tenant_block(r.json(), umber.id)
    assert float(u["incoming"]["total"]) > 0  # umber data from the test above is visible


@pytest.mark.asyncio
async def test_outstanding_has_no_window(client: AsyncClient, admin_user: User, tenants):
    """A document due far in the future moves outstanding but NOT the 7-day
    cashflow — both measured as deltas with our own documents, independent of
    whatever other modules seeded into the shared test DB."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Outstanding", "Probe")

    cash_before = (await client.get("/api/v1/dashboard/cashflow", headers=headers)).json()
    out_before = (await client.get("/api/v1/dashboard/outstanding", headers=headers)).json()

    inv_id = await _make_invoice(client, headers, person_id, umber.id, 300, 40)
    await _make_incoming(client, headers, umber.id, 25, 40)

    cash_after = (await client.get("/api/v1/dashboard/cashflow", headers=headers)).json()
    out_after = (await client.get("/api/v1/dashboard/outstanding", headers=headers)).json()
    assert out_after["window_days"] == 0

    u_cash_delta_in = (float(_tenant_block(cash_after, umber.id)["incoming"]["total"])
                       - float(_tenant_block(cash_before, umber.id)["incoming"]["total"]))
    u_cash_delta_out = (float(_tenant_block(cash_after, umber.id)["outgoing"]["total"])
                        - float(_tenant_block(cash_before, umber.id)["outgoing"]["total"]))
    u_out_delta_in = (float(_tenant_block(out_after, umber.id)["incoming"]["total"])
                      - float(_tenant_block(out_before, umber.id)["incoming"]["total"]))
    u_out_delta_out = (float(_tenant_block(out_after, umber.id)["outgoing"]["total"])
                       - float(_tenant_block(out_before, umber.id)["outgoing"]["total"]))

    # 40 days out: invisible to the 7-day window…
    assert u_cash_delta_in == pytest.approx(0)
    assert u_cash_delta_out == pytest.approx(0)
    # …but fully outstanding (Umber VAT: 300 -> 345).
    assert u_out_delta_in == pytest.approx(300 * 1.15)
    assert u_out_delta_out == pytest.approx(25)
    assert inv_id in {i["id"] for i in _tenant_block(out_after, umber.id)["incoming"]["items"] if i["kind"] == "invoice"}


# ------------------------------------------------- follow-ups became tasks


@pytest.mark.asyncio
async def test_note_follow_up_creates_open_task(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Followup", "Lifecycle")

    follow_up = (date.today() + timedelta(days=5)).isoformat()
    note = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Discussed the booking, call back next week.",
        "follow_up_date": follow_up,
    })
    assert note.status_code == 201
    assert note.json()["follow_up_date"] == follow_up
    note_id = note.json()["id"]

    tasks = await client.get("/api/v1/tasks", headers=headers, params={
        "contact_id": person_id, "contact_type": "person",
    })
    follow_task = next(t for t in tasks.json() if t["crm_note_id"] == note_id)
    assert follow_task["title"] == "Follow up: Followup Lifecycle"
    assert follow_task["description"] == "Discussed the booking, call back next week."
    assert follow_task["due_date"].startswith(follow_up)
    assert follow_task["due_date"].endswith("09:00:00")
    assert follow_task["visibility"] == "company"
    assert follow_task["contact_name"] == "Followup Lifecycle"

    # The note's history entry derives its date from the OPEN task.
    history = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    entry = next(e for e in history.json()["entries"] if e["id"] == note_id)
    assert entry["follow_up_date"] == follow_up

    # Completing the task clears the follow-up date on the contact page too.
    done = await client.put(f"/api/v1/tasks/{follow_task['id']}", headers=headers, json={
        "completed_at": "2026-07-25T10:00:00",
    })
    assert done.status_code == 200
    history = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    entry = next(e for e in history.json()["entries"] if e["id"] == note_id)
    assert entry["follow_up_date"] is None


@pytest.mark.asyncio
async def test_note_without_follow_up_creates_no_task(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "NoFollowup", "Note")
    note = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Just a note.",
    })
    assert note.status_code == 201
    tasks = await client.get("/api/v1/tasks", headers=headers, params={
        "contact_id": person_id, "contact_type": "person",
    })
    assert [t for t in tasks.json() if t["crm_note_id"] == note.json()["id"]] == []


@pytest.mark.asyncio
async def test_note_delete_removes_open_task_keeps_completed(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Delete", "Case")
    follow_up = (date.today() + timedelta(days=3)).isoformat()

    # Case 1: open follow-up task dies with its note.
    note1 = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Open follow-up.", "follow_up_date": follow_up,
    })
    note1_id = note1.json()["id"]
    tasks = (await client.get("/api/v1/tasks", headers=headers, params={
        "contact_id": person_id, "contact_type": "person",
    })).json()
    open_task = next(t for t in tasks if t["crm_note_id"] == note1_id)
    r = await client.delete(f"/api/v1/persons/{person_id}/notes/{note1_id}", headers=headers)
    assert r.status_code == 204
    gone = await client.get(f"/api/v1/tasks/{open_task['id']}", headers=headers)
    assert gone.status_code == 404

    # Case 2: completed follow-up task survives its note, back-reference nulled.
    note2 = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Completed follow-up.", "follow_up_date": follow_up,
    })
    note2_id = note2.json()["id"]
    tasks = (await client.get("/api/v1/tasks", headers=headers, params={
        "contact_id": person_id, "contact_type": "person",
    })).json()
    done_task = next(t for t in tasks if t["crm_note_id"] == note2_id)
    await client.put(f"/api/v1/tasks/{done_task['id']}", headers=headers, json={
        "completed_at": "2026-07-25T10:00:00",
    })
    r = await client.delete(f"/api/v1/persons/{person_id}/notes/{note2_id}", headers=headers)
    assert r.status_code == 204
    kept = await client.get(f"/api/v1/tasks/{done_task['id']}", headers=headers)
    assert kept.status_code == 200
    assert kept.json()["crm_note_id"] is None
    assert kept.json()["completed_at"] is not None


@pytest.mark.asyncio
async def test_followups_endpoint_is_gone(client: AsyncClient, admin_user: User):
    r = await client.get("/api/v1/followups", headers=auth_headers(admin_user))
    assert r.status_code == 404


# ── POS takings card (extra round, 2026-07-29) ───────────────────────

@pytest.mark.asyncio
async def test_pos_today_counts_settled_sales_of_the_active_company(
    client: AsyncClient, admin_user: User
):
    """the operator: "bei pos und company ai steht immer noch planned". POS exists
    since Session 16, so the placeholder became a real card — takings only,
    kept apart from cashflow/outstanding (D85: taken money vs expected money)."""
    headers = auth_headers(admin_user)
    product = (await client.post("/api/v1/pos/products", headers=headers, json={
        "name": "Dashboard Beer", "price": "35.00",
    })).json()
    for _ in range(2):
        r = await client.post("/api/v1/pos/sales", headers=headers, json={
            "lines": [{"product_id": product["id"], "quantity": "1"}],
        })
        assert r.status_code == 201
        await client.put(f"/api/v1/pos/sales/{r.json()['id']}/books", headers=headers,
                         json={"action": "record"})
    # Nobody recorded this one, so it is no taking (FIN-PL-1).
    await client.post("/api/v1/pos/sales", headers=headers, json={
        "lines": [{"product_id": product["id"], "quantity": "1"}],
    })
    voided = (await client.post("/api/v1/pos/sales", headers=headers, json={
        "lines": [{"product_id": product["id"], "quantity": "1"}],
    })).json()
    await client.post(f"/api/v1/pos/sales/{voided['id']}/void", headers=headers,
                      json={"reason": "mis-punch"})

    r = await client.get("/api/v1/dashboard/pos-today", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["sale_count"] == 2                 # the void does not count
    assert body["voided_count"] == 1               # but it is not hidden either
    # POS prices are VAT-inclusive (Session 16), so two beers at 35 are 70.
    assert float(body["total"]) == 70.00
    assert body["tenant_id"] == admin_user.default_tenant_id
    assert [m["method"] for m in body["by_method"]] == ["cash"]


@pytest.mark.asyncio
async def test_pos_today_needs_the_pos_module(client: AsyncClient, admin_user: User):
    """An aggregation surface serves another module's data — holding
    "dashboard" is never enough (the rule from Session 12)."""
    from tests.test_permissions import _make_restricted_user

    _, headers = await _make_restricted_user(
        client, auth_headers(admin_user), admin_user.default_tenant_id,
        "nopos@example.com", modules={"dashboard": "view"},
    )
    r = await client.get("/api/v1/dashboard/pos-today", headers=headers)
    assert r.status_code == 403
    # And the customize panel does not offer a card it could not fill.
    config = await client.get("/api/v1/dashboard/config", headers=headers)
    assert "pos" not in {w["key"] for w in config.json()["widgets"]}
