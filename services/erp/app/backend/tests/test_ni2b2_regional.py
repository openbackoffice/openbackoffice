"""NI-2 b2: time zone, currency, number format and public holidays per installation.

What the session makes a condition, as tests:

    /instance/regional  admin only, validated, the cache follows at once
    /branding           carries time zone, currency, locale — before login
    time zone           business day boundaries move with it
    currency            a company may override it; new rows, the PDF symbol,
                        the dashboard and `/tenants/basic` follow
    holidays            the calendar follows country + region, "none" is none,
                        leave counting stays South African
    /setup              stores all of it, refuses a bad value, and offers the
                        choice lists only while it is open

⚠️ Two process-wide things are touched here. The regional CACHE is reset by the
autouse `regional_as_the bot` around every test. The ROWS in the shared test
database are not — `regional_rows` deletes them afterwards, otherwise the next
`GET /instance/regional` anywhere in the run would load Zurich.

⚠️ `fixture_session` is shared across the whole run (NI-2 a): no `expire_all()`,
no `rollback()`, `commit()` after a pure read.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

import pytest_asyncio
from httpx import AsyncClient
from sqlmodel import delete, select

from app.core import regional
from app.core.timezone import business_day_bounds, business_tz
from app.models.app_setting import AppSetting
from app.models.tenant import Tenant
from app.utils.workdays import public_holidays_in
from tests.conftest import auth_headers, create_user_with_modules
from tests.test_ni2b_modules import SETUP_PASSWORD, _setup_body, empty_installation  # noqa: F401

ZURICH = {
    "time_zone": "Europe/Zurich", "currency": "CHF", "locale": "en-CH",
    "holiday_country": "CH", "holiday_region": "ZH",
}


@pytest_asyncio.fixture
async def regional_rows(fixture_session):
    """Yield, then remove every regional row this test wrote."""
    yield
    await fixture_session.exec(delete(AppSetting).where(AppSetting.key.in_(regional.KEYS)))
    await fixture_session.commit()


@pytest_asyncio.fixture
async def tenant_currency(client: AsyncClient, admin_user, tenants):
    """Set a company's own currency through the real route; always clear it."""
    headers = auth_headers(admin_user)
    touched: list[int] = []

    async def set_currency(tenant_id: int, code: str | None):
        touched.append(tenant_id)
        return await client.put(f"/api/v1/tenants/{tenant_id}", headers=headers, json={"currency": code})

    yield set_currency
    for tid in touched:
        await client.put(f"/api/v1/tenants/{tid}", headers=headers, json={"currency": None})


def _holidays(entries: list[dict]) -> dict[str, str]:
    return {e["entry_date"]: e["title"] for e in entries if e["type"] == "holiday"}


# ── the settings route ───────────────────────────────────────────────────────


async def test_regional_route_is_admin_only(client: AsyncClient, fern42_user):
    headers = auth_headers(fern42_user)
    assert (await client.get("/api/v1/instance/regional", headers=headers)).status_code == 403
    r = await client.put("/api/v1/instance/regional", headers=headers, json=ZURICH)
    assert r.status_code == 403
    assert regional.current().time_zone == "Africa/Johannesburg", "a refused write changed nothing"


async def test_regional_round_trip_moves_the_cache_and_branding(
    client: AsyncClient, admin_user, regional_rows, fixture_session,
):
    headers = auth_headers(admin_user)
    r = await client.put(
        "/api/v1/instance/regional", headers=headers,
        json={**ZURICH, "currency": "chf", "holiday_country": "ch", "holiday_region": "zh"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["values"] == ZURICH, "normalised: upper-case codes"

    assert business_tz().key == "Europe/Zurich", "the cache follows the write at once"
    rows = dict((await fixture_session.exec(
        select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(regional.KEYS))
    )).all())
    await fixture_session.commit()
    assert rows["instance_time_zone"] == "Europe/Zurich" and rows["instance_holiday_region"] == "ZH"

    # Public, no token: the login page formats dates too.
    b = (await client.get("/api/v1/branding")).json()
    assert (b["time_zone"], b["currency"], b["locale"]) == ("Europe/Zurich", "CHF", "en-CH")

    # GET reads the rows, not only the cache.
    regional.set_current(regional.FALLBACK)
    got = (await client.get("/api/v1/instance/regional", headers=headers)).json()
    assert got["values"] == ZURICH
    options = got["options"]
    assert "Europe/Zurich" in options["time_zones"]
    assert {"code": "ZAR", "label": "R"} in options["currencies"]
    assert all(l["code"].startswith("en-") for l in options["locales"]), "English formats only"
    ch = next(c for c in options["holiday_countries"] if c["code"] == "CH")
    assert {"code": "ZH", "label": "Zürich"} in ch["regions"]


async def test_regional_refuses_what_it_cannot_run_on(client: AsyncClient, admin_user, regional_rows):
    headers = auth_headers(admin_user)
    for bad in (
        {"time_zone": "Mars/Olympus"},
        {"currency": "XYZ"},
        {"locale": "de-CH"},  # German month names in an English UI
        {"holiday_country": "XX"},
        {"holiday_region": "ZZ"},
    ):
        r = await client.put("/api/v1/instance/regional", headers=headers, json={**ZURICH, **bad})
        assert r.status_code == 422, (bad, r.text)
    assert regional.current().currency == "ZAR"

    # No country means no region, silently: the region cannot stand alone.
    r = await client.put(
        "/api/v1/instance/regional", headers=headers,
        json={**ZURICH, "holiday_country": None, "holiday_region": "ZH"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["values"]["holiday_region"] is None


def test_a_damaged_row_falls_back_on_its_own():
    value = regional._from_rows({
        "instance_time_zone": "Not/AZone", "instance_currency": "chf", "instance_locale": "en-CH",
    })
    assert value.time_zone == regional.FALLBACK.time_zone
    assert (value.currency, value.locale) == ("CHF", "en-CH"), "one bad row does not take the rest"
    assert value.holiday_country is None


async def test_an_installation_that_never_chose_is_neutral(client: AsyncClient):
    regional.set_current(regional.FALLBACK)
    b = (await client.get("/api/v1/branding")).json()
    assert (b["time_zone"], b["currency"], b["locale"]) == ("UTC", "EUR", "en-GB")


# ── time zone ────────────────────────────────────────────────────────────────


def test_business_day_bounds_follow_the_installation():
    # 15 January: Johannesburg is UTC+2, Zurich UTC+1 (no summer time yet).
    assert business_day_bounds(date(2026, 1, 15), date(2026, 1, 15))[0] == datetime(2026, 1, 14, 22, 0)
    regional.set_current(regional.Regional("Europe/Zurich", "CHF", "en-CH", None, None))
    assert business_day_bounds(date(2026, 1, 15), date(2026, 1, 15))[0] == datetime(2026, 1, 14, 23, 0)


# ── holidays ─────────────────────────────────────────────────────────────────

# 25 July to 25 September: CH National Day (1 Aug), ZA Women's Day (9 Aug) and
# Heritage Day (24 Sep). 62 days is the calendar route's limit.
WINDOW = "start=2026-07-25&end=2026-09-25"


async def test_calendar_holidays_follow_country_and_region(client: AsyncClient, admin_user):
    headers = auth_headers(admin_user)

    za = _holidays((await client.get(f"/api/v1/calendar?{WINDOW}", headers=headers)).json()["entries"])
    assert za.get("2026-09-24") == "Heritage Day", "juniper reads exactly as before"
    assert "2026-08-01" not in za

    regional.set_current(regional.Regional("Europe/Zurich", "CHF", "en-CH", "CH", "ZH"))
    ch = _holidays((await client.get(f"/api/v1/calendar?{WINDOW}", headers=headers)).json()["entries"])
    assert "2026-09-24" not in ch, "the b1 finding: no Heritage Day on a Swiss installation"
    assert ch.get("2026-08-01") == "National Day"

    regional.set_current(regional.Regional("UTC", "EUR", "en-GB", None, None))
    none = _holidays((await client.get(f"/api/v1/calendar?{WINDOW}", headers=headers)).json()["entries"])
    assert none == {}


async def test_holiday_names_are_english_where_the_country_default_is_not(client: AsyncClient, admin_user):
    regional.set_current(regional.Regional("Europe/Berlin", "EUR", "en-DE", "DE", None))
    r = await client.get("/api/v1/calendar?start=2026-10-01&end=2026-10-05", headers=auth_headers(admin_user))
    assert _holidays(r.json()["entries"]).get("2026-10-03") == "German Unity Day"


async def test_leave_counting_stays_south_african(client: AsyncClient, admin_user):
    """Leave counting follows the COMPANY's jurisdiction (NI-4), so a Swiss
    installation calendar must not change how many days a leave request costs
    for a South African company."""
    regional.set_current(regional.Regional("Europe/Zurich", "CHF", "en-CH", "CH", "ZH"))
    assert date(2026, 9, 24) in public_holidays_in("ZA", [2026])
    r = await client.get(
        "/api/v1/leave/holidays?from=2026-09-20&to=2026-09-30", headers=auth_headers(admin_user),
    )
    assert r.status_code == 200, r.text
    assert [h["name"] for h in r.json()] == ["Heritage Day"]


# ── currency ─────────────────────────────────────────────────────────────────


async def test_company_currency_overrides_the_installation(
    client: AsyncClient, admin_user, tenants, tenant_currency,
):
    umber, fern42 = tenants
    r = await tenant_currency(fern42.id, "chf")
    assert r.status_code == 200, r.text
    assert (r.json()["currency"], r.json()["currency_effective"]) == ("CHF", "CHF")
    assert (await tenant_currency(fern42.id, "XYZ")).status_code == 400

    basic = {t["name"]: t["currency"] for t in (await client.get(
        "/api/v1/tenants/basic", headers=auth_headers(admin_user),
    )).json()}
    assert basic["fern42"] == "CHF" and basic["umber_works"] == "ZAR"

    # Tenant isolation: the new field travels only on rows the user may see.
    # A user holding exactly one company (the shared fixtures hold both).
    only_farm = await create_user_with_modules(
        client, auth_headers(admin_user), fern42.id, f"regional-{uuid.uuid4().hex[:8]}@example.com",
        {"finance": "view"},
    )
    mine = (await client.get("/api/v1/tenants/basic", headers=only_farm)).json()
    assert {t["name"] for t in mine} == {"fern42"} and mine[0]["currency"] == "CHF"

    # Back to the installation's.
    r = await tenant_currency(fern42.id, "")
    assert (r.json()["currency"], r.json()["currency_effective"]) == (None, "ZAR")


async def test_new_invoice_takes_its_company_currency_and_the_pdf_its_symbol(
    client: AsyncClient, fern42_user, tenants, tenant_currency, fixture_session,
):
    from app.models.invoice import Invoice, InvoiceLineItem
    from app.services.pdf import render_invoice_html

    _, fern42 = tenants
    headers = auth_headers(fern42_user)
    p = await client.post("/api/v1/persons", headers=headers, json={"first_name": "Regional", "last_name": "Buyer"})

    async def make() -> int:
        r = await client.post("/api/v1/invoices", headers=headers, json={
            "recipient_person_id": p.json()["id"], "issue_date": "2026-09-26",
            "line_items": [{"description": "Night", "quantity": 1, "unit_price": "100.00"}],
        })
        assert r.status_code == 201, r.text
        return r.json()["id"]

    zar_id = await make()
    await tenant_currency(fern42.id, "CHF")
    chf_id = await make()

    for inv_id, currency, printed in ((zar_id, "ZAR", "R 100.00"), (chf_id, "CHF", "CHF 100.00")):
        inv = (await fixture_session.exec(select(Invoice).where(Invoice.id == inv_id))).one()
        items = (await fixture_session.exec(
            select(InvoiceLineItem).where(InvoiceLineItem.invoice_id == inv_id)
        )).all()
        tenant = (await fixture_session.exec(select(Tenant).where(Tenant.id == fern42.id))).one()
        await fixture_session.commit()
        assert inv.currency == currency, "a stored invoice keeps what it was issued in"
        html = render_invoice_html(inv, list(items), tenant, None, None)
        assert printed in html, (currency, printed)


async def test_incoming_invoice_and_dashboard_follow_the_company(
    client: AsyncClient, admin_user, fern42_user, tenants, tenant_currency,
):
    _, fern42 = tenants
    await tenant_currency(fern42.id, "CHF")
    headers = auth_headers(fern42_user)
    base = {
        "counterparty_name": "Regional Supplier", "amount": "50.00",
        "issue_date": "2026-09-26", "due_date": "2026-10-26",
    }
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json=base)
    assert r.status_code == 201, r.text
    assert r.json()["currency"] == "CHF"
    r = await client.post("/api/v1/incoming-invoices", headers=headers, json={**base, "currency": "usd"})
    assert r.json()["currency"] == "USD", "a stated currency wins"

    cash = (await client.get("/api/v1/dashboard/cashflow", headers=auth_headers(admin_user))).json()
    by_name = {t["tenant_name"]: t["currency"] for t in cash["tenants"]}
    assert by_name[fern42.display_name] == "CHF"
    assert "ZAR" in by_name.values(), "the other company stays on the installation's"


# ── the first run ────────────────────────────────────────────────────────────


async def test_setup_stores_the_regional_values(client: AsyncClient, empty_installation):  # noqa: F811
    status = (await client.get("/api/v1/setup")).json()
    assert status["needed"] is True
    opts = status["regional_options"]
    assert "Europe/Zurich" in opts["time_zones"] and {"code": "en-CH", "label": "English (Switzerland)"} in opts["locales"]

    bad = _setup_body("regional@example.com")
    bad["regional"] = {**bad["regional"], "time_zone": "Mars/Olympus"}
    assert (await client.post("/api/v1/setup", json=bad)).status_code == 422
    assert (await client.get("/api/v1/setup")).json()["needed"] is True, "nothing created"

    no_regional = _setup_body("regional@example.com")
    del no_regional["regional"]
    assert (await client.post("/api/v1/setup", json=no_regional)).status_code == 422

    r = await client.post("/api/v1/setup", json=_setup_body("regional@example.com"))
    assert r.status_code == 201, r.text
    assert regional.current() == regional.Regional("Europe/Zurich", "CHF", "en-CH", "CH", "ZH")

    async with empty_installation() as s:
        rows = dict((await s.exec(
            select(AppSetting.key, AppSetting.value).where(AppSetting.key.in_(regional.KEYS))
        )).all())
    assert rows == {
        "instance_time_zone": "Europe/Zurich", "instance_currency": "CHF", "instance_locale": "en-CH",
        "instance_holiday_country": "CH", "instance_holiday_region": "ZH",
    }
    b = (await client.get("/api/v1/branding")).json()
    assert (b["time_zone"], b["currency"], b["locale"]) == ("Europe/Zurich", "CHF", "en-CH")
