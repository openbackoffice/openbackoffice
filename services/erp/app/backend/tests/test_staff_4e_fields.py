"""Session 4e field-level tests: the data the PDF generators depend on.

Covers the rules added with the 4e field migration — the contract duration rules
(clause 3 prints one of two mutually exclusive checkboxes), the review rating
vocabulary (D9, the Proof of Work Certificate reads it from here), and the
skills_acquired list (D12, the substance of that certificate).
"""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


async def _create_employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Edwin",
        "last_name": "Fieldtest",
        "employment_type": "permanent",
        "hire_date": "2024-01-01",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ── Contract duration: clause 3 ───────────────────────────────────

@pytest.mark.asyncio
async def test_fixed_term_contract_requires_end_date(client: AsyncClient, admin_user: User):
    """A fixed term that never ends is a contradiction on paper — clause 3 would
    print the fixed-term checkbox with a blank expiry date."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts",
        headers=headers,
        json={"start_date": "2026-01-01", "contract_type": "fixed_term"},
    )
    assert r.status_code == 400
    assert "end_date" in r.text


@pytest.mark.asyncio
async def test_indefinite_contract_rejects_end_date(client: AsyncClient, admin_user: User):
    """The mirror case: indefinite means "until terminated per clause 7". An end
    date next to that checkbox makes the contract say two different things."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts",
        headers=headers,
        json={"start_date": "2026-01-01", "contract_type": "indefinite", "end_date": "2026-12-31"},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_valid_fixed_term_contract_is_accepted(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts",
        headers=headers,
        json={
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "contract_type": "fixed_term",
            "reports_to": "Rupert Sampson",
            "department": "General Operations",
            "duties": ["Maintain the garden", "Assist with guest turnovers"],
            "summer_hours": "08:00 - 16:00, Monday to Friday",
            "winter_hours": "08:30 - 16:30, Monday to Friday",
            "thirteenth_cheque_eligible": True,
        },
    )
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["contract_type"] == "fixed_term"
    assert c["duties"] == ["Maintain the garden", "Assist with guest turnovers"]
    assert c["thirteenth_cheque_eligible"] is True
    assert c["reports_to"] == "Rupert Sampson"


@pytest.mark.asyncio
async def test_contract_type_must_be_known(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts",
        headers=headers,
        json={"start_date": "2026-01-01", "contract_type": "probation"},
    )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_contract_defaults_to_indefinite_without_thirteenth_cheque(
    client: AsyncClient, admin_user: User
):
    """Defaults matter here: the 13th cheque clause must stay OFF unless someone
    deliberately turns it on (D2 — a promised 13th cheque is an enforceable claim)."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.post(
        f"/api/v1/staff/employees/{emp['id']}/contracts",
        headers=headers,
        json={"start_date": "2026-01-01"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["contract_type"] == "indefinite"
    assert r.json()["thirteenth_cheque_eligible"] is False
    assert r.json()["duties"] == []


# ── Editing an unsigned contract version ──────────────────────────

@pytest.mark.asyncio
async def test_unsigned_contract_can_be_corrected(client: AsyncClient, admin_user: User):
    """Records created before 4e carry no duties or hours. Filling those in must not
    require faking a new version — nothing about the agreement changed."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    c = (await client.post(f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
                           json={"start_date": "2026-01-01"})).json()
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{c['id']}",
        headers=headers,
        json={"duties": ["Maintain the garden"], "reports_to": "Rupert Sampson",
              "summer_hours": "08:00 - 16:00"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["duties"] == ["Maintain the garden"]
    assert r.json()["reports_to"] == "Rupert Sampson"
    assert r.json()["version"] == 1          # still the same version, not a new one


@pytest.mark.asyncio
async def test_signed_contract_is_frozen(client: AsyncClient, admin_user: User):
    """Once signed, the document is a fact. A real change is a new version."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    c = (await client.post(f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
                           json={"start_date": "2026-01-01", "signed_at": "2026-01-01T10:00:00"})).json()
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{c['id']}",
        headers=headers, json={"salary_amount": "99999.00"},
    )
    assert r.status_code == 409
    assert "signed" in r.text


@pytest.mark.asyncio
async def test_superseded_contract_cannot_be_corrected(client: AsyncClient, admin_user: User):
    """An old version is history — editing it would rewrite the salary trail."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    url = f"/api/v1/staff/employees/{emp['id']}/contracts"
    v1 = (await client.post(url, headers=headers, json={"start_date": "2026-01-01"})).json()
    await client.post(url, headers=headers, json={"start_date": "2026-06-01"})
    r = await client.put(f"{url}/{v1['id']}", headers=headers, json={"department": "Ops"})
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_correction_cannot_create_the_forbidden_duration_combination(
    client: AsyncClient, admin_user: User
):
    """The resulting state is checked, not the patch: switching to fixed_term without
    an end date must fail just like creating one that way."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    c = (await client.post(f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
                           json={"start_date": "2026-01-01"})).json()
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{c['id']}",
        headers=headers, json={"contract_type": "fixed_term"},
    )
    assert r.status_code == 400
    assert "end_date" in r.text


@pytest.mark.asyncio
async def test_correction_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    c = (await client.post(f"/api/v1/staff/employees/{emp['id']}/contracts", headers=headers,
                           json={"start_date": "2026-01-01"})).json()
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}/contracts/{c['id']}",
        headers=auth_headers(fern42_user), json={"department": "Ops"},
    )
    assert r.status_code == 404


# ── Review rating: D9 ─────────────────────────────────────────────

async def _open_review(client: AsyncClient, headers: dict, employee_id: int) -> dict:
    r = await client.post(
        f"/api/v1/staff/employees/{employee_id}/reviews", headers=headers, json={"year": 2026}
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_review_accepts_rating_from_the_scale(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = await _open_review(client, headers, emp["id"])
    r = await client.patch(
        f"/api/v1/staff/reviews/{review['id']}",
        headers=headers,
        json={"punctuality": "excellent", "reliability": "good", "rating_note": "Always early."},
    )
    assert r.status_code == 200, r.text
    assert r.json()["punctuality"] == "excellent"
    assert r.json()["reliability"] == "good"


@pytest.mark.asyncio
async def test_review_rejects_rating_outside_the_scale(client: AsyncClient, admin_user: User):
    """Free text here would end up printed verbatim on someone's reference letter."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = await _open_review(client, headers, emp["id"])
    r = await client.patch(
        f"/api/v1/staff/reviews/{review['id']}",
        headers=headers,
        json={"punctuality": "sehr gut"},
    )
    assert r.status_code == 400
    assert "punctuality" in r.text


@pytest.mark.asyncio
async def test_review_rating_is_optional(client: AsyncClient, admin_user: User):
    """A review may be filled in without a rating — D10 keeps certificate issuing
    unblocked when there is none, rather than forcing a rating up front."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    review = await _open_review(client, headers, emp["id"])
    assert review["punctuality"] is None
    assert review["reliability"] is None
    r = await client.patch(
        f"/api/v1/staff/reviews/{review['id']}",
        headers=headers,
        json={"manager_general": "Good year."},
    )
    assert r.status_code == 200, r.text
    assert r.json()["punctuality"] is None


# ── skills_acquired: D12 ──────────────────────────────────────────

@pytest.mark.asyncio
async def test_skills_acquired_roundtrip(client: AsyncClient, admin_user: User):
    """Edwin's case: tiling and flooring learned on the job. acquired_on is what
    makes the certificate able to say WHEN — the reason this is a typed list."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    assert emp["skills_acquired"] == []

    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"skills_acquired": [
            {"skill": "Tiling", "acquired_on": "2026-05-01", "note": "Bathroom refurb"},
            {"skill": "Flooring"},
        ]},
    )
    assert r.status_code == 200, r.text
    skills = r.json()["skills_acquired"]
    assert [s["skill"] for s in skills] == ["Tiling", "Flooring"]
    assert skills[0]["acquired_on"] == "2026-05-01"
    assert skills[1]["acquired_on"] is None

    fetched = (await client.get(f"/api/v1/staff/employees/{emp['id']}", headers=headers)).json()
    assert len(fetched["skills_acquired"]) == 2


@pytest.mark.asyncio
async def test_skills_acquired_rejects_unknown_key(client: AsyncClient, admin_user: User):
    """extra='forbid' on the nested model: a typo'd key must fail on write, not
    surface months later as a missing line on a certificate."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"skills_acquired": [{"skill": "Tiling", "aquired_on": "2026-05-01"}]},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_skills_acquired_requires_a_non_empty_skill(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    r = await client.put(
        f"/api/v1/staff/employees/{emp['id']}",
        headers=headers,
        json={"skills_acquired": [{"skill": ""}]},
    )
    assert r.status_code == 422


# ── Employee Information Form field set ───────────────────────────

@pytest.mark.asyncio
async def test_info_form_fields_roundtrip(client: AsyncClient, admin_user: User):
    """The section A-D field set, verified against Edwin's filled-in form. Note
    tax_number and sars_income_tax_ref are two different numbers — the form lists
    "VAT/TAX Number" and "SARS Income Tax Ref." as separate rows."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers,
        date_of_birth="1991-02-14",
        gender="male",
        marital_status="single",
        nationality="South African",
        tax_number="VAT-123",
        sars_income_tax_ref="SARS-456",
        uif_reference_no="UIF-789",
        bank_account_holder="Edwin Fieldtest",
        working_hours_per_day="7.00",
        hourly_rate="38.00",
        uif_contributor=True,
        paye_applicable=False,
    )
    assert emp["date_of_birth"] == "1991-02-14"
    assert emp["tax_number"] == "VAT-123"
    assert emp["sars_income_tax_ref"] == "SARS-456"
    assert emp["uif_reference_no"] == "UIF-789"
    assert emp["bank_account_holder"] == "Edwin Fieldtest"
    assert emp["working_hours_per_day"] == "7.00"
    assert emp["uif_contributor"] is True
    assert emp["paye_applicable"] is False


@pytest.mark.asyncio
async def test_registration_flags_default_to_uif_yes_paye_no(client: AsyncClient, admin_user: User):
    """Matches the wording on the form: everyone under the earnings threshold is
    UIF-registered, PAYE is the exception to verify with the accountant."""
    headers = auth_headers(admin_user)
    emp = await _create_employee(client, headers)
    assert emp["uif_contributor"] is True
    assert emp["paye_applicable"] is False
