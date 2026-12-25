"""Annual review PDF (Session 4e) — printed for the conversation, signed, filed.

The interesting property here is the release gate: both sides prepare without seeing
the other's view, and a PDF that ignored that would walk around the gate on paper.
"""
import re
from datetime import date, datetime
from decimal import Decimal

import pytest
from httpx import AsyncClient

from tests.conftest import auth_headers
from app.models.annual_review import AnnualReview
from app.models.employee import Employee
from app.models.tenant import Tenant
from app.models.user import User


def _body(html: str) -> str:
    """Comments out, whitespace collapsed — the template's comments quote the strings
    under test, so a raw `in` check can pass on a comment while the page renders
    nothing."""
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    html = re.sub(r"/\*.*?\*/", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", html)


def _tenant() -> Tenant:
    return Tenant(id=1, name="umber_works", display_name="Umber Works",
                  legal_name="Umber Works (Pty) Ltd")


def _employee() -> Employee:
    return Employee(id=1, tenant_id=1, first_name="Sipho", last_name="Dlamini",
                    employment_type="permanent", position="Groundskeeper",
                    hire_date=date(2024, 3, 1))


def _review(**overrides) -> AnnualReview:
    defaults = dict(
        id=1, employee_id=1, year=2026,
        cycle_start=date(2026, 3, 1), cycle_end=date(2027, 2, 28),
        status="open",
        employee_highlights="Learned to tile the guest bathrooms.",
        employee_lowlights="The winter months were slow.",
        employee_general="Happy here.",
        manager_highlights="Reliable through the whole peak season.",
        manager_lowlights="Occasionally late after long weekends.",
        manager_general="Valued team member.",
        punctuality="good", reliability="excellent",
        rating_note="Always tells us in advance when something comes up.",
        employee_input_released=False, manager_input_released=False,
    )
    defaults.update(overrides)
    return AnnualReview(**defaults)


def _render(review=None, completed_by_name=None) -> str:
    from app.services.pdf import _env, _RATING_LABELS, _fmt_days
    template = _env.get_template("annual_review.html.jinja")
    return template.render(
        review=review or _review(), employee=_employee(), tenant=_tenant(),
        completed_by_name=completed_by_name,
        rating=lambda v: _RATING_LABELS.get(v, "—") if v else "—",
        days=_fmt_days,
        logo_data_uri=None, generated_at=datetime(2026, 7, 17, 9, 30),
    )


# ── The release gate ──────────────────────────────────────────────

def test_unreleased_preparation_is_withheld_on_paper():
    """The whole point of the gate: neither side sees the other's prep before both
    release. A PDF printing it anyway hands it over on paper."""
    html = _body(_render(_review()))
    assert "Learned to tile the guest bathrooms" not in html
    assert "Reliable through the whole peak season" not in html
    assert "the employee has not shared their preparation" in html
    assert "the employer has not shared their preparation" in html


def test_released_side_prints_and_the_other_stays_withheld():
    """One-sided release must reveal exactly one side."""
    html = _body(_render(_review(employee_input_released=True)))
    assert "Learned to tile the guest bathrooms" in html
    assert "Reliable through the whole peak season" not in html
    assert "the employer has not shared their preparation" in html


def test_a_completed_review_prints_everything():
    """After the conversation both sides have seen it — withholding then would only
    make the filed copy useless."""
    html = _body(_render(_review(status="completed", completed_at=datetime(2026, 3, 1, 10, 0))))
    assert "Learned to tile the guest bathrooms" in html
    assert "Reliable through the whole peak season" in html
    assert "not released yet" not in html.lower()


def test_the_rating_follows_the_employer_side_gate():
    """Punctuality/reliability are the employer's assessment (D9) — released with the
    employer's side, not before."""
    assert "Good" not in _body(_render(_review()))
    assert "Good" in _body(_render(_review(manager_input_released=True)))


# ── Content ───────────────────────────────────────────────────────

def test_rating_prints_words_not_codes():
    html = _body(_render(_review(manager_input_released=True)))
    assert "Needs improvement" not in html
    assert "Good" in html and "Excellent" in html
    assert "needs_improvement" not in html and "good" not in html.split("<style>")[0]


def test_missing_rating_prints_a_dash_not_none():
    html = _body(_render(_review(manager_input_released=True, punctuality=None, reliability=None)))
    assert "None" not in html
    assert "—" in html


def test_open_review_leaves_the_outcome_blank_to_write_in():
    """The outcome is agreed IN the conversation — that is why it is printed empty."""
    html = _body(_render(_review()))
    assert "To be agreed in the conversation" in html
    assert "Unused annual leave otherwise falls away" in html


def test_completed_review_prints_the_agreed_outcome():
    html = _body(_render(_review(
        status="completed", carry_over_days=Decimal("5.00"), days_paid_out=Decimal("2.00"),
        outcome_note="Five days carried, two paid out.",
        completed_at=datetime(2026, 3, 1, 10, 0),
    ), completed_by_name="Tobias Hazel"))
    assert "Leave days carried into the new cycle</th><td>5</td>" in html
    assert "Leave days paid out</th><td>2</td>" in html
    assert "Five days carried, two paid out." in html
    assert "Tobias Hazel" in html


def test_leave_days_print_as_5_not_5_00():
    """Numeric(5,2) hands over Decimal("5.00") and Decimal's :g keeps the zeros —
    "5.00 days carried over" reads like a spreadsheet, not a signed agreement. Same
    trap as the information form's formula line."""
    html = _body(_render(_review(status="completed", carry_over_days=Decimal("5.00"))))
    assert "5.00" not in html
    # A real fraction must survive.
    html = _body(_render(_review(status="completed", carry_over_days=Decimal("5.50"))))
    assert "<td>5.5</td>" in html


def test_missing_outcome_days_print_zero_not_none():
    html = _body(_render(_review(status="completed", carry_over_days=None, days_paid_out=None)))
    assert "None" not in html
    assert "Leave days carried into the new cycle</th><td>0</td>" in html


def test_the_leave_cycle_is_printed_not_the_calendar_year():
    """The review sits on the hire-date anniversary, and the cycle it opens is where a
    carry-over lands (D1) — printing "2026" alone would hide that."""
    html = _body(_render())
    assert "01 March 2026 &ndash; 28 February 2027" in html


def test_both_signature_lines_are_present():
    html = _body(_render())
    assert "Employee signature &amp; date" in html
    assert "Employer signature &amp; date" in html


# ── Endpoint ──────────────────────────────────────────────────────

async def _seed_review(client: AsyncClient, headers: dict) -> tuple[dict, dict]:
    emp = (await client.post("/api/v1/staff/employees", headers=headers, json={
        "first_name": "Sipho", "last_name": "Reviewpdf",
        "employment_type": "permanent", "hire_date": "2024-03-01",
    })).json()
    review = (await client.post(f"/api/v1/staff/employees/{emp['id']}/reviews",
                                headers=headers, json={"year": 2026})).json()
    return emp, review


@pytest.mark.asyncio
async def test_review_pdf_endpoint_returns_pdf(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    _, review = await _seed_review(client, headers)
    r = await client.get(f"/api/v1/staff/reviews/{review['id']}/pdf", headers=headers)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf"
    assert r.content[:4] == b"%PDF"


@pytest.mark.asyncio
async def test_review_pdf_is_tenant_isolated(client: AsyncClient, admin_user: User, fern42_user: User):
    headers = auth_headers(admin_user)
    _, review = await _seed_review(client, headers)
    r = await client.get(f"/api/v1/staff/reviews/{review['id']}/pdf",
                         headers=auth_headers(fern42_user))
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_review_pdf_requires_auth(client: AsyncClient):
    assert (await client.get("/api/v1/staff/reviews/1/pdf")).status_code == 401
