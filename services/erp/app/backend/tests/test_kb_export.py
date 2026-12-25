"""
ERP -> Knowledge-Base export tests (Session 19, D100/D101/D104).

Two things matter here and they pull in opposite directions:

  * Everything maintained in the ERP is company knowledge and belongs in the KB
    ("damit die firmenübergreifende themensuche wirklich kraftvoll ist").
  * Three classes must never be in there: class-4 staff data, mails from
    PERSONAL mailboxes (D94) and tasks marked private.

The exclusions get a test each, because the corpus is read by every KB-holder
and by the bot's compile run — a leak here is not a UI bug.
"""
from datetime import datetime

import pytest
from sqlmodel import select

from app.models.mail import Mail
from app.models.mail_contact_link import MailContactLink
from app.services import kb_export


@pytest.fixture
def export_dir(kb_export_off, monkeypatch, tmp_path):
    """Point the export at a tmp folder for this test.

    Depends on the autouse `kb_export_off` explicitly so the ordering is stated
    rather than assumed: that fixture turns the export off for the whole suite
    (it writes into a real bind-mount), and this one turns it back on somewhere
    harmless.
    """
    from app.core import config
    target = tmp_path / "erp"
    target.mkdir()
    monkeypatch.setattr(config.settings, "kb_export_path", str(target))
    return target


@pytest.fixture
def export_off(kb_export_off):
    """Explicit name for tests that assert the export does nothing."""
    return None


def _read_only_file(export_dir, prefix: str) -> str:
    files = list(export_dir.glob(f"{prefix}*.md"))
    assert len(files) == 1, f"expected exactly one {prefix}* file, got {files}"
    return files[0].read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_disabled_by_default_writes_nothing(client, admin_user, export_off, tmp_path):
    """An export target has to be chosen on purpose (D105)."""
    from tests.conftest import auth_headers
    r = await client.post("/api/v1/persons", headers=auth_headers(admin_user), json={
        "first_name": "NoExport", "last_name": "Person",
    })
    assert r.status_code == 201
    assert kb_export.is_enabled() is False
    assert list(tmp_path.glob("**/*.md")) == []


@pytest.mark.asyncio
async def test_contact_and_note_reach_the_knowledge_base(client, admin_user, export_dir):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    created = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Dennis", "last_name": "Sampson",
        "primary_email": "dennis@sampson.example", "phone": "+27 21 555 0188",
    })
    person_id = created.json()["id"]

    note = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Lunch discussed, wants a workshop in September.",
        "follow_up_date": "2026-09-01",
    })
    assert note.status_code == 201

    text = _read_only_file(export_dir, f"erp-person-{person_id}-")
    assert text.startswith("# Dennis Sampson")
    assert "dennis@sampson.example" in text
    assert "Lunch discussed" in text
    assert "## Open follow-ups" in text
    assert "2026-09-01" in text
    assert "Test Admin" in text  # the note's author
    assert "## Sources" in text


@pytest.mark.asyncio
async def test_private_task_is_not_exported(client, admin_user, export_dir):
    """D104: tasks marked private stay out of the shared corpus."""
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    person_id = (await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Private", "last_name": "Task",
    })).json()["id"]

    await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Company-visible follow-up",
        "contact_id": person_id, "contact_type": "person",
        "visibility": "company",
    })
    await client.post("/api/v1/tasks", headers=headers, json={
        "title": "Secret negotiation position",
        "contact_id": person_id, "contact_type": "person",
        "visibility": "private",
    })
    # Tasks do not trigger the export themselves; the next contact save picks
    # them up. Force one by touching the contact.
    await client.put(f"/api/v1/persons/{person_id}", headers=headers, json={"phone": "123"})

    text = _read_only_file(export_dir, f"erp-person-{person_id}-")
    assert "Company-visible follow-up" in text
    assert "Secret negotiation" not in text


@pytest.mark.asyncio
async def test_personal_mailbox_mail_is_not_exported(
    client, admin_user, session_factory, tenants, export_dir
):
    """D94 holds: a personal mailbox stays private, including in the KB."""
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    umber, _fern42 = tenants
    person_id = (await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Mail", "last_name": "Subject",
    })).json()["id"]

    async with session_factory() as s:
        shared = Mail(
            tenant_id=umber.id, account_key="umber_works", thread_id="t-shared",
            subject="Quote for October", from_addr="guest@example.com",
            received_at=datetime(2026, 7, 20), body_text="Please send the quote.",
            owner_user_id=None,  # shared company mailbox
        )
        private = Mail(
            tenant_id=umber.id, account_key="tobias_personal", thread_id="t-private",
            subject="Personal arrangement", from_addr="friend@example.com",
            received_at=datetime(2026, 7, 21), body_text="Between us only.",
            owner_user_id=admin_user.id,  # personal mailbox
        )
        s.add(shared)
        s.add(private)
        await s.commit()
        await s.refresh(shared)
        await s.refresh(private)
        s.add(MailContactLink(mail_id=shared.id, person_id=person_id, match_type="manual"))
        s.add(MailContactLink(mail_id=private.id, person_id=person_id, match_type="manual"))
        await s.commit()

    await client.put(f"/api/v1/persons/{person_id}", headers=headers, json={"phone": "1"})

    text = _read_only_file(export_dir, f"erp-person-{person_id}-")
    assert "Quote for October" in text
    assert "Please send the quote." in text
    assert "Personal arrangement" not in text
    assert "Between us only." not in text


@pytest.mark.asyncio
async def test_relationship_is_a_wikilink_between_exported_files(
    client, admin_user, export_dir
):
    """The cross-references the operator asked for, in the corpus' own [[syntax]]."""
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    company_id = (await client.post("/api/v1/companies", headers=headers, json={
        "name": "Sampson Holdings",
    })).json()["id"]
    person_id = (await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Linked", "last_name": "Director",
    })).json()["id"]
    rel = await client.post(f"/api/v1/persons/{person_id}/relationships", headers=headers, json={
        "company_id": company_id, "role": "Director",
    })
    assert rel.status_code == 201

    await client.put(f"/api/v1/persons/{person_id}", headers=headers, json={"phone": "1"})
    text = _read_only_file(export_dir, f"erp-person-{person_id}-")
    assert f"[[erp-company-{company_id}-sampson-holdings]]" in text
    assert "## Relationships" in text


@pytest.mark.asyncio
async def test_rename_replaces_the_file_and_delete_removes_it(
    client, admin_user, export_dir
):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    person_id = (await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Jane", "last_name": "Before",
    })).json()["id"]
    assert (export_dir / f"erp-person-{person_id}-jane-before.md").exists()

    await client.put(f"/api/v1/persons/{person_id}", headers=headers,
                     json={"last_name": "After"})
    assert not (export_dir / f"erp-person-{person_id}-jane-before.md").exists()
    assert (export_dir / f"erp-person-{person_id}-jane-after.md").exists()

    r = await client.delete(f"/api/v1/persons/{person_id}", headers=headers)
    assert r.status_code == 204
    assert list(export_dir.glob(f"erp-person-{person_id}-*.md")) == []


@pytest.mark.asyncio
async def test_deleting_a_note_rewrites_the_file(client, admin_user, export_dir):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    person_id = (await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Note", "last_name": "Removal",
    })).json()["id"]
    note_id = (await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Temporary observation",
    })).json()["id"]
    assert "Temporary observation" in _read_only_file(export_dir, f"erp-person-{person_id}-")

    r = await client.delete(f"/api/v1/persons/{person_id}/notes/{note_id}", headers=headers)
    assert r.status_code == 204
    assert "Temporary observation" not in _read_only_file(export_dir, f"erp-person-{person_id}-")


@pytest.mark.asyncio
async def test_export_run_writes_readme_and_catalog(client, admin_user, export_dir):
    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/kb/export/run", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert body["written"] > 0

    readme = (export_dir / "README.md").read_text(encoding="utf-8")
    assert "Machine-written export" in readme
    assert "personal mailboxes" in readme  # the exclusions are stated in the corpus
    catalog = (export_dir / "_catalog.md").read_text(encoding="utf-8")
    assert catalog.startswith("# Knowledge topics")


@pytest.mark.asyncio
async def test_export_run_prunes_orphans(client, admin_user, export_dir):
    from tests.conftest import auth_headers
    stale = export_dir / "erp-person-999999-ghost.md"
    stale.write_text("# Ghost\n", encoding="utf-8")
    r = await client.post("/api/v1/kb/export/run", headers=auth_headers(admin_user))
    assert r.status_code == 200
    assert r.json()["removed"] >= 1
    assert not stale.exists()


@pytest.mark.asyncio
async def test_export_status_endpoint(client, admin_user, export_dir):
    from tests.conftest import auth_headers
    r = await client.get("/api/v1/kb/export/status", headers=auth_headers(admin_user))
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True
    assert body["writable"] is True


@pytest.mark.asyncio
async def test_export_failure_never_breaks_the_save(client, admin_user, monkeypatch, tmp_path):
    """A missing mount costs a stale document, never a lost note."""
    from app.core import config
    monkeypatch.setattr(config.settings, "kb_export_path", str(tmp_path / "does-not-exist"))

    def boom(*_args, **_kwargs):
        raise OSError("read-only file system")

    monkeypatch.setattr(kb_export, "_write", boom)

    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/persons", headers=headers, json={
        "first_name": "Survives", "last_name": "BrokenMount",
    })
    assert r.status_code == 201
    person_id = r.json()["id"]
    note = await client.post(f"/api/v1/persons/{person_id}/notes", headers=headers, json={
        "content": "Saved even though the KB write failed.",
    })
    assert note.status_code == 201

    # And the note really is in the database, not just accepted.
    history = await client.get(f"/api/v1/persons/{person_id}/history", headers=headers)
    assert any("KB write failed" in e["content"] for e in history.json()["entries"])


@pytest.mark.asyncio
async def test_exported_file_is_indexed_by_the_knowledge_service(
    client, admin_user, monkeypatch, tmp_path
):
    """The round trip that justifies writing INTO raw/company/: what the ERP
    exports is immediately searchable in the ERP itself."""
    from app.core import config
    kb_root = tmp_path / "kb"
    export_target = kb_root / "raw" / "company" / "erp"
    export_target.mkdir(parents=True)
    monkeypatch.setattr(config.settings, "knowledge_base_path", str(kb_root))
    monkeypatch.setattr(config.settings, "kb_export_path", str(export_target))

    from tests.conftest import auth_headers
    headers = auth_headers(admin_user)
    r = await client.post("/api/v1/companies", headers=headers, json={
        "name": "Roundtrip Trading", "primary_email": "hello@roundtrip.example",
    })
    assert r.status_code == 201

    found = await client.get("/api/v1/kb/search", headers=headers,
                             params={"q": "Roundtrip"})
    assert found.status_code == 200
    hits = found.json()
    assert any(h["path"].startswith("raw/company/erp/erp-company-") for h in hits)
    assert all(h["topic"] == "ERP Records" for h in hits)
