"""Employment contract PDF generator (Session 4e).

The PDF is checked through the rendered HTML rather than the PDF bytes: asserting on
bytes only proves "something rendered", which is exactly the check that would still
pass while the contract prints a wrong leave figure. The endpoint tests then confirm
the bytes and the tenant isolation.
"""
from datetime import date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.employee import Employee
from app.models.employment_contract import EmploymentContract
from app.models.leave_type import ACCRUAL_CYCLE_12, ACCRUAL_CYCLE_36, ACCRUAL_UNTRACKED, LeaveType
from app.models.peak_season import PeakSeason
from app.models.tenant import Tenant
from app.models.user import User
from app.jurisdictions import za
from app.services.pdf import _leave_rows, _format_peak_season
from app.utils.workdays import WorkWeek


def _tenant() -> Tenant:
    return Tenant(
        id=1, name="umber_works", display_name="Umber Works",
        legal_name="Umber Works (Pty) Ltd", registration_no="2021/000000/07",
        physical_address="Erf 100, Sample Street, Riverbend, 9999",
    )


def _employee(**overrides) -> Employee:
    defaults = dict(
        id=1, tenant_id=1, first_name="Edwin", last_name="Mosswood",
        employment_type="permanent", position="Gardener",
        hire_date=date(2026, 3, 2), nationality="South African",
    )
    defaults.update(overrides)
    return Employee(**defaults)


def _contract(**overrides) -> EmploymentContract:
    defaults = dict(
        id=1, employee_id=1, version=1, start_date=date(2026, 3, 2),
        contract_type="indefinite", reports_to="Rupert Sampson",
        department="General Operations", duties=["Maintain the garden"],
        summer_hours="08:00 - 16:00, Monday to Friday",
        winter_hours="08:30 - 16:30, Monday to Friday",
        salary_amount=Decimal("5763.33"),
    )
    defaults.update(overrides)
    return EmploymentContract(**defaults)


def _leave_types() -> list[LeaveType]:
    return [
        LeaveType(id=1, tenant_id=1, code="annual", name_display="Annual leave",
                  default_days_per_cycle=Decimal("21"), accrual_mode=ACCRUAL_CYCLE_12),
        LeaveType(id=2, tenant_id=1, code="sick", name_display="Sick leave",
                  default_days_per_cycle=None, accrual_mode=ACCRUAL_CYCLE_36),
        LeaveType(id=3, tenant_id=1, code="family_responsibility",
                  name_display="Family responsibility leave",
                  default_days_per_cycle=Decimal("3"), accrual_mode=ACCRUAL_CYCLE_12),
        LeaveType(id=4, tenant_id=1, code="maternity", name_display="Maternity leave",
                  default_days_per_cycle=None, accrual_mode=ACCRUAL_UNTRACKED),
        LeaveType(id=5, tenant_id=1, code="unpaid", name_display="Unpaid leave",
                  default_days_per_cycle=None, accrual_mode=ACCRUAL_UNTRACKED),
    ]


# ── Clause 6: the contract must not contradict the quota engine ───

def test_leave_table_matches_the_bcea_cycle_model():
    """The figures the contract prints are the ones 4d enforces: 21 per 12-month
    cycle, and a sick pot derived from the working week (5 days -> 30)."""
    rows = _leave_rows(_leave_types(), working_days=WorkWeek({0, 1, 2, 3, 4}, za.PACKAGE))
    by_name = {r["name"]: r["entitlement"] for r in rows}
    assert by_name["Annual leave"] == "21 working days per leave cycle (12 months)"
    assert by_name["Sick leave"] == "30 days over a 36-month cycle (BCEA)"
    assert by_name["Family responsibility leave"] == "3 working days per leave cycle (12 months)"
    assert by_name["Unpaid leave"] == "Unpaid, by agreement"


def test_sick_pot_follows_a_six_day_working_week():
    """Fern42 can run a 6-day week; the sick pot is then 36, not 30 (assumption A3).
    A hard-coded "30 days" in the template would silently be wrong for that tenant."""
    rows = _leave_rows(_leave_types(), working_days=WorkWeek({0, 1, 2, 3, 4, 5}, za.PACKAGE))
    by_name = {r["name"]: r["entitlement"] for r in rows}
    assert by_name["Sick leave"] == "36 days over a 36-month cycle (BCEA)"


def test_leave_rows_print_in_contract_order():
    rows = _leave_rows(_leave_types(), working_days=WorkWeek({0, 1, 2, 3, 4}, za.PACKAGE))
    assert [r["name"] for r in rows] == [
        "Annual leave", "Sick leave", "Family responsibility leave",
        "Maternity leave", "Unpaid leave",
    ]


def test_maternity_prints_the_statute_not_the_untracked_wording():
    """Session 24-ONB. Maternity is `untracked` in the engine because BCEA §25
    grants four months per BIRTH, which is an event and not a cycle. That must
    NOT reach the contract as "Unpaid, by agreement" — the entitlement is a
    statute, and a signed contract saying otherwise is materially wrong.
    """
    rows = _leave_rows(_leave_types(), working_days=WorkWeek({0, 1, 2, 3, 4}, za.PACKAGE))
    by_name = {r["name"]: r["entitlement"] for r in rows}
    assert by_name["Maternity leave"] == (
        "4 consecutive months, unpaid by the Employer (BCEA s25; UIF may be claimed)"
    )
    # The other untracked type is unaffected — the override is per code, not
    # per accrual mode.
    assert by_name["Unpaid leave"] == "Unpaid, by agreement"


def test_maternity_appears_exactly_once_in_the_rendered_contract():
    """It used to be a hard-coded <tr> in the template. Adding the leave type
    without removing that row would have printed it twice, and the duplicate
    would have carried the OLD wording next to the new one."""
    html = _render()
    assert html.count("Maternity leave") + html.count("Maternity Leave") == 1


def test_peak_season_formats_without_a_year():
    """The window repeats every year, so printing one would be misleading."""
    ps = PeakSeason(id=1, tenant_id=1, name_display="Summer peak",
                    start_month=11, start_day=15, end_month=1, end_day=15)
    assert _format_peak_season(ps) == "15 November – 15 January"


# ── Rendered document ─────────────────────────────────────────────

def _render(contract=None, employee=None, leave_types=None, peak_seasons=None,
            working_days=None) -> str:
    from app.services.pdf import _env, _leave_rows as rows_fn, _format_peak_season as fmt
    template = _env.get_template("employment_contract.html.jinja")
    return template.render(
        contract=contract or _contract(),
        employee=employee or _employee(),
        tenant=_tenant(),
        leave_rows=rows_fn(leave_types or _leave_types(), working_days or WorkWeek({0, 1, 2, 3, 4}, za.PACKAGE)),
        currency="ZAR",
        peak_seasons=[fmt(p) for p in (peak_seasons or [])],
        logo_data_uri=None,
        generated_at=datetime(2026, 7, 17, 9, 30),
    )


def test_indefinite_contract_ticks_the_indefinite_box_only():
    html = _render(_contract(contract_type="indefinite"))
    # &#9746; is the ticked box, &#9744; the empty one.
    indefinite_part = html.split("Fixed Term Employment")[0]
    fixed_part = html.split("Fixed Term Employment")[1]
    assert "&#9746;" in indefinite_part
    assert "&#9746;" not in fixed_part.split("4. Working Hours")[0]


def test_fixed_term_contract_prints_both_dates():
    html = _render(_contract(contract_type="fixed_term", end_date=date(2026, 12, 31)))
    assert "02 March 2026" in html
    assert "31 December 2026" in html


def test_thirteenth_cheque_clause_is_absent_by_default():
    """Default off: a promised 13th cheque is an enforceable claim (D2)."""
    html = _render(_contract(thirteenth_cheque_eligible=False))
    assert "Thirteenth cheque" not in html


def test_thirteenth_cheque_clause_stays_discretionary_when_shown():
    html = _render(_contract(thirteenth_cheque_eligible=True))
    assert "5.1 Thirteenth cheque" in html
    # The wording carries the whole legal weight of the clause — if these words go
    # missing, the clause turns into the entitlement it must not be.
    assert "This is voluntary." in html
    assert "not something you can claim" in html
    assert "not be more than one month's salary" in html


def test_flexible_scheduling_does_not_sign_away_bcea_rates():
    """The .docx said weekend work is compensated 'exclusively' by time off with 'no
    additional cash payment' — the rewritten clause must keep the statutory floor."""
    html = _render()
    assert "does not take away any right you have under the Basic Conditions" in html
    assert "Whichever of the two is better for you is what applies." in html
    assert "no additional cash payment" not in html.lower()


def test_flexible_scheduling_agrees_twelve_months_in_writing():
    """Session 4h (D23): the contract itself is the written agreement extending
    time off in lieu to twelve months — that is what lets every time-off credit
    default to a 12-month expiry instead of per-case paperwork."""
    html = _render()
    assert "the period is twelve months from the day" in html
    # The old phrasing left the extension merely possible, not agreed.
    assert "can be extended to up to twelve months" not in html


def test_peak_seasons_are_listed_when_configured():
    seasons = [
        PeakSeason(id=1, tenant_id=1, name_display="Summer peak",
                   start_month=11, start_day=15, end_month=1, end_day=15),
        PeakSeason(id=2, tenant_id=1, name_display="Autumn peak",
                   start_month=3, start_day=1, end_month=4, end_day=30),
    ]
    html = _render(peak_seasons=seasons)
    assert "15 November – 15 January" in html
    assert "01 March – 30 April" in html


def test_peak_season_paragraph_is_skipped_when_none_configured():
    assert "Peak Season" not in _render(peak_seasons=[])


def test_employee_details_and_duties_render():
    html = _render()
    assert "Edwin Mosswood" in html
    assert "Gardener" in html
    assert "Rupert Sampson" in html
    assert "Maintain the garden" in html
    assert "Umber Works (Pty) Ltd" in html
    assert "2021/000000/07" in html


def test_missing_optional_fields_leave_blanks_not_none():
    """A contract for a half-filled record must still print — with a line to write
    on, never the string "None"."""
    html = _render(employee=_employee(id_number=None, date_of_birth=None, address=None))
    assert "None" not in html
    assert 'class="fill"' in html


# ── Endpoint ──────────────────────────────────────────────────────

async def _seed_employee_with_contract(client: AsyncClient, headers: dict) -> tuple[dict, dict]:
    emp = (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Edwin", "last_name": "Pdftest",
        "employment_type": "permanent", "hire_date": "2026-03-02",
        "position": "Gardener",
    })).json()
    contract = (await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
        json={"start_date": "2026-03-02", "salary_amount": "5763.33",
              "duties": ["Maintain the garden"]},
    )).json()
    return emp, contract


@pytest.mark.asyncio
async def test_contract_pdf_endpoint_returns_pdf_bytes(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp, contract = await _seed_employee_with_contract(client, headers)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{contract['id']}/pdf", headers=headers
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"
    assert len(r.content) > 1000


@pytest.mark.asyncio
async def test_contract_pdf_rejects_contract_of_another_employee(client: AsyncClient, admin_user: User):
    """A valid contract id under the wrong employee id must not render — otherwise
    one person's terms print under another person's name."""
    headers = auth_headers(admin_user)
    _, contract = await _seed_employee_with_contract(client, headers)
    other = (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Someone", "last_name": "Else",
        "employment_type": "permanent", "hire_date": "2026-01-01",
    })).json()
    r = await client.get(
        f"/api/v1/staff/employees/{other['id']}/contracts/{contract['id']}/pdf", headers=headers
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_contract_pdf_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    """Staff is class 4: a foreign tenant gets 404, not a rendered contract."""
    headers = auth_headers(admin_user)
    emp, contract = await _seed_employee_with_contract(client, headers)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{contract['id']}/pdf",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_contract_pdf_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/employees/1/contracts/1/pdf")).status_code == 401
