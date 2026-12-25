"""Exit documents (Session 4e): Certificate of Service + Proof of Work Certificate."""
import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.user import User


async def _employee(client: AsyncClient, headers: dict, **overrides) -> dict:
    payload = {
        "first_name": "Edwin", "last_name": "Exit",
        "employment_type": "permanent", "hire_date": "2024-03-01",
        "position": "Gardener", "salary_amount": "5763.33",
        **overrides,
    }
    r = await client.post("/api/v1/staff/employees", headers=headers, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


# ── Certificate of Service (BCEA s42) ────────────────────────────

@pytest.mark.asyncio
async def test_certificate_of_service_returns_pdf(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/certificate-of-service/pdf", headers=headers)
    assert r.status_code == 200, r.text
    assert r.content[:4] == b"%PDF"


@pytest.mark.asyncio
async def test_certificate_omits_reason_unless_requested(client: AsyncClient, admin_user: User):
    """s42(1)(g): the reason for leaving goes on the certificate ONLY at the
    employee's request. No param = no request = it must not appear."""
    from pypdf import PdfReader
    import io
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)

    without = await client.get(f"/api/v1/staff/employees/{emp['id']}/certificate-of-service/pdf", headers=headers)
    txt = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(without.content)).pages)
    assert "Reason for termination" not in txt

    withreason = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/certificate-of-service/pdf",
        headers=headers, params={"termination_reason": "Resigned to relocate"},
    )
    txt2 = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(withreason.content)).pages)
    assert "Resigned to relocate" in txt2


@pytest.mark.asyncio
async def test_certificate_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.get(
        f"/api/v1/staff/employees/{emp['id']}/certificate-of-service/pdf",
        headers=auth_headers(fern42_user),
    )
    assert r.status_code == 404


# ── Proof of Work Certificate ────────────────────────────────────

@pytest.mark.asyncio
async def test_powc_prefill_pulls_from_completed_review(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    # Give the employee a skill and a completed review with ratings.
    await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                     json={"skills_acquired": [{"skill": "Tiling"}]})
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews",
                                headers=headers, json={"year": 2026})).json()
    await client.patch(f"/api/v1/staff/reviews/{review['id']}", headers=headers,
                       json={"punctuality": "excellent", "reliability": "good"})
    await client.post(f"/api/v1/staff/reviews/{review['id']}/complete", headers=headers, json={})

    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/powc/prefill", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["punctuality"] == "excellent"
    assert body["reliability"] == "good"
    assert body["source_review_id"] == review["id"]
    assert [s["skill"] for s in body["skills"]] == ["Tiling"]


@pytest.mark.asyncio
async def test_powc_can_be_issued_without_any_review(client: AsyncClient, admin_user: User):
    """D10: no review must not block issuing — the ratings are entered by hand and
    rating_source records that."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/powc", headers=headers, json={
        "period_from": "2024-03-01", "period_to": "2026-07-17",
        "punctuality": "good", "reliability": "good",
    })
    assert r.status_code == 201, r.text
    assert r.json()["rating_source"] == "manual"


@pytest.mark.asyncio
async def test_powc_snapshots_skills_at_issue(client: AsyncClient, admin_user: User):
    """D11/D12: the certificate freezes the skills. Adding one afterwards must not
    change an already-issued certificate."""
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                     json={"skills_acquired": [{"skill": "Tiling"}]})
    cert = (await client.post(f"/api/v1/staff/employees/{emp['id']}/powc", headers=headers, json={
        "period_from": "2024-03-01", "period_to": "2026-07-17",
    })).json()
    assert [s["skill"] for s in cert["skills_snapshot"]] == ["Tiling"]

    # Add a second skill after issuing — the certificate must be unchanged.
    await client.put(f"/api/v1/staff/employees/{emp['id']}", headers=headers,
                     json={"skills_acquired": [{"skill": "Tiling"}, {"skill": "Flooring"}]})
    again = (await client.get(f"/api/v1/staff/employees/{emp['id']}/powc", headers=headers)).json()
    assert [s["skill"] for s in again[0]["skills_snapshot"]] == ["Tiling"]


@pytest.mark.asyncio
async def test_powc_pdf_names_real_employer_in_fern42_look(client: AsyncClient, admin_user: User):
    """The one sanctioned brand/tenant divergence: an Umber employee's certificate
    carries Fern42's look but must NAME Umber as the employer, or it misleads."""
    from pypdf import PdfReader
    import io
    headers = auth_headers(admin_user)  # admin_user is the Umber tenant
    emp = await _employee(client, headers)
    cert = (await client.post(f"/api/v1/staff/employees/{emp['id']}/powc", headers=headers, json={
        "period_from": "2024-03-01", "period_to": "2026-07-17",
    })).json()
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/powc/{cert['id']}/pdf", headers=headers)
    assert r.status_code == 200, r.text
    txt = "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.content)).pages)
    # The real employer is named somewhere in the document.
    assert "Umber" in txt


@pytest.mark.asyncio
async def test_powc_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    emp = await _employee(client, headers)
    r = await client.post(f"/api/v1/staff/employees/{emp['id']}/powc",
                          headers=auth_headers(fern42_user),
                          json={"period_from": "2024-03-01", "period_to": "2026-07-17"})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_powc_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/employees/1/powc")).status_code == 401


@pytest.fixture
async def no_instance_rows(fixture_session):
    """The suite shares ONE database; an instance-value row left behind would
    steer every later Brevo/content/certificate test. Removed before and after."""
    from sqlmodel import delete

    from app.models.app_setting import AppSetting
    from app.services.instance_values import INSTANCE_KEYS

    async def _clear():
        await fixture_session.exec(
            delete(AppSetting).where(AppSetting.key.in_(list(INSTANCE_KEYS)))  # type: ignore[attr-defined]
        )
        await fixture_session.commit()

    await _clear()
    yield
    await _clear()


async def _powc_text(client: AsyncClient, headers: dict) -> str:
    from pypdf import PdfReader
    import io
    emp = await _employee(client, headers)
    cert = (await client.post(f"/api/v1/staff/employees/{emp['id']}/powc", headers=headers, json={
        "period_from": "2024-03-01", "period_to": "2026-07-17",
    })).json()
    r = await client.get(f"/api/v1/staff/employees/{emp['id']}/powc/{cert['id']}/pdf", headers=headers)
    assert r.status_code == 200, r.text
    return "".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(r.content)).pages)


@pytest.mark.asyncio
async def test_powc_brand_is_the_installations_choice(
    client: AsyncClient, admin_user: User, fixture_session, no_instance_rows,
):
    """NI-1: which company lends its look is a row in `app_settings`, written on
    the bot by migration d1f4a2c7e9b3 — not a constant naming Fern42."""
    from app.models.app_setting import AppSetting
    fixture_session.add(AppSetting(key="certificate_brand_tenant", value="fern42"))
    await fixture_session.commit()
    txt = await _powc_text(client, auth_headers(admin_user))  # employer: Umber
    assert "Issued via Fern42" in txt
    assert "Umber" in txt


@pytest.mark.asyncio
async def test_powc_without_a_brand_uses_the_employers_own_look(
    client: AsyncClient, admin_user: User, no_instance_rows,
):
    """A fresh installation has no row and no default: the employer's letterhead."""
    txt = await _powc_text(client, auth_headers(admin_user))
    assert "Issued via Umber" in txt
    assert "Fern42" not in txt
