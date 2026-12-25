"""FB8 Block C — "last activity" on the contact list.

The three things worth protecting here, in order of how expensive getting them
wrong would be:

  1. **Every source inherits its own module's filter.** The preview line is a
     NEW channel through which other modules' content can surface in a list
     that everyone with `contacts:view` can open. A user without `finance` must
     not learn an invoice exists; a personal mailbox must not leak a subject.
  2. **The value is DERIVED, not `updated_at`.** A contact with a note from
     today and an edit-mask save from June must sort as active today. A test
     that only checks "a timestamp came back" would pass on the broken version.
  3. **The fields carry real values.** They default to `None` on the schema, so
     a wiring mistake ships an empty column instead of raising — which is why
     every assertion below goes through a real note rather than a fixture.
"""
from datetime import datetime, timedelta

from httpx import AsyncClient
from sqlmodel import select

from app.models.person import Person
from tests.conftest import auth_headers, create_user_via_api


async def _person(client: AsyncClient, headers: dict, first: str, last: str) -> int:
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": first, "last_name": last,
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _row(body: list[dict], person_id: int) -> dict:
    return next(p for p in body if p["id"] == person_id)


async def test_a_note_beats_a_stale_updated_at(
    client: AsyncClient, admin_user, session_factory
):
    """The whole reason this is derived instead of read.

    `updated_at` only moves when somebody saves the edit mask — measured, there
    is no `onupdate` anywhere in the codebase. So it is pushed back to June by
    hand here, exactly as a real record would look after months of notes and no
    form edits, and the contact still has to read as active TODAY.
    """
    headers = auth_headers(admin_user)
    pid = await _person(client, headers, "Stale", "Stamp")

    async with session_factory() as s:
        person = (await s.exec(select(Person).where(Person.id == pid))).one()
        person.updated_at = datetime.utcnow() - timedelta(days=60)
        s.add(person)
        await s.commit()

    note = await client.post(f"/api/v1/persons/{pid}/notes", headers=headers, json={
        "content": "Called about the borehole pump quote",
    })
    assert note.status_code == 201, note.text

    body = (await client.get("/api/v1/persons", headers=headers)).json()
    row = _row(body, pid)

    assert row["last_activity_at"] is not None, (
        "the fields default to None, so an unwired list ships an empty column", row
    )
    assert row["last_activity_kind"] == "note"
    # The preview names WHAT happened and shows enough to recognise it.
    assert "borehole pump" in (row["last_activity_label"] or ""), row
    # And it is genuinely the note's time, not the row's.
    assert row["last_activity_at"] > row["updated_at"], row


async def test_a_contact_with_no_history_still_has_a_place(
    client: AsyncClient, admin_user
):
    """The fallback rule, copied from `collaboration.py:706` with its reason:
    nothing should stick to the bottom of the list for ever. The API leaves the
    activity empty and the FRONTEND falls back to `created_at` — so what has to
    hold here is that the row comes back at all, with honest nulls rather than
    an invented timestamp."""
    headers = auth_headers(admin_user)
    pid = await _person(client, headers, "Quiet", "Contact")

    row = _row((await client.get("/api/v1/persons", headers=headers)).json(), pid)
    assert row["last_activity_at"] is None
    assert row["last_activity_kind"] is None
    assert row["last_activity_label"] is None
    assert row["created_at"], "the frontend sorts on this when there is no activity"


async def test_only_notes_put_their_text_on_the_tile(
    client: AsyncClient, admin_user, tenants
):
    """the operator’s decision (2026-08-10): every source feeds the ORDER, only notes
    show their content. An invoice contributes a timestamp and a kind, never a
    number — widening that is a decision about escaping and labelling per
    source, not a boolean."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    pid = await _person(client, headers, "Invoice", "Only")

    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": pid,
        "issue_date": "2026-08-10",
        "line_items": [{"description": "Consulting", "quantity": 1, "unit_price": 500}],
    })
    assert r.status_code == 201, r.text

    row = _row((await client.get("/api/v1/persons", headers=headers)).json(), pid)
    assert row["last_activity_kind"] == "invoice", row
    assert row["last_activity_label"] is None, (
        "an invoice number is not preview text", row
    )


async def test_a_reader_without_finance_never_learns_the_invoice_exists(
    client: AsyncClient, admin_user, tenants
):
    """The expensive one. The contact list is open to anyone with
    `contacts:view`, and before FB8 it carried nothing from other modules at
    all. A restricted reader must see the contact and NOT its finance activity.
    """
    umber, _ = tenants
    headers = auth_headers(admin_user)
    pid = await _person(client, headers, "Gated", "Finance")
    r = await client.post("/api/v1/invoices", headers=headers, json={
        "recipient_person_id": pid,
        "issue_date": "2026-08-10",
        "line_items": [{"description": "Consulting", "quantity": 1, "unit_price": 500}],
    })
    assert r.status_code == 201, r.text

    limited = await create_user_via_api(
        client, headers, umber.id, "fb8-nofinance@example.com", full_access=False,
    )
    grant = await client.put(
        f"/api/v1/users/{limited['id']}/permissions", headers=headers,
        json={"role_preset": None, "modules": {"contacts": "view"},
              "tenant_ids": [umber.id]},
    )
    assert grant.status_code == 200, grant.text
    login = await client.post("/api/v1/auth/login", data={
        "username": "fb8-nofinance@example.com", "password": "TestPass123",
    })
    limited_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # The POSITIVE half first, on the SAME contact — otherwise "no invoice
    # activity" could just mean the aggregate never saw one, and the test would
    # pass against a completely broken implementation (D-B2b).
    admin_row = _row((await client.get("/api/v1/persons", headers=headers)).json(), pid)
    assert admin_row["last_activity_kind"] == "invoice", admin_row

    body = (await client.get("/api/v1/persons", headers=limited_headers)).json()
    row = _row(body, pid)
    assert row["last_activity_kind"] is None, (
        "a reader without the finance module must not learn an invoice exists", row
    )
    # …and the contact itself is still there, so the null above comes from the
    # module axis and not from the row having vanished for some other reason.
    assert row["first_name"] == "Gated"


async def test_notes_are_not_tenant_filtered(
    client: AsyncClient, admin_user, tenants
):
    """The other direction of the same rule, and the one that is easy to get
    wrong by being too careful.

    `architecture.md` records the CRM as cross-tenant ("tenant_id bleibt, ist
    aber KEIN View-Filter") and `history.py` reads notes with no tenant filter.
    Scoping the preview would hide a note that is plainly visible one click
    later in the history — and pin a rule the system does not have.
    """
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    pid = await _person(client, headers, "Cross", "Tenant")

    await client.post(f"/api/v1/persons/{pid}/notes", headers=headers, json={
        "content": "Note written while Umber was active",
    })

    # PATCH /users/me/tenant is the switch (looked up rather than guessed — the
    # first draft of this test guarded against a wrong path with an early
    # `return`, which is a test that passes by not running).
    switched = await client.patch(
        "/api/v1/users/me/tenant", headers=headers, json={"tenant_id": fern42.id},
    )
    assert switched.status_code == 200, switched.text
    try:
        row = _row((await client.get("/api/v1/persons", headers=headers)).json(), pid)
        assert row["last_activity_kind"] == "note", (
            "the CRM is cross-tenant; the active company must not hide a note", row
        )
    finally:
        # Put it back, or every later test in the session runs under Fern42.
        await client.patch(
            "/api/v1/users/me/tenant", headers=headers, json={"tenant_id": umber.id},
        )


async def test_the_preview_strips_markdown_link_syntax(
    client: AsyncClient, admin_user
):
    """Found in the browser, not by a test — which is why it is now a test.

    The notes the system writes for itself end in a markdown link, and the raw
    `[Open booking](/rentals/bookings/24)` ate forty of the ninety preview
    characters. The link TEXT survives (it is still a fact about the note); the
    URL does not, because a contact tile is not clickable markdown.
    """
    headers = auth_headers(admin_user)
    pid = await _person(client, headers, "Markdown", "Preview")
    await client.post(f"/api/v1/persons/{pid}/notes", headers=headers, json={
        "content": "Direct booking 30.07.2026 · [Open booking](/rentals/bookings/24)",
    })

    row = _row((await client.get("/api/v1/persons", headers=headers)).json(), pid)
    label = row["last_activity_label"]
    assert "Open booking" in label, label
    assert "](" not in label and "/rentals/" not in label, label
