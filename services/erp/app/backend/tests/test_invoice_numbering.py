"""Invoice numbers without underscore, counted per company and issue date
(2026-11-25), and a draft's number following its issue date.

Each test uses issue dates in February 2025, which no other test file uses, so
"the first number of the day is 01" holds no matter what ran before. One
database serves the whole session; a shared date would make these counts
depend on the order pytest picks.
"""
import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlmodel import delete

from app.models.invoice import Invoice
from app.models.user import User
from app.services.invoice_numbering import next_invoice_number, number_prefix
from tests.conftest import auth_headers


async def _person(client: AsyncClient, headers: dict, last: str) -> int:
    r = await client.post("/api/v1/persons", headers=headers, json={"first_name": "Numbering", "last_name": last})
    return r.json()["id"]


async def _create(client: AsyncClient, headers: dict, person_id: int, issue_date: str, **extra) -> dict:
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": issue_date,
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
        **extra,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _update_body(inv: dict, issue_date: str) -> dict:
    return {
        "recipient_person_id": inv["recipient_person_id"],
        "issue_date": issue_date,
        "due_date": (date.fromisoformat(issue_date) + timedelta(days=30)).isoformat(),
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    }


@pytest.mark.asyncio
async def test_number_is_letters_and_digits_and_counts_per_company_and_day(
    client: AsyncClient, admin_user: User, tenants
):
    """The point of the change: what a customer pastes into their banking app.

    Letters and digits only, and short enough for the strictest limit found
    (18 characters). The suffix counts from 01 per company and date, so two
    companies on the same day do not share a series.
    """
    _, fern42 = tenants
    headers = auth_headers(admin_user)
    person_id = await _person(client, headers, "Format")

    first = await _create(client, headers, person_id, "2025-02-03")
    second = await _create(client, headers, person_id, "2025-02-03")
    other_company = await _create(client, headers, person_id, "2025-02-03", tenant_id=fern42.id)

    assert first["invoice_number"] == "INVU2025020301"
    assert second["invoice_number"] == "INVU2025020302"
    assert other_company["invoice_number"] == "INVF2025020301"
    for n in (first, second, other_company):
        assert re.fullmatch(r"[A-Z0-9]{1,18}", n["invoice_number"]), n["invoice_number"]


@pytest.mark.asyncio
async def test_suffix_grows_a_digit_past_99_instead_of_failing(session_factory, tenants):
    """The old random suffix had 100 numbers per day and then a 500. A count
    has no ceiling: the 100th invoice of a day is ...100, and the maximum is
    read numerically, so ...100 is higher than ...99 although it sorts lower."""
    umber, _ = tenants
    day = date(2025, 2, 4)
    prefix = number_prefix("U", day)
    async with session_factory() as s:
        for n in (99, 7):
            s.add(Invoice(
                tenant_id=umber.id, invoice_number=f"{prefix}{n:02d}", issue_date=day, due_date=day,
                subtotal_amount=Decimal("1.00"), total_amount=Decimal("1.00"),
            ))
        # Old spelling on the same date, and a number that merely STARTS like
        # the day: neither may count towards the series.
        s.add(Invoice(
            tenant_id=umber.id, invoice_number="INV_U2025020455", issue_date=day, due_date=day,
            subtotal_amount=Decimal("1.00"), total_amount=Decimal("1.00"),
        ))
        s.add(Invoice(
            tenant_id=umber.id, invoice_number=f"{prefix}X500", issue_date=day, due_date=day,
            subtotal_amount=Decimal("1.00"), total_amount=Decimal("1.00"),
        ))
        await s.commit()

        assert await next_invoice_number(s, "U", day) == f"{prefix}100"
        s.add(Invoice(
            tenant_id=umber.id, invoice_number=f"{prefix}100", issue_date=day, due_date=day,
            subtotal_amount=Decimal("1.00"), total_amount=Decimal("1.00"),
        ))
        await s.commit()
        assert await next_invoice_number(s, "U", day) == f"{prefix}101"

        await s.exec(delete(Invoice).where(Invoice.issue_date == day))  # type: ignore[arg-type]
        await s.commit()


@pytest.mark.asyncio
async def test_moving_a_drafts_issue_date_renumbers_it_and_its_reminder(client: AsyncClient, admin_user: User):
    """A draft moved from one month to another under its old number is the
    D108 mistake (August's invoice passing for July's) rebuilt by an edit.
    Its open "Send invoice X" reminder moves with it: new number in the title,
    new day as the due date, time of day kept."""
    headers = auth_headers(admin_user)
    person_id = await _person(client, headers, "Moved")
    template = await _create(client, headers, person_id, "2025-02-05")
    bulk = await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": template["id"], "total_count": 2,
    })
    assert bulk.status_code == 201, bulk.text
    draft = bulk.json()[0]
    assert draft["invoice_number"] == "INVU2025030501"

    moved = await client.put(f"/api/v1/invoices/{draft['id']}", headers=headers, json=_update_body(draft, "2025-02-12"))
    assert moved.status_code == 200, moved.text
    assert moved.json()["invoice_number"] == "INVU2025021201"
    assert moved.json()["issue_date"] == "2025-02-12"

    tasks = (await client.get("/api/v1/tasks?module=finance", headers=headers)).json()
    reminders = [t for t in tasks if t["links"] == [f"/finance/invoices/{draft['id']}"]]
    assert len(reminders) == 1
    assert reminders[0]["title"] == "Send invoice INVU2025021201"
    assert reminders[0]["due_date"].startswith("2025-02-12T09:00")

    # Saving again on the same date is not a move: the number stays.
    again = await client.put(f"/api/v1/invoices/{draft['id']}", headers=headers, json=_update_body(draft, "2025-02-12"))
    assert again.json()["invoice_number"] == "INVU2025021201"

    # admin_user is session-scoped; a past-dated open reminder would count as
    # overdue in the notifications suite (see test_invoices for the history).
    for t in reminders:
        await client.delete(f"/api/v1/tasks/{t['id']}", headers=headers)


@pytest.mark.asyncio
async def test_an_invoice_that_went_out_keeps_its_number(client: AsyncClient, admin_user: User):
    """The customer holds the PDF and may be paying against that number. A
    corrected date on a sent invoice does not rename it."""
    headers = auth_headers(admin_user)
    person_id = await _person(client, headers, "Sent")
    inv = await _create(client, headers, person_id, "2025-02-06")
    sent = await client.post(f"/api/v1/invoices/{inv['id']}/send", headers=headers)
    assert sent.status_code == 200, sent.text

    corrected = await client.put(f"/api/v1/invoices/{inv['id']}", headers=headers, json=_update_body(inv, "2025-02-07"))
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["invoice_number"] == inv["invoice_number"] == "INVU2025020601"
    assert corrected.json()["issue_date"] == "2025-02-07"


@pytest.mark.asyncio
async def test_a_renumber_that_collides_saves_nothing_and_says_so(
    client: AsyncClient, admin_user: User, monkeypatch
):
    """Two writers can count to the same number. On create the loop retries;
    on an edit the whole save is refused with a 409, the draft is left as it
    was, and saving again works."""
    from app.api.v1 import invoices as invoices_module

    headers = auth_headers(admin_user)
    person_id = await _person(client, headers, "Collide")
    taken = await _create(client, headers, person_id, "2025-02-08")
    draft = await _create(client, headers, person_id, "2025-02-09")

    async def already_taken(session, prefix, issue_date):
        return taken["invoice_number"]

    monkeypatch.setattr(invoices_module, "next_invoice_number", already_taken)
    r = await client.put(f"/api/v1/invoices/{draft['id']}", headers=headers, json=_update_body(draft, "2025-02-08"))
    assert r.status_code == 409, r.text
    assert "save again" in r.json()["detail"]

    unchanged = (await client.get(f"/api/v1/invoices/{draft['id']}", headers=headers)).json()
    assert unchanged["invoice_number"] == "INVU2025020901"
    assert unchanged["issue_date"] == "2025-02-09"

    monkeypatch.undo()
    retry = await client.put(f"/api/v1/invoices/{draft['id']}", headers=headers, json=_update_body(draft, "2025-02-08"))
    assert retry.status_code == 200, retry.text
    assert retry.json()["invoice_number"] == "INVU2025020802"


@pytest.mark.asyncio
async def test_search_ignores_the_underscore_both_ways(client: AsyncClient, admin_user: User, session_factory, tenants):
    """Invoices issued before 2026-11-25 keep INV_U...; customers quote them
    as INVU... because that is what their bank let them type. Either spelling
    finds either number."""
    umber, _ = tenants
    day = date(2025, 2, 10)
    old_number, new_number = "INV_U2025021077", "INVU2025021003"
    async with session_factory() as s:
        for number in (old_number, new_number):
            s.add(Invoice(
                tenant_id=umber.id, invoice_number=number, issue_date=day, due_date=day,
                subtotal_amount=Decimal("1.00"), total_amount=Decimal("1.00"),
            ))
        await s.commit()

    headers = auth_headers(admin_user)

    async def found(q: str) -> set[str]:
        r = await client.get("/api/v1/search", params={"q": q}, headers=headers)
        assert r.status_code == 200, r.text
        return {h["title"] for g in r.json()["groups"] for h in g["hits"] if h["kind"] == "invoice"}

    assert old_number in await found("INVU2025021077")
    assert new_number in await found("INV_U2025021003")
    assert {old_number, new_number} <= await found("invu20250210")
    # Underscores alone are not a query that matches every invoice.
    assert await found("__") == set()

    async with session_factory() as s:
        await s.exec(delete(Invoice).where(Invoice.issue_date == day))  # type: ignore[arg-type]
        await s.commit()
