"""FB10 Teil 2b — what a deleted employee leaves behind (IMP6), plus the
per-user auto-logout setting (IMP8).

`delete_employee` already cleared twelve child tables. It missed exactly the two
things with no foreign key to make it fail loudly: the onboarding auto-tasks
(`Task.contact_id` is deliberately NOT an FK) and the "Employee" tag on the CRM
person. the operator found it by deleting a test employee and keeping its tasks.
"""
import pytest
from httpx import AsyncClient
from sqlmodel import select

import pytest_asyncio

from tests.conftest import auth_headers
from tests.test_staff import _create_employee
from app.models.person import Person
from app.models.tag import ContactTag, Tag
from app.models.task import Task
from app.models.user import User


@pytest_asyncio.fixture
async def db(session_factory):
    """A session in the TEST's own event loop — the session-scoped
    `fixture_session` belongs to the bootstrap loop, and asyncpg futures cannot
    be awaited across loops (the pattern test_mail.py established)."""
    async with session_factory() as s:
        yield s


@pytest.mark.asyncio
async def test_delete_clears_open_auto_tasks_but_keeps_the_person(
    client: AsyncClient, admin_user: User, db
):
    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Cleanup", last_name="Probe", hire_date="2026-01-15"
    )
    eid = emp["id"]

    # The staff record creates its own CRM person and its onboarding tasks.
    full = (await client.get(f"/api/v1/staff/employees/{eid}", headers=headers)).json()
    person_id = full["crm_person_id"]
    assert person_id is not None

    before = (await db.exec(
        select(Task).where(Task.contact_id == person_id, Task.contact_type == "person")
    )).all()
    assert before, "the employee should have produced onboarding tasks"
    # Every one of them carries the marker the delete path looks for.
    assert all(t.module == "staff" for t in before)

    r = await client.delete(f"/api/v1/staff/employees/{eid}", headers=headers)
    assert r.status_code == 204

    db.expire_all()
    after = (await db.exec(
        select(Task).where(Task.contact_id == person_id, Task.contact_type == "person")
    )).all()
    assert after == []

    # The CONTACT stays. the operator’s call: a contact is worth keeping whether or not
    # the person is on the payroll, and deleting one would take notes,
    # relationships and mail links with it.
    person = await db.get(Person, person_id)
    assert person is not None


@pytest.mark.asyncio
async def test_delete_removes_the_employee_tag_only_from_this_contact(
    client: AsyncClient, admin_user: User, db
):
    """The tag is a claim about the present. The tag ROW is global and other
    people wear it, so only the link goes."""
    headers = auth_headers(admin_user)
    keeper = await _create_employee(
        client, headers, first_name="Still", last_name="Employed", hire_date="2026-02-01"
    )
    leaver = await _create_employee(
        client, headers, first_name="About", last_name="Toleave", hire_date="2026-02-01"
    )
    keeper_person = (await client.get(
        f"/api/v1/staff/employees/{keeper['id']}", headers=headers
    )).json()["crm_person_id"]
    leaver_person = (await client.get(
        f"/api/v1/staff/employees/{leaver['id']}", headers=headers
    )).json()["crm_person_id"]

    tag = (await db.exec(select(Tag).where(Tag.name == "Employee"))).first()
    assert tag is not None
    # A plain int, not the ORM object: `expire_all()` below would send an
    # attribute read back to the database mid-assertion.
    tag_id = tag.id

    async def tagged(person_id: int) -> bool:
        row = (await db.exec(
            select(ContactTag).where(
                ContactTag.tag_id == tag_id,
                ContactTag.target_type == "person",
                ContactTag.target_id == person_id,
            )
        )).first()
        return row is not None

    assert await tagged(leaver_person)
    assert await tagged(keeper_person)

    assert (await client.delete(
        f"/api/v1/staff/employees/{leaver['id']}", headers=headers
    )).status_code == 204

    db.expire_all()
    assert not await tagged(leaver_person)
    assert await tagged(keeper_person)             # untouched
    assert (await db.get(Tag, tag_id)) is not None  # the tag itself survives


@pytest.mark.asyncio
async def test_completed_auto_tasks_are_history_and_stay(
    client: AsyncClient, admin_user: User, db
):
    """Somebody did the thing. Deleting the record of it would rewrite what
    happened, so only OPEN tasks are cleared."""
    from datetime import datetime

    headers = auth_headers(admin_user)
    emp = await _create_employee(
        client, headers, first_name="Halfway", last_name="Done", hire_date="2026-03-01"
    )
    person_id = (await client.get(
        f"/api/v1/staff/employees/{emp['id']}", headers=headers
    )).json()["crm_person_id"]

    tasks = (await db.exec(
        select(Task).where(Task.contact_id == person_id, Task.contact_type == "person")
    )).all()
    assert len(tasks) >= 2
    done = tasks[0]
    done.completed_at = datetime.utcnow()
    db.add(done)
    await db.commit()

    assert (await client.delete(
        f"/api/v1/staff/employees/{emp['id']}", headers=headers
    )).status_code == 204

    db.expire_all()
    left = (await db.exec(
        select(Task).where(Task.contact_id == person_id, Task.contact_type == "person")
    )).all()
    assert [t.id for t in left] == [done.id]


# ── IMP8: the auto-logout setting ────────────────────────────────

@pytest.mark.asyncio
async def test_auto_logout_defaults_to_off_and_round_trips(
    client: AsyncClient, admin_user: User
):
    headers = auth_headers(admin_user)
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["auto_logout_minutes"] is None, "off is the default — no account gains a timeout"

    r = await client.patch(
        "/api/v1/users/me/appearance", headers=headers, json={"auto_logout_minutes": 30}
    )
    assert r.status_code == 200, r.text
    assert r.json()["auto_logout_minutes"] == 30
    # Both stations of UserOut have to carry it, or the setting exists and the
    # client never hears about it.
    assert (await client.get("/api/v1/auth/me", headers=headers)).json()["auto_logout_minutes"] == 30

    # 0 is "off" on the wire and NULL in the column: null already means "this
    # request does not touch the field" in this payload.
    r = await client.patch(
        "/api/v1/users/me/appearance", headers=headers, json={"auto_logout_minutes": 0}
    )
    assert r.status_code == 200
    assert r.json()["auto_logout_minutes"] is None


@pytest.mark.asyncio
async def test_auto_logout_rejects_values_the_timer_cannot_honour(
    client: AsyncClient, admin_user: User
):
    """The tick runs once a minute, so anything under 15 would promise a
    precision it does not have."""
    headers = auth_headers(admin_user)
    for bad in (5, 7, 45, -1):
        r = await client.patch(
            "/api/v1/users/me/appearance", headers=headers, json={"auto_logout_minutes": bad}
        )
        assert r.status_code == 422, f"{bad} should be refused"
