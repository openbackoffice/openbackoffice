"""Rate derivation (Session 4e): monthly salary -> hourly/daily.

The reference case is an example Employee Information Form: 38.00/hr, 7 hrs/day,
5 days -> ZAR 5 763.33 per month. If these tests ever disagree with that form, the
formula is wrong, not the form.
"""
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User
from app.services import payroll_math


def test_edwins_form_round_trips_exactly():
    """Forward and backward must agree at two decimals — that is what makes deriving
    a rate safe instead of approximate."""
    monthly = payroll_math.monthly_from_hourly(Decimal("38.00"), Decimal("7"), 5)
    assert monthly == Decimal("5763.33")
    hourly, daily = payroll_math.derive_rates(monthly, Decimal("7"), 5)
    assert hourly == Decimal("38.00")
    assert daily == Decimal("266.00")   # 38 x 7


def test_default_is_the_35_hour_week():
    """No hours on the record -> the house standard (7 x 5 = 35), not a crash."""
    hourly, daily = payroll_math.derive_rates(Decimal("5763.33"), None, 5)
    assert hourly == Decimal("38.00")
    assert daily == Decimal("266.00")


def test_six_day_week_lowers_the_hourly_rate():
    """Fern42 can run a six-day week. The same monthly salary then buys more hours,
    so the hourly rate must drop — a hard-coded 5-day divisor would overstate it."""
    five, _ = payroll_math.derive_rates(Decimal("6000"), Decimal("7"), 5)
    six, _ = payroll_math.derive_rates(Decimal("6000"), Decimal("7"), 6)
    assert five == Decimal("39.56")      # 6000 x 12 / (7 x 5 x 52)
    assert six == Decimal("32.97")       # 6000 x 12 / (7 x 6 x 52)
    assert six < five


def test_a_longer_day_lowers_the_hourly_rate_but_not_the_daily_one():
    """Worth stating outright, because it is counter-intuitive: for a fixed monthly
    salary the DAILY rate is monthly x 12 / (days/week x 52) — hours per day cancel
    out of it entirely. Only the hourly rate moves."""
    hourly_7, daily_7 = payroll_math.derive_rates(Decimal("6000"), Decimal("7"), 5)
    hourly_9, daily_9 = payroll_math.derive_rates(Decimal("6000"), Decimal("9"), 5)
    assert hourly_9 < hourly_7
    assert abs(daily_9 - daily_7) <= Decimal("0.01")   # equal but for rounding


def test_zero_hours_is_not_silently_read_as_the_default():
    """Decimal("0") is falsy — an `or` fallback here would turn an explicit
    zero-hour day into the 7-hour standard and invent a rate from it."""
    assert payroll_math.derive_rates(Decimal("5000"), Decimal("0"), 5) == (None, None)
    assert payroll_math.monthly_from_hourly(Decimal("38"), Decimal("0"), 5) is None


@pytest.mark.parametrize("monthly,hours,days", [
    (Decimal("0"), Decimal("7"), 5),
    (Decimal("-100"), Decimal("7"), 5),
    (Decimal("5000"), Decimal("0"), 5),
    (Decimal("5000"), Decimal("7"), 0),
])
def test_nonsense_inputs_yield_no_rate_instead_of_a_wrong_one(monthly, hours, days):
    assert payroll_math.derive_rates(monthly, hours, days) == (None, None)


def test_formula_text_prints_a_division_not_the_scans_typo():
    """The old generator printed "+ 12 months" where it divides. We copy the layout,
    not the typo."""
    text = payroll_math.formula_text(Decimal("38"), Decimal("7"), 5, "ZAR")
    assert text == "38 ZAR/hr × 7 hrs/day × 5 days × 52 weeks ÷ 12 months"
    assert "+ 12" not in text


def test_formula_trims_trailing_zeros_like_the_original():
    """Numeric(12,2) hands us Decimal("38.00"), and the form prints "38 ZAR/hr".
    Decimal's own :g would keep the zeros — this test passed with Decimal("35")
    while the real database value rendered "38.00 ZAR/hr"."""
    assert payroll_math.formula_text(Decimal("38.00"), Decimal("7.00"), 5, "ZAR") == \
        "38 ZAR/hr × 7 hrs/day × 5 days × 52 weeks ÷ 12 months"
    # A genuine fraction must survive, and whole hundreds must not go exponential.
    assert "37.5 ZAR/hr" in payroll_math.formula_text(Decimal("37.50"), Decimal("7"), 5, "ZAR")
    assert "100 ZAR/hr" in payroll_math.formula_text(Decimal("100.00"), Decimal("7"), 5, "ZAR")


# ── Bidirectional compute_rates ───────────────────────────────────

def test_compute_from_monthly_gives_edwins_numbers():
    r = payroll_math.compute_rates(basis="monthly", amount=Decimal("5763.33"),
                                   hours_per_day=Decimal("7"), days_per_week=5, currency="ZAR")
    assert r["hourly"] == Decimal("38.00")
    assert r["daily"] == Decimal("266.00")
    assert r["monthly"] == Decimal("5763.33")


def test_compute_from_hourly_and_from_daily_agree():
    """Enter any basis, get the same triple — that is the whole promise of the widget."""
    from_hourly = payroll_math.compute_rates(basis="hourly", amount=Decimal("38.00"),
                                             hours_per_day=Decimal("7"), days_per_week=5, currency="ZAR")
    from_daily = payroll_math.compute_rates(basis="daily", amount=Decimal("266.00"),
                                            hours_per_day=Decimal("7"), days_per_week=5, currency="ZAR")
    assert from_hourly["monthly"] == from_daily["monthly"] == Decimal("5763.33")
    assert from_hourly["hourly"] == from_daily["hourly"] == Decimal("38.00")


def test_the_35_hours_per_day_case_is_flagged():
    """the operator’s bug: 35 typed into hours-per-day (a week's worth) produced hourly 13.19
    next to daily 461.54 — a "day" of 35 hours. The math is self-consistent, so the fix
    is to flag the input, not to change the arithmetic."""
    r = payroll_math.compute_rates(basis="monthly", amount=Decimal("10000"),
                                   hours_per_day=Decimal("35"), days_per_week=5, currency="ZAR")
    assert r["hourly"] == Decimal("13.19")
    assert r["daily"] == Decimal("461.54")
    assert r["hours_look_like_weekly"] is True
    # A sane day is not flagged.
    ok = payroll_math.compute_rates(basis="monthly", amount=Decimal("10000"),
                                    hours_per_day=Decimal("8"), days_per_week=5, currency="ZAR")
    assert ok["hours_look_like_weekly"] is False


def test_compute_rejects_nonsense():
    assert payroll_math.compute_rates(basis="monthly", amount=Decimal("0"),
                                      hours_per_day=Decimal("7"), days_per_week=5, currency="ZAR") is None
    assert payroll_math.compute_rates(basis="weekly", amount=Decimal("100"),
                                      hours_per_day=Decimal("7"), days_per_week=5, currency="ZAR") is None
    assert payroll_math.compute_rates(basis="monthly", amount=Decimal("100"),
                                      hours_per_day=Decimal("7"), days_per_week=0, currency="ZAR") is None


# ── Endpoint + contract integration ───────────────────────────────

async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Rate", "last_name": "Tester",
        "employment_type": "permanent", "hire_date": "2026-01-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_rate_preview_from_monthly_uses_the_employees_own_hours(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, working_hours_per_day="7.00", working_days_per_week=5)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/rate-preview?basis=monthly&amount=5763.33", headers=headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["hourly"] == "38.00"
    assert body["daily"] == "266.00"
    assert body["monthly"] == "5763.33"
    assert body["uses_default_hours"] is False
    assert body["uses_default_days"] is False


@pytest.mark.asyncio
async def test_rate_preview_from_hourly_gives_back_the_monthly(client: AsyncClient, admin_user: User):
    """The direction the operator asked for: type an hourly rate, see the monthly."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, working_hours_per_day="7.00", working_days_per_week=5)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/rate-preview?basis=hourly&amount=38", headers=headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["monthly"] == "5763.33"
    assert r.json()["daily"] == "266.00"


@pytest.mark.asyncio
async def test_rate_preview_accepts_overridden_hours_and_days(client: AsyncClient, admin_user: User):
    """The form lets you edit hours/days before saving; the preview honours the override
    rather than the stored value."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, working_hours_per_day="7.00", working_days_per_week=5)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/rate-preview"
        f"?basis=monthly&amount=10000&hours_per_day=35&days_per_week=5", headers=headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["hours_look_like_weekly"] is True


@pytest.mark.asyncio
async def test_rate_preview_flags_the_default_working_days(client: AsyncClient, admin_user: User):
    """No working_days on the record -> falls back to the tenant week, and says so."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/rate-preview?basis=monthly&amount=5763.33", headers=headers
    )
    assert r.json()["uses_default_hours"] is True
    assert r.json()["uses_default_days"] is True
    assert r.json()["hours_per_day"] == "7"


@pytest.mark.asyncio
async def test_rate_preview_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/rate-preview?basis=monthly&amount=5000",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_contract_derives_rates_from_the_monthly_salary(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, working_hours_per_day="7.00")
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
        json={"start_date": "2026-01-01", "salary_amount": "5763.33"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["hourly_rate"] == "38.00"
    assert r.json()["daily_rate"] == "266.00"


@pytest.mark.asyncio
async def test_an_explicit_rate_is_never_overwritten(client: AsyncClient, admin_user: User):
    """A negotiated rate is a fact. Deriving only fills gaps."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers, working_hours_per_day="7.00")
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
        json={"start_date": "2026-01-01", "salary_amount": "5763.33", "hourly_rate": "40.00"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["hourly_rate"] == "40.00"
    assert r.json()["daily_rate"] is None


@pytest.mark.asyncio
async def test_contract_without_salary_derives_nothing(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
        json={"start_date": "2026-01-01"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["hourly_rate"] is None
    assert r.json()["daily_rate"] is None
