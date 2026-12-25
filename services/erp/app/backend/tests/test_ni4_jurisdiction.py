"""NI-4: South African law as a package per company, VAT rate per company.

What the session makes a condition, as tests:

    package          one registry, one ZA package; codes validated; the
                     first-run proposal follows the holiday country
    neutral company  (a company WITHOUT a jurisdiction) gets no ZA rule
                     anywhere: no public holidays in leave counting, no BCEA
                     gates, no seed, no contract/certificate/SARS export, no
                     UIF task, no ID check digit, staff money in its currency
    ZA company       everything as before (the fixture companies carry ZA,
                     like the bot's after migration a4c8e2f1d7b9)
    VAT              rate per company with the package as default; required
                     when VAT is on and there is no package; stored with the
                     invoice and the sale, so a document keeps its day's rate
    rights           /tenants/jurisdictions admin only; the jurisdiction on
                     /tenants/basic only for companies the user may hold

The neutral company is created per test through the real route and never
changes the two shared fixture companies.
"""
from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app import jurisdictions
from app.jurisdictions import za
from app.models.invoice import Invoice
from app.models.leave_type import ACCRUAL_CYCLE_12, ACCRUAL_CYCLE_36, LeaveType
from app.models.tenant import Tenant
from app.services import leave_balance
from app.utils.workdays import WorkWeek, count_workdays, tenant_working_days
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_ni2b_modules import _setup_body, empty_installation  # noqa: F401

HERITAGE_WEEK = (date(2026, 9, 21), date(2026, 9, 25))  # Mon-Fri, Thu 24 Sep = Heritage Day
WEEKDAYS = {0, 1, 2, 3, 4}


# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def neutral(client: AsyncClient, admin_user, fixture_session):
    """A fresh company without a jurisdiction, in CHF, and an admin whose
    active company it is. Yields (tenant_id, headers).

    ⚠️ Teardown takes every right on the company away again. Creating it gives
    the shared `admin_user` the company (the creator always gets it), and the
    company cannot be deleted once it holds employees or invoices. Left alone,
    `test_permissions` finds twelve extra companies on the admin, fails before
    it switches the admin back to Umber — and every later module then runs as
    Fern42 (the full run of 2026-09-26: 15 failures from this one leak)."""
    from sqlmodel import delete

    from app.models.user_permission import UserTenantPermission

    tenant_id, headers = await _neutral_company(client, admin_user)
    yield tenant_id, headers
    await fixture_session.exec(delete(UserTenantPermission).where(UserTenantPermission.tenant_id == tenant_id))
    await fixture_session.commit()


async def _neutral_company(client: AsyncClient, admin_user) -> tuple[int, dict]:
    admin_headers = auth_headers(admin_user)
    r = await client.post("/api/v1/tenants", headers=admin_headers, json={
        "display_name": f"Neutral {uuid.uuid4().hex[:6]} AG",
    })
    assert r.status_code == 201, r.text
    tenant = r.json()
    assert tenant["jurisdiction"] is None, "a new company follows no country's law until someone says so"
    r = await client.put(f"/api/v1/tenants/{tenant['id']}", headers=admin_headers, json={"currency": "CHF"})
    assert r.status_code == 200, r.text
    headers = await create_user_with_modules(
        client, admin_headers, tenant["id"], f"ni4-{uuid.uuid4().hex[:8]}@example.com",
        {"staff": "manage", "finance": "manage", "pos": "manage", "contacts": "manage"},
        role="admin",
    )
    return tenant["id"], headers


async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Neutral", "last_name": "Worker",
        "employment_type": "permanent", "hire_date": "2026-01-05",
        "salary_amount": "5000.00",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ── the package ──────────────────────────────────────────────────────────────


def test_registry_holds_exactly_the_south_african_package():
    assert set(jurisdictions.REGISTRY) == {"ZA"}
    assert jurisdictions.get("ZA") is za.PACKAGE
    assert jurisdictions.get(None) is None and jurisdictions.get("CH") is None
    assert za.PACKAGE.staff_notice == "Staff is configured for South Africa (BCEA/UIF/SARS)."


def test_codes_are_validated_and_normalised():
    assert jurisdictions.validate_code(" za ") == "ZA"
    assert jurisdictions.validate_code("") is None and jurisdictions.validate_code(None) is None
    with pytest.raises(ValueError):
        jurisdictions.validate_code("CH")


def test_first_run_proposal_follows_the_holiday_country():
    assert jurisdictions.suggest_for_holiday_country("ZA") == "ZA"
    assert jurisdictions.suggest_for_holiday_country("CH") is None
    assert jurisdictions.suggest_for_holiday_country(None) is None


def test_vat_labels_and_the_default_rule():
    assert jurisdictions.vat_rate_label(Decimal("0.15")) == "15%"
    assert jurisdictions.vat_rate_label(Decimal("0.0810")) == "8.1%"
    assert jurisdictions.vat_rate_label(None) == ""
    za_company = Tenant(name="x", display_name="x", jurisdiction="ZA")
    assert jurisdictions.effective_vat_rate(za_company) == Decimal("0.15")
    za_company.vat_rate = Decimal("0.1400")
    assert jurisdictions.effective_vat_rate(za_company) == Decimal("0.1400"), "own rate wins"
    assert jurisdictions.effective_vat_rate(Tenant(name="y", display_name="y")) is None
    stored = jurisdictions.stored_vat_rate_label(Decimal("0.15"), Tenant(name="z", display_name="z"))
    assert stored == "15%", "a stored rate is printed even where the company has none today"


# ── leave counting ───────────────────────────────────────────────────────────


def test_leave_counting_follows_the_company():
    """Heritage Day week: four days for a South African company, five for one
    without a jurisdiction — the neutral case must not subtract ZA holidays."""
    assert count_workdays(*HERITAGE_WEEK, WorkWeek(WEEKDAYS, za.PACKAGE)) == 4
    assert count_workdays(*HERITAGE_WEEK, WorkWeek(WEEKDAYS, None)) == 5
    assert tenant_working_days(Tenant(name="n", display_name="n")).jurisdiction is None
    assert tenant_working_days(Tenant(name="z", display_name="z", jurisdiction="ZA")).jurisdiction is za.PACKAGE


def test_a_plain_set_is_refused_not_read_as_no_holidays():
    """The failure this guards against is silent: a caller that forgot the
    company would count Heritage Day as leave taken and nobody would notice."""
    with pytest.raises(TypeError):
        count_workdays(*HERITAGE_WEEK, set(WEEKDAYS))
    with pytest.raises(TypeError):
        leave_balance.base_entitlement(LeaveType(tenant_id=1, code="annual", name_display="A"), set(WEEKDAYS))


def test_sick_pot_is_bcea_only_under_the_package():
    sick = LeaveType(tenant_id=1, code="sick", name_display="Sick", accrual_mode=ACCRUAL_CYCLE_36)
    assert leave_balance.base_entitlement(sick, WorkWeek(WEEKDAYS, za.PACKAGE)) == Decimal("30")
    assert leave_balance.base_entitlement(sick, WorkWeek(WEEKDAYS, None)) == Decimal("0")
    sick.default_days_per_cycle = Decimal("10")
    assert leave_balance.base_entitlement(sick, WorkWeek(WEEKDAYS, None)) == Decimal("10"), (
        "without a package the type's own figure applies"
    )


async def test_holiday_layer_is_the_companys(client: AsyncClient, admin_user, neutral):
    window = "from=2026-09-20&to=2026-09-30"
    r = await client.get(f"/api/v1/leave/holidays?{window}", headers=auth_headers(admin_user))
    assert [h["name"] for h in r.json()] == ["Heritage Day"], "the fixture company is South African"
    _, headers = neutral
    r = await client.get(f"/api/v1/leave/holidays?{window}", headers=headers)
    assert r.status_code == 200 and r.json() == []


async def test_neutral_leave_request_counts_heritage_day(client: AsyncClient, neutral):
    _, headers = neutral
    emp = await _employee(client, headers)
    r = await client.post("/api/v1/leave/types", headers=headers, json={
        "code": "annual", "name_display": "Holidays", "default_days_per_cycle": "25",
    })
    assert r.status_code == 201, r.text
    r = await client.post("/api/v1/leave/requests", headers=headers, json={
        "employee_id": emp["id"], "leave_type_id": r.json()["id"],
        "start_date": HERITAGE_WEEK[0].isoformat(), "end_date": HERITAGE_WEEK[1].isoformat(),
    })
    assert r.status_code == 201, r.text
    assert Decimal(r.json()["workdays_count"]) == 5


async def test_no_statutory_gate_without_the_package(client: AsyncClient, neutral):
    """Family responsibility leave is closed for four months under the BCEA
    (s27(2)). A company without a jurisdiction gets the plain pot."""
    _, headers = neutral
    hired = date.today() - timedelta(days=30)
    emp = await _employee(client, headers, hire_date=hired.isoformat())
    r = await client.post("/api/v1/leave/types", headers=headers, json={
        "code": "family_responsibility", "name_display": "Family", "default_days_per_cycle": "3",
        "accrual_mode": ACCRUAL_CYCLE_12,
    })
    assert r.status_code == 201, r.text
    balance = (await client.get(f"/api/v1/leave/employees/{emp['id']}/balance", headers=headers)).json()
    family = next(i for i in balance["items"] if i["code"] == "family_responsibility")
    assert family["accrual_basis"] == leave_balance.BASIS_FULL_CYCLE
    assert Decimal(family["remaining_days"]) == Decimal("3")


async def test_seed_defaults_needs_a_jurisdiction(client: AsyncClient, neutral):
    _, headers = neutral
    r = await client.post("/api/v1/leave/types/seed-defaults", headers=headers)
    assert r.status_code == 409 and "no jurisdiction" in r.json()["detail"]
    assert (await client.get("/api/v1/leave/types", headers=headers)).json() == []


async def test_no_public_holiday_credit_without_a_jurisdiction(client: AsyncClient, neutral):
    _, headers = neutral
    emp = await _employee(client, headers)
    r = await client.post("/api/v1/leave/credits", headers=headers, json={
        "employee_id": emp["id"], "worked_on": "2026-09-24", "occasion": "public_holiday",
    })
    assert r.status_code == 400 and "no public holidays" in r.json()["detail"]


# ── documents and registrations ──────────────────────────────────────────────


async def test_employment_documents_are_refused_without_a_jurisdiction(client: AsyncClient, neutral):
    _, headers = neutral
    emp = await _employee(client, headers, hire_date="2025-01-06")
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers, json={
        "start_date": "2025-01-06", "salary_amount": "5000.00",
    })
    assert r.status_code == 201, r.text
    contract_id = r.json()["id"]
    refused = {
        "contract": f"/api/v1/staff/employees/{emp['id']}/contracts/{contract_id}/pdf",
        "information form": f"/api/v1/staff/employees/{emp['id']}/information-form/pdf",
        "certificate of service": f"/api/v1/staff/employees/{emp['id']}/certificate-of-service/pdf",
        "SARS export": "/api/v1/staff/export/sars",
    }
    for what, url in refused.items():
        r = await client.get(url, headers=headers)
        assert r.status_code == 409, (what, r.status_code, r.text)
        assert "needs a jurisdiction" in r.json()["detail"], what


async def test_the_same_documents_render_for_a_south_african_company(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, hire_date="2025-01-06", first_name="Za")
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/certificate-of-service/pdf", headers=headers)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    r = await client.get("/api/v1/staff/export/sars", headers=headers)
    assert r.status_code == 200


async def test_no_uif_task_without_a_jurisdiction(client: AsyncClient, neutral, fixture_session):
    from sqlmodel import select
    from app.models.task import Task

    _, headers = neutral
    emp = await _employee(client, headers, uif_contributor=True, last_name=f"Uif{uuid.uuid4().hex[:5]}")
    titles = list((await fixture_session.exec(
        select(Task.title).where(Task.title.contains(emp["last_name"]))
    )).all())
    await fixture_session.commit()
    assert any(t.startswith("Contract signed") for t in titles), titles
    assert not any("UIF" in t for t in titles), titles


# ── money ────────────────────────────────────────────────────────────────────


async def test_staff_money_is_the_companys_currency(client: AsyncClient, neutral):
    _, headers = neutral
    emp = await _employee(client, headers, working_hours_per_day="8.00", working_days_per_week=5)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/rate-preview?basis=hourly&amount=40", headers=headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["formula"].startswith("40 CHF/hr"), r.json()["formula"]
    payroll = (await client.get("/api/v1/staff/payroll/summary", headers=headers)).json()
    assert payroll["currency"] == "CHF"


async def test_payroll_of_a_south_african_company_is_still_rand(client: AsyncClient, admin_user):
    payroll = (await client.get("/api/v1/staff/payroll/summary", headers=auth_headers(admin_user))).json()
    assert payroll["currency"] == "ZAR"


# ── company settings ─────────────────────────────────────────────────────────


async def test_jurisdiction_and_vat_rate_in_company_settings(client: AsyncClient, admin_user, neutral):
    tid, _ = neutral
    headers = auth_headers(admin_user)
    url = f"/api/v1/tenants/{tid}"

    r = await client.put(url, headers=headers, json={"jurisdiction": "CH"})
    assert r.status_code == 400 and "No jurisdiction package for CH" in r.json()["detail"]

    r = await client.put(url, headers=headers, json={"vat_enabled": True})
    assert r.status_code == 400 and "Enter the VAT rate" in r.json()["detail"]

    r = await client.put(url, headers=headers, json={"vat_enabled": True, "vat_rate_percent": "8.1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert Decimal(body["vat_rate_percent"]) == Decimal("8.1")
    assert Decimal(body["vat_rate_percent_effective"]) == Decimal("8.1")

    for bad in ("51", "-1", "8.125"):
        r = await client.put(url, headers=headers, json={"vat_rate_percent": bad})
        assert r.status_code == 400, bad

    r = await client.put(url, headers=headers, json={"jurisdiction": "za", "vat_rate_percent": None})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["jurisdiction"] == "ZA"
    assert body["jurisdiction_detail"]["staff_notice"] == za.PACKAGE.staff_notice
    assert Decimal(body["vat_rate_percent_effective"]) == Decimal("15"), "the package's default"
    assert body["vat_rate_percent"] is None

    r = await client.put(url, headers=headers, json={"jurisdiction": None})
    assert r.status_code == 400, "VAT on, no package, no rate: refused"
    r = await client.put(url, headers=headers, json={"jurisdiction": None, "vat_enabled": False})
    assert r.status_code == 200 and r.json()["jurisdiction"] is None


async def test_jurisdictions_route_is_admin_only(client: AsyncClient, admin_user, fern42_user):
    r = await client.get("/api/v1/tenants/jurisdictions", headers=auth_headers(admin_user))
    assert r.status_code == 200
    assert [j["code"] for j in r.json()] == ["ZA"]
    assert Decimal(r.json()[0]["vat_rate_percent"]) == Decimal("15")
    assert (await client.get("/api/v1/tenants/jurisdictions", headers=auth_headers(fern42_user))).status_code == 403


async def test_basic_carries_the_jurisdiction_only_for_held_companies(
    client: AsyncClient, admin_user, fern42_user, tenants, neutral,
):
    """Isolation: the neutral company is not among a user's rows unless the
    user holds it; the fixture companies show their package."""
    tid, headers = neutral
    umber, fern42 = tenants
    rows = {t["id"]: t for t in (await client.get("/api/v1/tenants/basic", headers=headers)).json()}
    assert rows[tid]["jurisdiction"] is None
    others = {t["id"]: t for t in (await client.get("/api/v1/tenants/basic", headers=auth_headers(fern42_user))).json()}
    assert tid not in others
    assert others[fern42.id]["jurisdiction"]["code"] == "ZA"


# ── VAT on documents ─────────────────────────────────────────────────────────


async def test_invoice_stores_its_rate_and_keeps_it(client: AsyncClient, admin_user, neutral, fixture_session):
    from app.services.pdf import render_invoice_html

    tid, headers = neutral
    admin_headers = auth_headers(admin_user)
    r = await client.put(f"/api/v1/tenants/{tid}", headers=admin_headers, json={
        "vat_enabled": True, "vat_rate_percent": "8.1",
    })
    assert r.status_code == 200, r.text
    person = (await client.post("/api/v1/persons", headers=headers, json={"first_name": "Vat", "last_name": "Swiss"})).json()
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": tid, "recipient_person_id": person["id"], "issue_date": "2026-09-01",
        "line_items": [{"description": "Work", "quantity": 1, "unit_price": 1000}],
    })
    assert r.status_code == 201, r.text
    assert Decimal(r.json()["vat_amount"]) == Decimal("81.00")
    inv_id = r.json()["id"]

    # The rate changes afterwards; the invoice keeps the one it was written at.
    r = await client.put(f"/api/v1/tenants/{tid}", headers=admin_headers, json={"vat_rate_percent": "7.7"})
    assert r.status_code == 200, r.text
    inv = await fixture_session.get(Invoice, inv_id)
    tenant = await fixture_session.get(Tenant, tid)
    await fixture_session.refresh(tenant)
    await fixture_session.commit()
    assert inv.vat_rate == Decimal("0.0810")
    html = render_invoice_html(inv, [], tenant, None, None)
    assert "VAT Amount (8.1%)" in html


async def test_south_african_invoice_still_prints_fifteen_percent(client: AsyncClient, admin_user, fixture_session):
    from app.services.pdf import render_invoice_html

    headers = auth_headers(admin_user)
    person = (await client.post("/api/v1/persons", headers=headers, json={"first_name": "Vat", "last_name": "Za"})).json()
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person["id"], "issue_date": "2026-09-01",
        "line_items": [{"description": "Work", "quantity": 2, "unit_price": 100}],
    })
    assert r.status_code == 201, r.text
    assert Decimal(r.json()["vat_amount"]) == Decimal("30.00")
    inv = await fixture_session.get(Invoice, r.json()["id"])
    tenant = await fixture_session.get(Tenant, inv.tenant_id)
    await fixture_session.commit()
    assert inv.vat_rate == Decimal("0.1500")
    assert "VAT Amount (15%)" in render_invoice_html(inv, [], tenant, None, None)


async def test_pos_sale_takes_the_companys_rate(client: AsyncClient, admin_user, neutral):
    tid, headers = neutral
    r = await client.put(f"/api/v1/tenants/{tid}", headers=auth_headers(admin_user), json={
        "vat_enabled": True, "vat_rate_percent": "8.1",
    })
    assert r.status_code == 200, r.text
    product = (await client.post("/api/v1/pos/products", headers=headers, json={"name": "Coffee", "price": "10.81"})).json()
    r = await client.post("/api/v1/pos/sales", headers=headers, json={
        "lines": [{"product_id": product["id"], "quantity": 100}], "payment_method": "cash",
    })
    assert r.status_code == 201, r.text
    sale = r.json()
    assert Decimal(sale["total_amount"]) == Decimal("1081.00")
    assert Decimal(sale["vat_amount"]) == Decimal("81.00"), "8.1 % taken out of the shelf price"


# ── first run ────────────────────────────────────────────────────────────────


async def test_setup_proposes_the_package_from_the_holiday_country(
    client: AsyncClient, empty_installation,  # noqa: F811
):
    from sqlmodel import select

    body = _setup_body("ni4-setup@example.com")
    body["regional"] = {
        "time_zone": "Africa/Johannesburg", "currency": "ZAR", "locale": "en-ZA",
        "holiday_country": "ZA", "holiday_region": None,
    }
    r = await client.post("/api/v1/setup", json=body)
    assert r.status_code == 201, r.text
    async with empty_installation() as s:
        codes = (await s.exec(select(Tenant.jurisdiction))).all()
    assert codes == ["ZA"]


async def test_setup_proposes_nothing_without_a_package(
    client: AsyncClient, empty_installation,  # noqa: F811
):
    from sqlmodel import select

    r = await client.post("/api/v1/setup", json=_setup_body("ni4-setup-ch@example.com"))
    assert r.status_code == 201, r.text
    async with empty_installation() as s:
        codes = (await s.exec(select(Tenant.jurisdiction))).all()
    assert codes == [None], "a Swiss installation gets no South African law"
