"""HR / disciplinary forms (HR-1).

Like the contract tests, the wording is checked on the rendered HTML — a PDF that
"rendered something" would still pass while a warning printed the wrong validity
or a dismissal letter lost the CCMA line. The endpoint tests then cover bytes,
tenant isolation and auth.
"""
from datetime import date, datetime

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.employee import Employee
from app.models.tenant import Tenant
from app.models.user import User
from app.services import hr_forms
from app.services.pdf import render_hr_form_html


def _tenant() -> Tenant:
    return Tenant(
        id=1, name="umber_works", display_name="Umber Works",
        legal_name="Umber Works (Pty) Ltd", registration_no="2021/000000/07",
    )


def _employee(**overrides) -> Employee:
    defaults = dict(
        id=1, tenant_id=1, first_name="Edwin", last_name="Mosswood",
        employment_type="permanent", position="Gardener",
        hire_date=date(2026, 3, 2), id_number="9001010000882",
    )
    defaults.update(overrides)
    return Employee(**defaults)


def _html(key: str, employee=None) -> str:
    return render_hr_form_html(hr_forms.BY_KEY[key], _tenant(), employee)


# ── Rendering ─────────────────────────────────────────────────────

@pytest.mark.parametrize("key", [f.key for f in hr_forms.FORMS])
def test_every_form_renders_blank_and_prefilled(key):
    """Both uses of every sheet: blank (applicant, paper stock) and prefilled."""
    blank = _html(key)
    assert "None" not in blank
    assert "Umber Works (Pty) Ltd" in blank
    filled = _html(key, _employee())
    assert "Edwin Mosswood" in filled
    assert "None" not in filled
    assert hr_forms.BY_KEY[key].title in filled


def test_warning_validity_follows_the_house_rule():
    """6 / 12 months, the operator 2026-09-28 — and the two sheets must not share a text."""
    assert "<strong>6 months</strong>" in _html("written_warning")
    final = _html("final_written_warning")
    assert "<strong>12 months</strong>" in final
    assert "This is a final warning." in final
    assert "This is a final warning." not in _html("written_warning")


def test_dismissal_letter_states_the_ccma_route():
    html = _html("dismissal_letter")
    assert "30 days" in html
    assert "CCMA" in html


def test_suspension_is_on_full_pay_and_not_a_sanction():
    """An unpaid 'suspension' pending investigation is itself an unfair labour
    practice; the sheet must not be usable as one."""
    html = _html("precautionary_suspension")
    assert "full normal pay" in html
    assert "not a disciplinary sanction" in html


def test_sheets_the_employee_signs_carry_a_refusal_block():
    """A refusal to sign must not be able to stop a notice or warning."""
    for key in ("written_warning", "final_written_warning", "notice_of_hearing",
                "dismissal_letter", "precautionary_suspension", "request_for_explanation"):
        assert "If the employee refuses to sign" in _html(key), key


def test_incident_report_keeps_allegations_apart_from_facts():
    assert "never as an established fact" in _html("incident_report")


def test_contract_no_longer_cites_the_replaced_schedule_8():
    from app.services.pdf import _env
    from app.models.employment_contract import EmploymentContract
    html = _env.get_template("employment_contract.html.jinja").render(
        contract=EmploymentContract(id=1, employee_id=1, version=1, start_date=date(2026, 3, 2),
                                    contract_type="indefinite", duties=[]),
        employee=_employee(), tenant=_tenant(), leave_rows=[], currency="ZAR",
        peak_seasons=[], logo_data_uri=None, generated_at=datetime(2026, 9, 28, 9, 0),
    )
    assert "Schedule 8" not in html
    assert "Code of Good Practice: Dismissal" in html
    assert "Disciplinary Code &amp; Procedure" in html
    assert "9.1 Conduct outside the workplace" in html


# ── Endpoints ─────────────────────────────────────────────────────

async def _seed_employee(client: AsyncClient, headers: dict) -> dict:
    return (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Edwin", "last_name": "Hrformtest",
        "employment_type": "permanent", "hire_date": "2026-03-02", "position": "Gardener",
    })).json()


@pytest.mark.asyncio
async def test_catalogue_lists_every_form_in_case_order(client: AsyncClient, admin_user: User):
    r = await client.get("/api/v1/staff/hr-forms", headers=auth_headers(admin_user))
    assert r.status_code == 200, r.text
    assert [f["key"] for f in r.json()] == [f.key for f in hr_forms.FORMS]


@pytest.mark.asyncio
async def test_prefilled_form_returns_pdf(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _seed_employee(client, headers)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/hr-forms/written_warning/pdf", headers=headers
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"
    assert "written-warning-hrformtest" in r.headers["content-disposition"]


@pytest.mark.asyncio
async def test_blank_form_returns_pdf(client: AsyncClient, admin_user: User):
    r = await client.get(
        "/api/v1/staff/hr-forms/screening_consent/pdf", headers=auth_headers(admin_user)
    )
    assert r.status_code == 200, r.text
    assert r.content[:4] == b"%PDF"


@pytest.mark.asyncio
async def test_unknown_form_is_404(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _seed_employee(client, headers)
    assert (await client.get("/api/v1/staff/hr-forms/nope/pdf", headers=headers)).status_code == 404
    assert (await client.get(
        f"/api/v1/staff/employees/{emp['id']}/hr-forms/nope/pdf", headers=headers
    )).status_code == 404


@pytest.mark.asyncio
async def test_prefilled_form_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    """Staff is class 4: another company's employee is 404, not a filled-in warning."""
    emp = await _seed_employee(client, auth_headers(admin_user))
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/hr-forms/dismissal_letter/pdf",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_hr_forms_require_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/hr-forms")).status_code == 401
    assert (await client.get("/api/v1/staff/hr-forms/incident_report/pdf")).status_code == 401
    assert (await client.get("/api/v1/staff/employees/1/hr-forms/incident_report/pdf")).status_code == 401
