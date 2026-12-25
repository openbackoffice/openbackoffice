"""Tests for Invoice CRUD, in-place corrections, status transitions, bulk-recurring."""
import re
from datetime import date

import pytest
from httpx import AsyncClient
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.conftest import auth_headers
from app.models.invoice import Invoice
from app.models.user import User


async def _make_person(client: AsyncClient, headers: dict, first="Invoice", last="Recipient") -> int:
    r = await client.post("/api/v1/persons", headers=headers, json={"first_name": first, "last_name": last})
    return r.json()["id"]


@pytest.mark.asyncio
async def test_create_invoice_umber_applies_vat(client: AsyncClient, admin_user: User):
    """Umber Works is VAT-registered — invoices must include 15% VAT."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "VAT", "Test")

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-01",
        "line_items": [{"description": "Consulting", "quantity": 2, "unit_price": 100}],
    })
    assert r.status_code == 201
    data = r.json()
    assert re.fullmatch(r"INVU20260701\d{2,}", data["invoice_number"])
    assert data["status"] == "draft"
    assert float(data["subtotal_amount"]) == 200.0
    assert float(data["vat_amount"]) == 30.0  # 15% of 200
    assert float(data["total_amount"]) == 230.0
    assert data["due_date"] == "2026-07-31"  # issue_date + 30 days
    return data["id"]


@pytest.mark.asyncio
async def test_create_invoice_fern42_no_vat(client: AsyncClient, fern42_user: User):
    """Fern42 is not VAT-registered — invoices must NOT include VAT."""
    headers = auth_headers(fern42_user)
    person_id = await _make_person(client, headers, "NoVAT", "Test")

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-02",
        "line_items": [{"description": "Accommodation", "quantity": 3, "unit_price": 500}],
    })
    assert r.status_code == 201
    data = r.json()
    assert re.fullmatch(r"INVF20260702\d{2,}", data["invoice_number"])
    assert float(data["vat_amount"]) == 0.0
    assert float(data["total_amount"]) == 1500.0


@pytest.mark.asyncio
async def test_subtotal_equals_sum_of_rounded_line_totals(client: AsyncClient, fern42_user: User):
    """Subtotal must be the sum of the per-line-rounded totals, not the raw products.

    0.25 x 0.10 = 0.025 -> stored line_total 0.02 (2dp). Two such lines: raw sum
    would be 0.05, but the displayed line totals add up to 0.04 — the subtotal has
    to match what the invoice visibly shows. Fern42 (no VAT) keeps totals exact.
    """
    headers = auth_headers(fern42_user)
    person_id = await _make_person(client, headers, "Rounding", "Test")

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-03",
        "line_items": [
            {"description": "Fraction A", "quantity": "0.25", "unit_price": "0.10"},
            {"description": "Fraction B", "quantity": "0.25", "unit_price": "0.10"},
        ],
    })
    assert r.status_code == 201
    data = r.json()
    line_sum = sum(float(li["line_total"]) for li in data["line_items"])
    assert float(data["subtotal_amount"]) == pytest.approx(line_sum)
    assert float(data["subtotal_amount"]) == 0.04  # not the raw 0.05
    assert float(data["total_amount"]) == 0.04


@pytest.mark.asyncio
async def test_create_invoice_requires_exactly_one_recipient(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "issue_date": "2026-07-06",
        "line_items": [],
    })
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_sent_invoice_is_corrected_in_place(client: AsyncClient, admin_user: User):
    """the operator’s extra round (2026-07-29): correcting a sent invoice keeps the
    document. Same id, same number, one row in the list, and the state it
    replaced is readable afterwards."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Correct", "InPlace")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-05",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 50}],
    })
    inv_id = r.json()["id"]
    number = r.json()["invoice_number"]

    sent = await client.post(f"/api/v1/invoices/{inv_id}/send", headers=headers)
    assert sent.status_code == 200
    assert sent.json()["status"] == "sent"

    original_due = sent.json()["due_date"]
    edited = await client.put(f"/api/v1/invoices/{inv_id}", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-05",
        "due_date": "2026-08-15",
        "line_items": [{"description": "Changed", "quantity": 1, "unit_price": 99}],
    })
    assert edited.status_code == 200
    assert edited.json()["invoice_number"] == number      # the number never moves
    assert edited.json()["id"] == inv_id
    assert edited.json()["revision_count"] == 1           # the "edited" marker
    assert edited.json()["status"] == "sent"              # correcting is not un-sending

    trail = await client.get(f"/api/v1/invoices/{inv_id}/revisions", headers=headers)
    assert trail.status_code == 200
    entries = trail.json()
    assert len(entries) == 1
    fields = {c["field"]: c for c in entries[0]["changes"]}
    assert fields["Total"]["before"].startswith("57.50")  # 50 + 15% VAT
    assert fields["Total"]["after"].startswith("113.85")  # 99 + 15% VAT
    assert fields["Due date"]["before"] == original_due
    assert fields["Due date"]["after"] == "2026-08-15"
    # Untouched fields stay out of the entry — the trail names what moved.
    assert "Recipient" not in fields and "Issue date" not in fields
    assert fields["Line items"]["before_lines"][0]["description"] == "Item"
    assert fields["Line items"]["after_lines"][0]["description"] == "Changed"
    assert entries[0]["changed_by_name"] == admin_user.name


@pytest.mark.asyncio
async def test_correcting_a_paid_invoice_is_refused(client: AsyncClient, admin_user: User):
    """Money already booked freezes the document. Changing the total under a
    payment is how a half-paid invoice would silently become a settled one."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Paid", "Frozen")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-04",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 100}],
    })
    inv_id = r.json()["id"]
    await client.post(f"/api/v1/invoices/{inv_id}/send", headers=headers)
    pay = await client.post(f"/api/v1/invoices/{inv_id}/payments", headers=headers, json={
        "amount": "10.00", "paid_on": "2026-07-05",
    })
    assert pay.status_code == 201

    edit = await client.put(f"/api/v1/invoices/{inv_id}", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-04",
        "due_date": "2026-07-31",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 80}],
    })
    assert edit.status_code == 409
    withdraw = await client.post(f"/api/v1/invoices/{inv_id}/unsend", headers=headers)
    assert withdraw.status_code == 409


@pytest.mark.asyncio
async def test_unsend_puts_a_sent_invoice_back_to_draft(client: AsyncClient, admin_user: User):
    """"es müsste eine möglichkeit geben, zurück als draft oder not sent zu
    setzen" — there was none before this round."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Withdraw", "Test")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-07",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 100}],
    })
    inv_id = r.json()["id"]
    await client.post(f"/api/v1/invoices/{inv_id}/send", headers=headers)

    back = await client.post(f"/api/v1/invoices/{inv_id}/unsend", headers=headers)
    assert back.status_code == 200
    assert back.json()["status"] == "draft"
    # And it can go out again afterwards — the point is a second attempt, not a
    # dead end.
    assert (await client.post(f"/api/v1/invoices/{inv_id}/send", headers=headers)).status_code == 200
    # A draft has nothing to withdraw.
    await client.post(f"/api/v1/invoices/{inv_id}/unsend", headers=headers)
    again = await client.post(f"/api/v1/invoices/{inv_id}/unsend", headers=headers)
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_draft_edits_leave_no_revision(client: AsyncClient, admin_user: User):
    """A draft has never been out of the building, so editing it is not a
    correction and must not fill the trail with noise."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Draft", "Edit")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-08",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    })
    inv_id = r.json()["id"]
    edited = await client.put(f"/api/v1/invoices/{inv_id}", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-08",
        "due_date": "2026-07-31",
        "line_items": [{"description": "Item", "quantity": 2, "unit_price": 10}],
    })
    assert edited.status_code == 200
    assert edited.json()["revision_count"] == 0
    assert (await client.get(f"/api/v1/invoices/{inv_id}/revisions", headers=headers)).json() == []


@pytest.mark.asyncio
async def test_reopen_endpoint_is_gone(client: AsyncClient, admin_user: User):
    """The supersede path was retired with this round; nothing may recreate it."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "NoReopen", "Test")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-09",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 100}],
    })
    inv_id = r.json()["id"]
    gone = await client.post(f"/api/v1/invoices/{inv_id}/reopen", headers=headers)
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_status_transitions(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Status", "Test")
    # Issued TODAY, not on a fixed date. The due date is derived (issue + 30
    # days), and the lazy overdue flip reads it against the real clock — a
    # hardcoded July issue date passed its due date on 2026-08-01 and turned the
    # final `sent` assertion into `overdue`. The test was right about the
    # workflow and wrong about time.
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": date.today().isoformat(),
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    })
    inv_id = r.json()["id"]

    # Since D80 (2026-07-28) "paid" is not a status anyone sets, at any point in
    # the chain — it is what the payment rows add up to. The refusal names the
    # way in rather than saying "invalid".
    bad = await client.put(f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": "paid"})
    assert bad.status_code == 400
    assert "Record a payment" in bad.json()["detail"]

    await client.post(f"/api/v1/invoices/{inv_id}/send", headers=headers)
    still_refused = await client.put(
        f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": "paid"}
    )
    assert still_refused.status_code == 400

    # 'closed' no longer exists (D64, 2026-07-26)
    gone = await client.put(f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": "closed"})
    assert gone.status_code == 400

    # Workflow moves still work, and reminded <-> overdue <-> sent stay open.
    for target in ("reminded", "overdue", "sent"):
        step = await client.put(
            f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": target}
        )
        assert step.status_code == 200, step.text
        assert step.json()["status"] == target

    # Recording the money is what makes it paid, and then the workflow column is
    # frozen: the way back is to remove the payment (D80, replacing D66's
    # paid -> sent correction arrow with the act it actually describes).
    # Pay the whole outstanding, VAT included — the line item is 10 net.
    total = (await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)).json()["total_amount"]
    pay = await client.post(f"/api/v1/invoices/{inv_id}/payments", headers=headers, json={
        "amount": total, "paid_on": "2026-07-20",
    })
    assert pay.status_code == 201, pay.text
    assert pay.json()["payment_state"] == "paid"
    assert (await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)).json()["status"] == "paid"

    frozen = await client.put(f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": "sent"})
    assert frozen.status_code == 409

    payment_id = pay.json()["payments"][0]["id"]
    removed = await client.delete(f"/api/v1/payments/{payment_id}", headers=headers)
    assert removed.status_code == 200
    assert removed.json()["payment_state"] == "unpaid"
    assert (await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)).json()["status"] == "sent"

    to_draft = await client.put(f"/api/v1/invoices/{inv_id}/status", headers=headers, json={"status": "draft"})
    assert to_draft.status_code == 400


@pytest.mark.asyncio
async def test_bulk_recurring_substitutes_placeholders(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Recurring", "Test")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-01",
        "line_items": [{"description": "Rent {MONTH_YEAR}", "quantity": 1, "unit_price": 1000}],
    })
    template_id = r.json()["id"]

    # total_count counts the SERIES, template included (the operator’s extra round):
    # 4 means this one plus three more.
    bulk = await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": template_id,
        "total_count": 4,
    })
    assert bulk.status_code == 201
    generated = bulk.json()
    assert len(generated) == 3
    descriptions = [inv["line_items"][0]["description"] for inv in generated]
    assert descriptions == ["Rent August 2026", "Rent September 2026", "Rent October 2026"]
    assert all(inv["recurring_parent_id"] == template_id for inv in generated)
    # Amounts identical across all generated months (Umber applies 15% VAT: 1000 * 1.15 = 1150)
    assert all(float(inv["total_amount"]) == 1150.0 for inv in generated)
    # The number carries the invoice's OWN month. This is the fix for the round's
    # opening complaint: three invoices numbered ...20260729xx, of which the operator
    # mailed the wrong one because nothing on the row said which month it was.
    assert [inv["invoice_number"][4:12] for inv in generated] == ["20260801", "20260901", "20261001"]
    assert all(inv["invoice_number"].startswith("INVU") for inv in generated)
    # Both dates move by a whole month, so the payment term stays what the
    # template said instead of drifting with a +30-day recomputation.
    assert [inv["issue_date"] for inv in generated] == ["2026-08-01", "2026-09-01", "2026-10-01"]
    assert [inv["due_date"] for inv in generated] == ["2026-08-31", "2026-09-30", "2026-10-31"]


@pytest.mark.asyncio
async def test_recurring_preview_lists_the_whole_series(client: AsyncClient, admin_user: User):
    """The preview exists because the run was invisible until it had happened."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Preview", "Series")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-01",
        "line_items": [{"description": "Rent {MONTH_NAME}", "quantity": 1, "unit_price": 1000}],
    })
    template_id = r.json()["id"]

    preview = await client.get(
        f"/api/v1/invoices/{template_id}/recurring-preview?total_count=3", headers=headers
    )
    assert preview.status_code == 200
    rows = preview.json()
    assert len(rows) == 3                      # the count on screen IS the count in the field
    assert [row["exists"] for row in rows] == [True, False, False]
    assert rows[0]["invoice_id"] == template_id
    assert [row["issue_date"] for row in rows] == ["2026-07-01", "2026-08-01", "2026-09-01"]
    assert [row["line_descriptions"][0] for row in rows] == ["Rent {MONTH_NAME}", "Rent August", "Rent September"]
    # Only the part of the number that is knowable before the insert.
    assert rows[1]["invoice_number_prefix"].endswith("20260801")

    # Nothing was created by looking.
    listed = (await client.get("/api/v1/invoices?tenant=all", headers=headers)).json()
    assert sum(1 for inv in listed if inv["recurring_parent_id"] == template_id) == 0


@pytest.mark.asyncio
async def test_bulk_recurring_raises_a_send_reminder_per_draft(client: AsyncClient, admin_user: User):
    """FB1 — each generated draft gets a dated "Send invoice X" task.

    This is what lets the Finance list drop drafts from its default view: a
    twelve-month run is eleven future rows that are not this month's work, but
    forgetting them is worse than scrolling past them. So the drafts go quiet
    and the reminder gets loud, on the right day.
    """
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Reminder", "Series")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-10",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": 1000}],
    })
    template_id = r.json()["id"]

    bulk = await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": template_id, "total_count": 3,
    })
    assert bulk.status_code == 201
    generated = bulk.json()

    tasks = (await client.get("/api/v1/tasks?module=finance", headers=headers)).json()
    by_title = {t["title"]: t for t in tasks}
    for inv in generated:
        task = by_title.get(f"Send invoice {inv['invoice_number']}")
        assert task is not None, f"no reminder for {inv['invoice_number']}"
        # Due on the ISSUE date, not the invoice's due date: the issue date is
        # when someone has to press send. A reminder on the due date is a month
        # late, which is the whole failure this replaces.
        assert task["due_date"].startswith(inv["issue_date"])
        assert task["tenant_id"] == inv["tenant_id"]
        # Whoever is at the desk that morning should be able to send it.
        assert task["visibility"] == "company"
        assert task["links"] == [f"/finance/invoices/{inv['id']}"]
        # FB8: the reminder names the CUSTOMER, not just our own company.
        # `bulk_recurring` writes through a dict that bypasses the input
        # schema, so this path in particular has to be pinned — it is the one
        # that produced the ten unlinked reminders found on production.
        assert task["contact_id"] == person_id, task
        assert task["contact_type"] == "person", task
        assert task["contact_name"], "the card needs a name, not just an id"

    # The template is not given one — it already exists and has its own history.
    assert f"Send invoice {r.json()['invoice_number']}" not in by_title

    # `module` is a marker, not a gate: the reminder still shows up in the
    # ordinary dashboard feed, which is where anyone would actually see it.
    plain_feed = (await client.get("/api/v1/tasks", headers=headers)).json()
    assert any(t["title"] == f"Send invoice {generated[0]['invoice_number']}" for t in plain_feed)

    # `admin_user` is session-scoped, and the notifications suite later asks
    # "how many overdue tasks does this user have". Left standing, three
    # future-dated "Send invoice X" reminders on the same account would fail
    # those counts in whatever order pytest happened to pick — the exact
    # failure this test round produced.
    for task in plain_feed:
        if task["title"].startswith("Send invoice ") and task["crm_note_id"] is None:
            await client.delete(f"/api/v1/tasks/{task['id']}", headers=headers)


async def _recurring_pair(client: AsyncClient, headers: dict, label: str) -> dict:
    """A template plus one generated draft that carries a send-reminder.

    Returns the generated draft. Every FB5 test below needs exactly this
    setup, and building it by hand three times is how the three would drift.
    """
    person_id = await _make_person(client, headers, label, "Reminder")
    template = (await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-11",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": 100}],
    })).json()
    generated = (await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": template["id"], "total_count": 2,
    })).json()
    return generated[0]


async def _reminders_for(client: AsyncClient, headers: dict, invoice: dict) -> list[dict]:
    """Every send-reminder of one invoice, completed ones included.

    `include_completed` is not optional here even though it looks it: with
    `?module=` the list endpoint drops completed rows by default, so without
    the flag a settled reminder and a deleted one look identical — which is
    both halves of what these tests have to tell apart.
    """
    tasks = (await client.get(
        "/api/v1/tasks?module=finance&include_completed=true", headers=headers
    )).json()
    return [t for t in tasks if t["links"] == [f"/finance/invoices/{invoice['id']}"]]


async def _reminder_for(client: AsyncClient, headers: dict, invoice: dict) -> dict | None:
    found = await _reminders_for(client, headers, invoice)
    return found[0] if found else None


@pytest.mark.asyncio
async def test_sending_completes_the_send_reminder(client: AsyncClient, admin_user: User):
    """FB5 — the reminder is ABOUT the transition, so the transition settles it.

    the operator marked an invoice as sent and the notification kept saying "Send
    invoice … due today": two surfaces disagreeing about one fact.
    """
    headers = auth_headers(admin_user)
    invoice = await _recurring_pair(client, headers, "Settle")

    before = await _reminder_for(client, headers, invoice)
    assert before is not None and before["completed_at"] is None

    sent = await client.post(f"/api/v1/invoices/{invoice['id']}/send", headers=headers)
    assert sent.status_code == 200

    after = await _reminder_for(client, headers, invoice)
    assert after is not None and after["completed_at"] is not None

    await client.delete(f"/api/v1/tasks/{after['id']}", headers=headers)


@pytest.mark.asyncio
async def test_mark_as_sent_completes_the_send_reminder(client: AsyncClient, admin_user: User):
    """The status endpoint is the other door out of draft, and the button
    the operator actually pressed. Both have to settle the reminder or the coupling
    holds only on the path nobody used."""
    headers = auth_headers(admin_user)
    invoice = await _recurring_pair(client, headers, "MarkSent")

    put = await client.put(
        f"/api/v1/invoices/{invoice['id']}/status", headers=headers, json={"status": "sent"}
    )
    assert put.status_code == 200

    after = await _reminder_for(client, headers, invoice)
    assert after is not None and after["completed_at"] is not None

    await client.delete(f"/api/v1/tasks/{after['id']}", headers=headers)


@pytest.mark.asyncio
async def test_unsending_reopens_the_send_reminder(client: AsyncClient, admin_user: User):
    """Withdrawing makes the job real again (decision the operator, FB5), so the
    reminder reopens rather than a second one being minted — two open "Send
    invoice X" rows would both demand the same single click."""
    headers = auth_headers(admin_user)
    invoice = await _recurring_pair(client, headers, "Unsend")

    await client.post(f"/api/v1/invoices/{invoice['id']}/send", headers=headers)
    back = await client.post(f"/api/v1/invoices/{invoice['id']}/unsend", headers=headers)
    assert back.status_code == 200

    matching = await _reminders_for(client, headers, invoice)
    assert len(matching) == 1, "unsend must reopen the reminder, not add a second"
    reopened = matching[0]
    assert reopened["completed_at"] is None

    await client.delete(f"/api/v1/tasks/{reopened['id']}", headers=headers)


@pytest.mark.asyncio
async def test_deleting_a_draft_removes_its_open_reminder(client: AsyncClient, admin_user: User):
    """An open reminder for a document that no longer exists nags about
    nothing, and its link leads to a 404."""
    headers = auth_headers(admin_user)
    invoice = await _recurring_pair(client, headers, "DeleteDraft")
    assert await _reminder_for(client, headers, invoice) is not None

    gone = await client.delete(f"/api/v1/invoices/{invoice['id']}", headers=headers)
    assert gone.status_code == 204
    assert await _reminder_for(client, headers, invoice) is None


@pytest.mark.asyncio
async def test_recurring_needs_at_least_two(client: AsyncClient, admin_user: User):
    """A series of one is the invoice you are already looking at."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Single", "Series")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-12",
        "line_items": [{"description": "Rent", "quantity": 1, "unit_price": 10}],
    })
    template_id = r.json()["id"]
    too_few = await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": template_id, "total_count": 1,
    })
    assert too_few.status_code == 400
    # The renamed field is a hard break on purpose: an old caller must not get
    # one invoice fewer than it asked for in silence.
    old_field = await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": template_id, "count": 3,
    })
    assert old_field.status_code == 422


def _rig_number_collisions(monkeypatch, sentinel: str, collide_calls: int):
    """Force the first N next_invoice_number calls to return `sentinel`.

    Deterministically exercises the collision->rollback->retry path in
    _create_invoice_with_number, which used to expire the caller's ORM objects
    and blow up with MissingGreenlet (intermittent 500 on bulk-recurring/reopen).

    The calls after the rigged ones go to the REAL generator. Until 2026-11-25
    they could not: the suffix was two random digits, roughly a quarter of the
    100 per day was taken by earlier tests in the shared database, and the three
    draws left after the sentinel failed about one run in seventy. The suffix
    now counts, so the real generator always has a next number and the retry
    landing on it is part of what this checks.
    """
    from app.api.v1 import invoices as invoices_module
    real = invoices_module.next_invoice_number
    state = {"calls": 0}

    async def rigged(session, prefix, issue_date):
        state["calls"] += 1
        if state["calls"] <= collide_calls:
            return sentinel
        return await real(session, prefix, issue_date)

    monkeypatch.setattr(invoices_module, "next_invoice_number", rigged)


@pytest.mark.asyncio
async def test_bulk_recurring_survives_number_collision(client: AsyncClient, admin_user: User, monkeypatch):
    """Regression: a number collision mid-bulk rolls the session back; the loop must
    keep working from snapshotted values instead of touching expired ORM objects."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Collision", "Bulk")

    # Call 1 (template) takes the sentinel and succeeds; calls 2+3 (first bulk
    # invoice) collide with it and force two rollback+retry rounds; call 4+ are real.
    _rig_number_collisions(monkeypatch, "INV_U_COLLISION_BULK", collide_calls=3)

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-01",
        "line_items": [{"description": "Rent {MONTH_YEAR}", "quantity": 1, "unit_price": 100}],
    })
    assert r.status_code == 201
    assert r.json()["invoice_number"] == "INV_U_COLLISION_BULK"

    bulk = await client.post("/api/v1/invoices/bulk-recurring", headers=headers, json={
        "template_invoice_id": r.json()["id"],
        "total_count": 3,
    })
    assert bulk.status_code == 201
    generated = bulk.json()
    assert len(generated) == 2
    assert all(inv["invoice_number"] != "INV_U_COLLISION_BULK" for inv in generated)
    # The retries land on real counted numbers for the drafts' own months.
    assert [inv["invoice_number"][:12] for inv in generated] == ["INVU20260801", "INVU20260901"]
    descriptions = [inv["line_items"][0]["description"] for inv in generated]
    assert descriptions == ["Rent August 2026", "Rent September 2026"]


@pytest.mark.asyncio
async def test_crm_cross_linking(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "CrossLink", "Test")
    await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-13",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    })
    r = await client.get(f"/api/v1/persons/{person_id}/invoices", headers=headers)
    assert r.status_code == 200
    assert len(r.json()) >= 1


@pytest.mark.asyncio
async def test_invoice_tenant_visibility(client: AsyncClient, admin_user: User, fern42_user: User):
    """Semantics since Optimierungsrunde Finance/Invoicing (2026-07-13):
    the LIST defaults to the active tenant, ?tenant=all is the explicit
    cross-tenant view, and by-id GET works regardless of the active tenant
    (the cross-tenant CRM Financial-Info links invoices of both companies)."""
    headers_umber = auth_headers(admin_user)
    headers_fern42 = auth_headers(fern42_user)
    person_id = await _make_person(client, headers_umber, "Visibility", "Person")
    r = await client.post("/api/v1/invoices", headers=headers_umber, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-14",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    })
    inv_id = r.json()["id"]

    default_listing = await client.get("/api/v1/invoices", headers=headers_fern42)
    assert inv_id not in {i["id"] for i in default_listing.json()}

    all_listing = await client.get("/api/v1/invoices", params={"tenant": "all"}, headers=headers_fern42)
    assert inv_id in {i["id"] for i in all_listing.json()}

    direct = await client.get(f"/api/v1/invoices/{inv_id}", headers=headers_fern42)
    assert direct.status_code == 200

    bad = await client.get("/api/v1/invoices", params={"tenant": "bogus"}, headers=headers_fern42)
    assert bad.status_code == 400


@pytest.mark.asyncio
async def test_create_invoice_with_explicit_tenant(client: AsyncClient, admin_user: User):
    """The create form's tenant dropdown: an Umber-active user can invoice AS Fern42."""
    headers = auth_headers(admin_user)
    tenants = (await client.get("/api/v1/tenants/basic", headers=headers)).json()
    fern42_id = next(t["id"] for t in tenants if "Fern42" in t["display_name"])
    person_id = await _make_person(client, headers, "TenantChoice", "Test")

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": fern42_id,
        "recipient_person_id": person_id,
        "issue_date": "2026-07-15",
        "line_items": [{"description": "Cross-tenant item", "quantity": 1, "unit_price": 100}],
    })
    assert r.status_code == 201
    data = r.json()
    assert data["tenant_id"] == fern42_id
    assert data["invoice_number"].startswith("INVF")
    assert float(data["vat_amount"]) == 0.0  # Fern42 is not VAT-registered

    unknown = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": 99999,
        "recipient_person_id": person_id,
        "issue_date": "2026-07-15",
        "line_items": [{"description": "x", "quantity": 1, "unit_price": 1}],
    })
    assert unknown.status_code == 404


@pytest.mark.asyncio
async def test_auto_overdue_on_read(client: AsyncClient, admin_user: User):
    """E7: a sent invoice past its due date flips to overdue on the next read."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Overdue", "Auto")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-01-01",
        "due_date": "2026-01-31",
        "line_items": [{"description": "Old item", "quantity": 1, "unit_price": 10}],
    })
    inv_id = r.json()["id"]
    sent = await client.post(f"/api/v1/invoices/{inv_id}/send", headers=headers)
    assert sent.json()["status"] == "sent"

    got = await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)
    assert got.json()["status"] == "overdue"


@pytest.mark.asyncio
async def test_duplicate_creates_independent_draft(client: AsyncClient, admin_user: User):
    """E5: duplicate copies content into a fresh draft with NO lineage back to the source."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Duplicate", "Source")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-16",
        "customer_reference": "PO-9",
        "line_items": [
            {"description": "First item", "quantity": 2, "unit_price": 50},
            {"description": "Second item", "quantity": 1, "unit_price": 30},
        ],
    })
    src = r.json()
    await client.post(f"/api/v1/invoices/{src['id']}/send", headers=headers)

    dup = await client.post(f"/api/v1/invoices/{src['id']}/duplicate", headers=headers)
    assert dup.status_code == 201
    d = dup.json()
    assert d["id"] != src["id"]
    assert d["invoice_number"] != src["invoice_number"]
    assert d["status"] == "draft"
    assert d["version"] == 1
    assert d["superseded_by_id"] is None
    assert d["recurring_parent_id"] is None
    assert d["customer_reference"] == "PO-9"
    assert [li["description"] for li in d["line_items"]] == ["First item", "Second item"]
    assert float(d["total_amount"]) == float(src["total_amount"])

    # source keeps its own state — no version link was created
    src_after = (await client.get(f"/api/v1/invoices/{src['id']}", headers=headers)).json()
    assert src_after["superseded_by_id"] is None


@pytest.mark.asyncio
async def test_delete_draft_invoice(client: AsyncClient, admin_user: User):
    """E6: drafts are deletable; anything sent+ stays (accounting trail)."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Delete", "Draft")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-17",
        "line_items": [{"description": "Disposable", "quantity": 1, "unit_price": 10}],
    })
    inv_id = r.json()["id"]

    deleted = await client.delete(f"/api/v1/invoices/{inv_id}", headers=headers)
    assert deleted.status_code == 204
    assert (await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)).status_code == 404

    # non-draft is blocked
    r2 = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-17",
        "line_items": [{"description": "Kept", "quantity": 1, "unit_price": 10}],
    })
    sent_id = r2.json()["id"]
    await client.post(f"/api/v1/invoices/{sent_id}/send", headers=headers)
    blocked = await client.delete(f"/api/v1/invoices/{sent_id}", headers=headers)
    assert blocked.status_code == 409


@pytest.mark.asyncio
async def test_legacy_superseded_chain_stays_readable_and_out_of_the_list(
    client: AsyncClient, admin_user: User, fixture_session: AsyncSession
):
    """The v1/v2 rows the old reopen path produced are still in the operator’s database.

    Nothing creates them any more, so the chain is stitched by hand here — the
    point is what the app does with the ones that exist: the superseded row keeps
    working by id (it is a real document somebody was sent) but leaves the list,
    because "es ist nur noch eine" was the whole request. Deleting the successor
    while it is still a draft hands the current-version role back.
    """
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Legacy", "Chain")
    payload = {
        "recipient_person_id": person_id,
        "issue_date": "2026-07-18",
        "line_items": [{"description": "V1 item", "quantity": 1, "unit_price": 10}],
    }
    v1_id = (await client.post("/api/v1/invoices", headers=headers, json=payload)).json()["id"]
    v2_id = (await client.post("/api/v1/invoices", headers=headers, json=payload)).json()["id"]

    v1 = await fixture_session.get(Invoice, v1_id)
    v1.superseded_by_id = v2_id
    v2 = await fixture_session.get(Invoice, v2_id)
    v2.version = 2
    fixture_session.add(v1)
    fixture_session.add(v2)
    await fixture_session.commit()

    listed = (await client.get("/api/v1/invoices?tenant=all", headers=headers)).json()
    ids = {inv["id"] for inv in listed}
    assert v1_id not in ids
    assert v2_id in ids
    # The version-history card asks for them explicitly — without that opt-in it
    # could not link to the document that was replaced.
    with_old = (await client.get(
        "/api/v1/invoices?tenant=all&include_superseded=true", headers=headers
    )).json()
    assert v1_id in {inv["id"] for inv in with_old}
    # Still reachable by id, and still refuses to be edited: the correction
    # belongs on the version that replaced it.
    assert (await client.get(f"/api/v1/invoices/{v1_id}", headers=headers)).status_code == 200
    stale_edit = await client.put(f"/api/v1/invoices/{v1_id}", headers=headers, json={
        **payload, "due_date": "2026-07-31",
    })
    assert stale_edit.status_code == 409

    deleted = await client.delete(f"/api/v1/invoices/{v2_id}", headers=headers)
    assert deleted.status_code == 204
    v1_after = (await client.get(f"/api/v1/invoices/{v1_id}", headers=headers)).json()
    assert v1_after["superseded_by_id"] is None  # v1 is the current version again


@pytest.mark.asyncio
async def test_archived_recipient_blocked(client: AsyncClient, admin_user: User):
    """A deactivated contact must be reactivated before it can receive new invoices."""
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Archived", "Recipient")
    archived = await client.put(f"/api/v1/persons/{person_id}", headers=headers, json={"is_archived": True})
    assert archived.status_code == 200

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-19",
        "line_items": [{"description": "x", "quantity": 1, "unit_price": 1}],
    })
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_invoices_require_auth(client: AsyncClient):
    r = await client.get("/api/v1/invoices")
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_pdf_render_umber_with_logo_and_vat(client: AsyncClient, admin_user: User):
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "PDF", "UmberTest")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-20",
        "customer_reference": "PO-123",
        "line_items": [{"description": "Consulting", "quantity": 2, "unit_price": 100}],
    })
    inv_id = r.json()["id"]

    pdf = await client.get(f"/api/v1/invoices/{inv_id}/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content[:5] == b"%PDF-"
    assert len(pdf.content) > 5000  # embeds a real logo, should not be a tiny/empty PDF

    # pdf_path gets persisted on the invoice
    after = await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)
    assert after.json()["pdf_path"] is not None


@pytest.mark.asyncio
async def test_pdf_render_fern42_no_vat_section(client: AsyncClient, fern42_user: User):
    headers = auth_headers(fern42_user)
    person_id = await _make_person(client, headers, "PDF", "Fern42Test")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-21",
        "line_items": [{"description": "Accommodation", "quantity": 1, "unit_price": 500}],
    })
    inv_id = r.json()["id"]

    pdf = await client.get(f"/api/v1/invoices/{inv_id}/pdf", headers=headers)
    assert pdf.status_code == 200
    assert pdf.content[:5] == b"%PDF-"


# ── Sending the invoice out of the app (the operator’s extra round, 2026-07-29) ──
#
# The gap he named: "nun, da wir die mailfunktion haben ... Invoice generiert
# direkt aus dem mail senden, dem kontakt anhängen". Send used to download the
# PDF and open a mailto: draft, so the app never learned whether the invoice
# actually went out and nothing about it reached the contact's history.

@pytest.mark.asyncio
async def test_send_invoice_by_mail_attaches_pdf_and_links_the_contact(
    client: AsyncClient, tenants, admin_user: User, monkeypatch
):
    from tests.test_mail import farm_account, patch_accounts
    from app.services import mail_smtp

    umber, fern42 = tenants
    patch_accounts(monkeypatch, farm_account(umber.id))
    wire = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: wire.append(msg))

    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Mailed", "Recipient")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-22",
        "line_items": [{"description": "Cottage Rental", "quantity": 1, "unit_price": 7000}],
    })
    inv_id = r.json()["id"]
    number = r.json()["invoice_number"]

    sent = await client.post(f"/api/v1/invoices/{inv_id}/send-mail", headers=headers, json={
        "to": "karla@example.com",
        "subject": f"Invoice {number}",
        "body_html": "<p>Please find the invoice attached.</p>",
    })
    assert sent.status_code == 201, sent.text
    body = sent.json()
    assert body["invoice"]["status"] == "sent"      # the flip happens here, last
    assert body["contact_linked"] is True

    # The PDF really rode along, under the invoice's own number.
    attachments = [p for p in wire[0].iter_attachments()]
    assert [a.get_filename() for a in attachments] == [f"{number}.pdf"]
    assert attachments[0].get_payload(decode=True)[:5] == b"%PDF-"

    # And the mail is on the contact's history — by id, not by address match.
    # (The card on a contact page reads exactly this query.)
    mails = await client.get(
        "/api/v1/mail/inbox",
        headers=headers,
        params={"contact_person_id": person_id, "folder": "Sent"},
    )
    assert mails.status_code == 200
    assert any(m["id"] == body["mail_id"] for m in mails.json()["items"])


@pytest.mark.asyncio
async def test_send_invoice_by_mail_defaults_to_the_invoices_own_company(
    client: AsyncClient, tenants, admin_user: User, monkeypatch
):
    """A Fern42 invoice leaves from the Fern42 mailbox even though the caller's
    active company is Umber. The document already carries that letterhead."""
    from dataclasses import replace
    from tests.test_mail import FARM_ACCOUNT, patch_accounts
    from app.services import mail_smtp

    umber, fern42 = tenants
    patch_accounts(
        monkeypatch,
        replace(FARM_ACCOUNT, key="umber", tenant_id=umber.id,
                address="info@umberworks.example", display_name="Umber Works"),
        replace(FARM_ACCOUNT, tenant_id=fern42.id),
    )
    wire = []
    monkeypatch.setattr(mail_smtp, "_deliver", lambda account, msg: wire.append(msg))

    headers = auth_headers(admin_user)  # active company: Umber
    person_id = await _make_person(client, headers, "Fern42", "Guest")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "tenant_id": fern42.id,
        "recipient_person_id": person_id,
        "issue_date": "2026-07-23",
        "line_items": [{"description": "Stay", "quantity": 1, "unit_price": 100}],
    })
    inv_id = r.json()["id"]

    options = await client.get(f"/api/v1/invoices/{inv_id}/mail-accounts", headers=headers)
    assert options.status_code == 200
    assert options.json()[0]["key"] == "fern42"          # the invoice's company leads
    assert options.json()[0]["is_invoice_company"] is True

    sent = await client.post(f"/api/v1/invoices/{inv_id}/send-mail", headers=headers, json={
        "to": "guest@example.com", "subject": "Invoice", "body_html": "<p>Hi</p>",
    })
    assert sent.status_code == 201, sent.text
    assert wire[0]["From"] == "Fern42 <info@fern42.example>"


@pytest.mark.asyncio
async def test_failed_delivery_leaves_the_invoice_a_draft(
    client: AsyncClient, tenants, admin_user: User, monkeypatch
):
    """Status moves LAST. An invoice that could not be delivered must not sit
    there claiming it was sent."""
    from tests.test_mail import farm_account, patch_accounts
    from app.services import mail_smtp

    umber, _ = tenants
    patch_accounts(monkeypatch, farm_account(umber.id))

    def boom(account, msg):
        raise OSError("smtp is down")

    monkeypatch.setattr(mail_smtp, "_deliver", boom)

    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "Undeliverable", "Recipient")
    inv_id = (await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-24",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    })).json()["id"]

    failed = await client.post(f"/api/v1/invoices/{inv_id}/send-mail", headers=headers, json={
        "to": "nobody@example.com", "subject": "Invoice", "body_html": "<p>Hi</p>",
    })
    assert failed.status_code == 502
    assert (await client.get(f"/api/v1/invoices/{inv_id}", headers=headers)).json()["status"] == "draft"


@pytest.mark.asyncio
async def test_send_invoice_by_mail_without_a_mailbox_says_so(
    client: AsyncClient, admin_user: User, monkeypatch
):
    from tests.test_mail import patch_accounts

    patch_accounts(monkeypatch)  # no mailboxes at all
    headers = auth_headers(admin_user)
    person_id = await _make_person(client, headers, "NoBox", "Recipient")
    inv_id = (await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": person_id,
        "issue_date": "2026-07-25",
        "line_items": [{"description": "Item", "quantity": 1, "unit_price": 10}],
    })).json()["id"]

    r = await client.post(f"/api/v1/invoices/{inv_id}/send-mail", headers=headers, json={
        "to": "x@example.com", "subject": "Invoice", "body_html": "<p>Hi</p>",
    })
    assert r.status_code == 400
    assert "mailbox" in r.json()["detail"].lower()
