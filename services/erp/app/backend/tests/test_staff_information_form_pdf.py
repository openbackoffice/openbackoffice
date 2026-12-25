"""Employee Information & Registration Form PDF (Session 4e).

Reference is the paper form the accountant works with. Where a
test asserts a literal string, that string is in the original — the accountant and SARS
expect this sheet, not our redesign of it.

Checked through the rendered HTML, not the PDF bytes: a byte check stays green while
the form prints a wrong salary.
"""
import re
from datetime import date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.employee import Employee
from app.models.tenant import Tenant
from app.models.user import User


def _tenant() -> Tenant:
    return Tenant(id=1, name="umber_works", display_name="Umber Works",
                  legal_name="Umber Works (Pty) Ltd", registration_no="2021/000000/07")


def _employee(**overrides) -> Employee:
    defaults = dict(
        id=1, tenant_id=1, first_name="Edwin", last_name="Mosswood",
        employment_type="permanent", position="Gardener", hire_date=date(2026, 3, 2),
        date_of_birth=date(1991, 2, 14), gender="male", marital_status="single",
        nationality="South African", address="12 Sample Street, Riverbend Heights",
        phone="083 000 00 00", hourly_rate=Decimal("38.00"),
        working_hours_per_day=Decimal("7"), salary_amount=Decimal("5763.33"),
        bank_name="Capitec Millbrook", bank_account_number="1234567890",
        bank_branch_code="000103", bank_account_holder="Edwin Mosswood",
        uif_contributor=True, paye_applicable=False,
    )
    defaults.update(overrides)
    return Employee(**defaults)


def _body(html: str) -> str:
    """Comments stripped, whitespace collapsed.

    Both matter. The template's own comments quote the very strings under test (they
    explain where each came from), so a raw `in` check can pass on a comment while the
    page renders nothing — that happened while writing these. And a sentence wrapped
    across template lines contains newlines the reader never sees.
    """
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    html = re.sub(r"/\*.*?\*/", " ", html, flags=re.S)      # CSS comments
    return re.sub(r"\s+", " ", html)


def _render(employee=None, days_per_week: int = 5) -> str:
    from app.services import payroll_math
    from app.services.pdf import _env, _FIELD_LABELS
    e = employee or _employee()
    hours = e.working_hours_per_day
    template = _env.get_template("employee_information_form.html.jinja")
    return template.render(
        employee=e, tenant=_tenant(),
        labels=lambda v: _FIELD_LABELS.get(v) if v else None,
        employment_type_label=_FIELD_LABELS.get(e.employment_type, e.employment_type),
        hours_per_day=hours if hours is not None else payroll_math.DEFAULT_WORKING_HOURS_PER_DAY,
        uses_default_hours=hours is None,
        est_monthly=payroll_math.monthly_from_hourly(e.hourly_rate, hours, days_per_week) if e.hourly_rate else None,
        formula=payroll_math.formula_text(e.hourly_rate, hours, days_per_week, "ZAR") if e.hourly_rate else None,
        currency="ZAR",
        needs_permit=bool(e.work_permit_number or e.work_permit_expires),
        blank="__________________",
        logo_data_uri=None,
        generated_at=datetime(2026, 7, 17, 9, 30),
    )


def test_all_six_sections_are_present():
    html = _body(_render())
    for section in [
        "A — PERSONAL DETAILS", "B — EMPLOYMENT DETAILS",
        "C — TAX &amp; UIF INFORMATION (SARS)", "D — BANKING DETAILS (FOR PAYROLL)",
        "E — WORK PERMIT / IMMIGRATION STATUS", "F — DECLARATION &amp; SIGNATURES",
    ]:
        assert section in html


def test_popia_banner_is_at_the_top():
    """The page is full of ID and bank numbers — the warning is the first thing a
    reader must see, exactly as in the original."""
    html = _body(_render())
    assert "CONFIDENTIAL — CONTAINS PERSONAL INFORMATION" in html
    assert "POPIA" in html
    assert html.index("CONFIDENTIAL") < html.index("PERSONAL DETAILS")


def test_est_monthly_matches_edwins_form_and_prints_the_formula():
    """38.00/hr x 7 hrs x 5 days x 52 / 12 = 5 763.33 — the figure the form shows."""
    html = _body(_render())
    assert "ZAR 5,763.33" in html
    assert "38 ZAR/hr × 7 hrs/day × 5 days × 52 weeks ÷ 12 months" in html


def test_formula_line_does_not_reproduce_the_scans_typo():
    """The old generator printed "+ 12 months" where it divides. Copy the layout, not
    the arithmetic error."""
    assert "+ 12 months" not in _body(_render())


def test_vat_number_and_sars_ref_are_separate_rows():
    """The original lists them as two rows because they are two different numbers."""
    html = _body(_render(_employee(tax_number="VAT-123", sars_income_tax_ref="SARS-456")))
    assert "VAT / TAX Number" in html
    assert "SARS Income Tax Ref. No." in html
    assert "VAT-123" in html
    assert "SARS-456" in html


def test_uif_and_paye_print_the_originals_explanatory_wording():
    html = _body(_render())
    assert "all employees earning &lt; R17,712/month are registered" in html
    assert "below PAYE threshold, verify with accountant" in html
    assert "Income Tax Act (No. 58 of 1962)" in html
    assert "within 21 days of becoming an employer (EMP101 form)" in html


def test_no_permit_ticks_no_and_shows_the_citizen_note():
    html = _body(_render())
    assert "South African citizen / permanent resident — no work permit required" in html
    assert "retain a certified copy of the ID document" in html


def test_a_permit_holder_ticks_yes_and_shows_the_permit():
    """Derived from the permit fields, NOT from nationality: "South African" is free
    text, and a permanent resident is not a citizen either."""
    html = _body(_render(_employee(nationality="Zimbabwean", work_permit_number="WP-9911",
                                   work_permit_expires=date(2027, 6, 30))))
    assert "WP-9911" in html
    assert "30/06/2027" in html
    assert "no work permit required" not in html


def test_declaration_carries_the_popia_consent_verbatim():
    html = _body(_render())
    assert "I consent to the processing of my personal information" in html
    assert "Protection of Personal Information Act (POPIA, Act No. 4 of 2013)" in html
    assert "Employee Signature &amp; Date" in html
    assert "Employer / HR Representative &amp; Date" in html


def test_empty_fields_print_a_rule_to_write_on_not_none():
    """The form is also used on paper: a blank line is an instruction, "None" is a bug."""
    html = _body(_render(Employee(id=1, tenant_id=1, first_name="New", last_name="Starter",
                                  employment_type="permanent")))
    assert "None" not in html
    assert "__________________" in html


def test_missing_hours_falls_back_to_the_standard_day_and_says_so():
    html = _body(_render(_employee(working_hours_per_day=None)))
    assert "7 hours" in html
    assert "(standard)" in html


def test_no_hourly_rate_means_no_formula_line():
    """Nothing to derive from — printing an empty formula would be noise."""
    html = _body(_render(_employee(hourly_rate=None)))
    assert "Est. Monthly (formula)" not in html


def test_six_day_week_changes_the_estimate():
    """Fern42 may run six days; the same hourly rate then earns more per month."""
    assert "ZAR 5,763.33" in _body(_render(days_per_week=5))
    assert "ZAR 6,916.00" in _body(_render(days_per_week=6))   # 38 x 7 x 6 x 52 / 12


def test_information_form_fits_on_one_page():
    """The original is a single sheet, and it gets filled in and filed by hand — a
    signature block orphaned onto page 2 reads as a broken document. Rendered with a
    fully populated record (the worst case for height), including the long address and
    permit rows.

    This is the test that catches the next field someone adds without re-checking the
    layout: the content assertions above would all still pass on a two-page form.

    The worst case grew with the emergency-contact rows in Session 26 — a fully
    populated record has to include the NEW fields too, or this test measures the
    old form and passes while the real one runs onto a second page.
    """
    import io
    from app.services.pdf import render_employee_information_form_pdf
    from pypdf import PdfReader

    employee = _employee(
        id_number="9102140001889",
        tax_number="VAT-1234567890",
        sars_income_tax_ref="SARS-9876543210",
        uif_reference_no="UIF-1122334455",
        email="a.rather.long.email.address@example.com",
        address="12 Sample Street, Riverbend Heights, Western Cape, 9999",
        work_permit_number="WP-9911",
        work_permit_expires=date(2027, 6, 30),
        emergency_contact_name="Nomvula Patience Mkhize-Ndlovu",
        emergency_contact_phone="+27 82 555 0199",
        emergency_contact_relationship="Sister-in-law",
    )
    pdf = render_employee_information_form_pdf(employee, _tenant(), 5)
    assert len(PdfReader(io.BytesIO(pdf)).pages) == 1


def test_emergency_contact_prints_on_the_form():
    """F7: the sheet somebody reaches for in a hurry carries the number they need."""
    body = _body(_render(_employee(
        emergency_contact_name="Nomvula Mkhize",
        emergency_contact_phone="+27 82 555 0199",
        emergency_contact_relationship="Sister",
    )))
    assert "Nomvula Mkhize" in body
    assert "+27 82 555 0199" in body
    assert "(Sister)" in body


# ── Endpoint ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_information_form_endpoint_returns_pdf(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Edwin", "last_name": "Formtest",
        "employment_type": "permanent", "hire_date": "2026-03-02",
        "hourly_rate": "38.00", "working_hours_per_day": "7.00",
    })).json()
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/information-form/pdf", headers=headers)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


@pytest.mark.asyncio
async def test_information_form_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    """Class 4 — and this sheet is the densest PII in the system."""
    headers = auth_headers(admin_user)
    emp = (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Edwin", "last_name": "Isolation",
        "employment_type": "permanent", "hire_date": "2026-03-02",
    })).json()
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/information-form/pdf",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_information_form_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/employees/1/information-form/pdf")).status_code == 401
