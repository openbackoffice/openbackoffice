"""
Session 18 — mailboxes as data, and the personal-mailbox boundary.

Two things are under test here and they fail in very different ways:

1. **Administration** — who may create, edit, test and remove a mailbox, and
   the guarantee that a password goes in and never comes back out.
2. **Visibility (D94)** — a personal mailbox is private to its owner. This is
   the first per-user boundary in a module that was deliberately built as a
   shared inbox (D29), so every read route is checked individually rather than
   through one representative call: the failure mode of getting it right in
   five places and wrong in the sixth is another user's private mail in a
   response body.
"""
import pytest
from httpx import AsyncClient
from sqlmodel import select

from tests.conftest import auth_headers, create_user_via_api
# Fixtures reused from the Session 7 suite: `db` is the per-test session (the
# conftest event-loop rule), `smtp_capture` stubs the single blocking SMTP
# touchpoint so nothing here can reach a real server.
from tests.test_mail import (  # noqa: F401
    db,
    farm_account,
    ingest,
    make_raw,
    patch_accounts,
    smtp_capture,
)
from app.core.config import settings
from app.core.secrets import SecretDecryptionError, decrypt_secret, encrypt_secret
from app.models.mail import Mail
from app.models.mail_account import MailAccountConfig
from app.services import mail_accounts as registry


@pytest.fixture
def admin_headers(admin_user):
    """Bearer headers for the session admin — used often enough here to be worth
    a fixture rather than the inline `auth_headers(...)` other modules use."""
    return auth_headers(admin_user)


# ── Encryption (D96) ─────────────────────────────────────────────


def test_secret_roundtrip_and_non_determinism():
    plain = "hünter2 — mit Ümlaut"
    a, b = encrypt_secret(plain), encrypt_secret(plain)
    assert decrypt_secret(a) == plain
    assert a != plain and a != b  # Fernet nonces: same input, different tokens
    assert encrypt_secret("") == "" and decrypt_secret("") == ""


def test_secret_unreadable_after_key_rotation(monkeypatch):
    """The documented price of deriving from SECRET_KEY: rotate it and stored
    passwords have to be re-entered. It must say so, not crash somewhere else."""
    stored = encrypt_secret("s3cret")
    monkeypatch.setattr(settings, "secret_key", "a-completely-different-secret-key-value")
    with pytest.raises(SecretDecryptionError):
        decrypt_secret(stored)


@pytest.mark.asyncio
async def test_unreadable_credentials_disable_the_account_but_keep_it_listed(db, tenants, monkeypatch):
    """An account whose password cannot be decrypted must not silently vanish
    (nobody would know why mail stopped) and must not be polled with an empty
    password either (which reads as an auth failure against the real server)."""
    _, fern42 = tenants
    config = MailAccountConfig(
        key="unreadable-test", scope="company", tenant_id=fern42.id,
        address="x@fern42.example", display_name="X",
        imap_host="h", imap_user="u", imap_password_enc=encrypt_secret("p"),
        smtp_host="h", smtp_user="u", smtp_password_enc=encrypt_secret("p"),
    )
    db.add(config)
    await db.commit()
    try:
        monkeypatch.setattr(settings, "secret_key", "rotated-secret-key-for-this-test-only")
        accounts = await registry.get_mail_accounts(db)
        account = next(a for a in accounts if a.key == "unreadable-test")
        assert account.credentials_readable is False
        assert account.imap_configured is False and account.smtp_configured is False
    finally:
        await db.delete(config)
        await db.commit()


# ── Registry: the database is the only source ────────────────────


@pytest.mark.asyncio
async def test_company_mailbox_key_stays_derived_from_the_tenant_name(db, tenants):
    """The key must remain `fern42`, and that is not cosmetic.

    Every mail row written since Session 7 and the IMAP high-water mark in
    `app_settings` are filed under that string. Deriving the key from the tenant
    NAME rather than a counter is what let Session 18 replace the .env mailbox
    with a row without detaching a single mail or re-baselining the poller.

    This test used to assert the shadowing itself — that a row of the same key
    hid the .env account. The cutover removed the .env source (Session 24-CUT,
    D-C) once the migration was complete, so what is left to protect is the key
    derivation that made the migration possible. Change it and a future mailbox
    edit silently orphans the history.
    """
    _, fern42 = tenants

    key = await registry.generate_key(db, scope="company", tenant=fern42, owner_user_id=None)
    assert key == "fern42", "a company mailbox must reuse the tenant-derived key"

    config = MailAccountConfig(
        key=key, scope="company", tenant_id=fern42.id,
        address="info@fern42.example", display_name="Fern42",
        imap_host="db.example.com", imap_user="info@fern42.example",
        imap_password_enc=encrypt_secret("dbpass"),
    )
    db.add(config)
    await db.commit()
    try:
        accounts = await registry.get_mail_accounts(db)
        matching = [a for a in accounts if a.key == "fern42"]
        assert len(matching) == 1
        assert matching[0].source == "db"
        assert matching[0].imap_host == "db.example.com"
        assert all(a.source == "db" for a in accounts), (
            "the database is the only source of mailboxes since D-C"
        )

        # A SECOND mailbox for the same company must not collide with the first.
        second = await registry.generate_key(
            db, scope="company", tenant=fern42, owner_user_id=None
        )
        assert second == "fern42-2"
    finally:
        await db.delete(config)
        await db.commit()


@pytest.mark.asyncio
async def test_generate_key_is_unique_and_scoped(db, tenants):
    umber, fern42 = tenants
    company_key = await registry.generate_key(db, scope="company", tenant=umber, owner_user_id=None)
    personal_key = await registry.generate_key(db, scope="personal", tenant=fern42, owner_user_id=7)
    assert company_key == "umber-works"
    assert personal_key == "u7-fern42"

    config = MailAccountConfig(
        key=company_key, scope="company", tenant_id=umber.id, address="info@umberworks.example",
    )
    db.add(config)
    await db.commit()
    try:
        second = await registry.generate_key(db, scope="company", tenant=umber, owner_user_id=None)
        assert second == "umber-works-2", "a second mailbox for one company gets a suffix"
    finally:
        await db.delete(config)
        await db.commit()


# ── Administration API ───────────────────────────────────────────


async def _create_company_mailbox(client, headers, tenant_id, address="info@umberworks.example"):
    r = await client.post("/api/v1/mail/accounts", headers=headers, json={
        "scope": "company", "tenant_id": tenant_id,
        "address": address, "display_name": "Umber Works",
        "imap_host": "imap.example.com", "imap_user": address, "imap_password": "topsecret",
        "smtp_host": "smtp.example.com", "smtp_user": address, "smtp_password": "topsecret",
    })
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.asyncio
async def test_admin_creates_company_mailbox_and_password_never_returns(
    client: AsyncClient, admin_user, tenants, db,
):
    umber, _ = tenants
    created = await _create_company_mailbox(client, auth_headers(admin_user), umber.id)
    try:
        assert created["account_key"] == "umber-works"
        assert created["scope"] == "company" and created["owner_user_id"] is None
        assert created["can_receive"] and created["can_send"]
        # The point of the whole storage design: the value is in the database,
        # encrypted, and the API answers with a boolean instead.
        assert created["imap_password_set"] is True
        assert "topsecret" not in r_text(created)

        config = (await db.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == "umber-works")
        )).first()
        assert config.imap_password_enc != "topsecret"
        assert decrypt_secret(config.imap_password_enc) == "topsecret"
    finally:
        await client.delete(
            f"/api/v1/mail/accounts/{created['config_id']}", headers=auth_headers(admin_user),
        )


def r_text(payload) -> str:
    import json
    return json.dumps(payload)


@pytest.mark.asyncio
async def test_non_admin_cannot_manage_company_mailboxes(
    client: AsyncClient, admin_user, tenants,
):
    umber, _ = tenants
    admin_headers = auth_headers(admin_user)
    plain = await create_user_via_api(
        client, admin_headers, umber.id, "s18-plain@example.com", name="Plain User",
    )
    plain_headers = {"Authorization": f"Bearer {_token(plain['id'])}"}

    r = await client.post("/api/v1/mail/accounts", headers=plain_headers, json={
        "scope": "company", "tenant_id": umber.id, "address": "sneaky@umberworks.example",
    })
    assert r.status_code == 403

    r = await client.get(
        "/api/v1/mail/accounts/manage", headers=plain_headers, params={"scope": "company"},
    )
    assert r.status_code == 403


def _token(user_id: int) -> str:
    from app.core.security import create_access_token
    return create_access_token(str(user_id))


@pytest.mark.asyncio
async def test_patch_without_password_keeps_the_stored_one(
    client: AsyncClient, admin_user, tenants, db,
):
    """The form cannot prefill a password it never receives, so a save that
    omits the field must not wipe the credential — otherwise every edit of the
    sender name would silently disconnect the mailbox."""
    umber, _ = tenants
    headers = auth_headers(admin_user)
    created = await _create_company_mailbox(client, headers, umber.id)
    try:
        r = await client.patch(
            f"/api/v1/mail/accounts/{created['config_id']}", headers=headers,
            json={"display_name": "Umber Works (Pty) Ltd"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["imap_password_set"] is True

        config = await db.get(MailAccountConfig, created["config_id"])
        await db.refresh(config)
        assert decrypt_secret(config.imap_password_enc) == "topsecret"

        # An explicit empty string DOES clear it — the other half of the rule.
        r = await client.patch(
            f"/api/v1/mail/accounts/{created['config_id']}", headers=headers,
            json={"imap_password": ""},
        )
        assert r.status_code == 200 and r.json()["imap_password_set"] is False
    finally:
        await client.delete(f"/api/v1/mail/accounts/{created['config_id']}", headers=headers)


@pytest.mark.asyncio
async def test_mailbox_cannot_be_moved_to_another_company(
    client: AsyncClient, admin_user, tenants,
):
    """`tenant_id` is absent from the patch schema on purpose: the key is
    derived from the company and stamped on every mail row. extra='forbid'
    turns the attempt into a 422 instead of a silent no-op."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    created = await _create_company_mailbox(client, headers, umber.id)
    try:
        r = await client.patch(
            f"/api/v1/mail/accounts/{created['config_id']}", headers=headers,
            json={"tenant_id": fern42.id},
        )
        assert r.status_code == 422
    finally:
        await client.delete(f"/api/v1/mail/accounts/{created['config_id']}", headers=headers)


@pytest.mark.asyncio
async def test_deleting_a_mailbox_keeps_its_mails(
    client: AsyncClient, admin_user, tenants, db,
):
    """Removing a connection is configuration, not a delete of correspondence."""
    umber, fern42 = tenants
    headers = auth_headers(admin_user)
    created = await _create_company_mailbox(client, headers, umber.id)
    mail = await ingest(db, tenants, make_raw(subject="Kept", message_id="<s18-keep@x.example>"))
    await db.commit()

    r = await client.delete(f"/api/v1/mail/accounts/{created['config_id']}", headers=headers)
    assert r.status_code == 204
    still_there = await db.get(Mail, mail.id)
    assert still_there is not None


# ── D94: personal mailboxes are private ──────────────────────────


@pytest.mark.asyncio
async def test_personal_mailbox_is_invisible_to_everyone_else(
    client: AsyncClient, admin_user, admin_headers, fern42_user, tenants, db,
):
    """The core promise of D94, checked on EVERY read path rather than one.

    admin_user holds both companies and is an admin — the strongest account in
    the system. It must still not see another user's personal mail, because the
    boundary is ownership, not the company axis or the role.
    """
    _, fern42 = tenants
    owner_headers = auth_headers(fern42_user)

    r = await client.post("/api/v1/mail/accounts", headers=owner_headers, json={
        "scope": "personal", "tenant_id": fern42.id,
        "address": "rupert@fern42.example", "display_name": "Rupert",
        "imap_host": "imap.example.com", "imap_user": "rupert@fern42.example",
        "imap_password": "x", "smtp_host": "smtp.example.com",
        "smtp_user": "rupert@fern42.example", "smtp_password": "x",
    })
    assert r.status_code == 201, r.text
    config = r.json()
    assert config["scope"] == "personal"
    assert config["owner_user_id"] == fern42_user.id

    private = await ingest(db, tenants, make_raw(
        subject="Private matter", message_id="<s18-private@x.example>",
    ))
    private.owner_user_id = fern42_user.id
    private.account_key = config["account_key"]
    db.add(private)
    shared = await ingest(db, tenants, make_raw(
        subject="Shared matter", message_id="<s18-shared@x.example>",
    ))
    await db.commit()

    try:
        # 1. Inbox listing
        r = await client.get("/api/v1/mail/inbox", headers=admin_headers, params={"limit": 200})
        subjects = [m["subject"] for m in r.json()["items"]]
        assert "Private matter" not in subjects
        assert "Shared matter" in subjects

        # 2. By-id detail — 404, not 403, so it is not an existence oracle
        assert (await client.get(f"/api/v1/mail/{private.id}", headers=admin_headers)).status_code == 404

        # 3. Thread view (a private mail must not surface through a shared thread id)
        r = await client.get(f"/api/v1/mail/threads/{private.thread_id}", headers=admin_headers)
        assert r.status_code == 404

        # 4. Mutation
        assert (await client.patch(
            f"/api/v1/mail/{private.id}", headers=admin_headers, json={"starred": True},
        )).status_code == 404

        # 5. AI context — a foreign mail must not be readable as "reference"
        assert (await client.post(
            f"/api/v1/mail/{private.id}/ai-draft", headers=admin_headers, json={},
        )).status_code in (400, 404)

        # 6. The account itself is not even listed for anyone else
        r = await client.get("/api/v1/mail/accounts", headers=admin_headers)
        assert all(a["account_key"] != config["account_key"] for a in r.json())

        # 7. Its owner sees all of it
        r = await client.get("/api/v1/mail/inbox", headers=owner_headers, params={"limit": 200})
        assert "Private matter" in [m["subject"] for m in r.json()["items"]]
        assert (await client.get(f"/api/v1/mail/{private.id}", headers=owner_headers)).status_code == 200
        r = await client.get("/api/v1/mail/accounts", headers=owner_headers)
        assert any(a["account_key"] == config["account_key"] for a in r.json())
    finally:
        await client.delete(f"/api/v1/mail/accounts/{config['config_id']}", headers=owner_headers)


@pytest.mark.asyncio
async def test_admin_cannot_edit_someone_elses_personal_mailbox(
    client: AsyncClient, admin_headers, fern42_user, tenants,
):
    """An admin manages the SHARED mailboxes. the operator’s wording was that staff get
    their credentials FROM the admin, not that the admin keeps a key to their
    private mail — so a personal mailbox reads as 'not found' for everyone but
    its owner, including someone who could grant themselves any module."""
    _, fern42 = tenants
    owner_headers = auth_headers(fern42_user)
    r = await client.post("/api/v1/mail/accounts", headers=owner_headers, json={
        "scope": "personal", "tenant_id": fern42.id, "address": "rupert2@fern42.example",
    })
    assert r.status_code == 201
    config = r.json()
    try:
        assert (await client.patch(
            f"/api/v1/mail/accounts/{config['config_id']}", headers=admin_headers,
            json={"display_name": "Hijacked"},
        )).status_code == 404
        assert (await client.delete(
            f"/api/v1/mail/accounts/{config['config_id']}", headers=admin_headers,
        )).status_code == 404
        # And it is not in the admin's manage list either.
        r = await client.get(
            "/api/v1/mail/accounts/manage", headers=admin_headers, params={"scope": "personal"},
        )
        assert r.json() == []
    finally:
        await client.delete(f"/api/v1/mail/accounts/{config['config_id']}", headers=owner_headers)


@pytest.mark.asyncio
async def test_purge_blocks_on_private_mail_instead_of_publishing_it(
    fern42_user, tenants, db,
):
    """A purge NULLs audit stamps. `mails.owner_user_id` is not a stamp — NULL
    means 'shared', so clearing it would hand a departed user's private mail to
    everyone else. It has to block."""
    from app.services.user_purge import build_purge_plan

    private = await ingest(db, tenants, make_raw(
        subject="Private on purge", message_id="<s18-purge@x.example>",
    ))
    private.owner_user_id = fern42_user.id
    db.add(private)
    await db.commit()
    try:
        plan = await build_purge_plan(fern42_user.id, db)
        assert plan.blocked
        blocker = next(b for b in plan.blockers if b["table"] == "mails")
        assert blocker["column"] == "owner_user_id"
        assert "private mail" in blocker["hint"]
        assert not any(c["table"] == "mails" and c["column"] == "owner_user_id" for c in plan.clears)
    finally:
        private.owner_user_id = None
        db.add(private)
        await db.commit()


# ── Sending: which mailbox, and whose ────────────────────────────


@pytest.mark.asyncio
async def test_cannot_send_from_someone_elses_personal_mailbox(
    client: AsyncClient, admin_user, fern42_user, tenants, smtp_capture, monkeypatch,
):
    """Naming a mailbox explicitly is the one way to reach a personal account —
    so it is also the one place the ownership check has to hold."""
    _, fern42 = tenants
    personal = farm_account(
        fern42.id, key="u99-fern42", address="someone@fern42.example",
        scope="personal", owner_user_id=fern42_user.id,
    )
    patch_accounts(monkeypatch, personal)

    r = await client.post(
        "/api/v1/mail/send", headers=auth_headers(admin_user),
        data={"to": "x@example.com", "subject": "Nope", "body_html": "<p>Nope</p>",
              "account_key": "u99-fern42"},
    )
    assert r.status_code == 403
    assert smtp_capture == [], "nothing may reach the SMTP layer on a rejected send"

    # The owner sends through it fine, and the Sent record stays private.
    r = await client.post(
        "/api/v1/mail/send", headers=auth_headers(fern42_user),
        data={"to": "x@example.com", "subject": "Mine", "body_html": "<p>Mine</p>",
              "account_key": "u99-fern42"},
    )
    assert r.status_code == 201, r.text
    assert len(smtp_capture) == 1


@pytest.mark.asyncio
async def test_send_falls_back_to_the_active_companys_shared_mailbox(
    client: AsyncClient, admin_user, tenants, smtp_capture, monkeypatch,
):
    """With several mailboxes and no explicit choice, the fallback picks the
    SHARED mailbox of the active company — never a personal one, which would
    put private correspondence into a colleague's outbox by default."""
    umber, fern42 = tenants
    shared_umber = farm_account(
        umber.id, key="umber-works", address="info@umberworks.example", tenant_name="umber_works",
    )
    personal_umber = farm_account(
        umber.id, key="u1-umber", address="tobias@umberworks.example",
        tenant_name="umber_works", scope="personal", owner_user_id=admin_user.id,
    )
    shared_farm = farm_account(fern42.id)
    patch_accounts(monkeypatch, personal_umber, shared_farm, shared_umber)

    # admin_user's active company is Umber.
    r = await client.post(
        "/api/v1/mail/send", headers=auth_headers(admin_user),
        data={"to": "x@example.com", "subject": "Fallback", "body_html": "<p>Hi</p>"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["account_key"] == "umber-works"
    assert r.json()["tenant_id"] == umber.id


@pytest.mark.asyncio
async def test_inbox_account_filter(client: AsyncClient, admin_headers, tenants, db):
    """D97's switcher. An unknown key returns nothing rather than an error —
    the visibility clause already makes a guessed key indistinguishable from an
    empty mailbox."""
    mail = await ingest(db, tenants, make_raw(
        subject="Filterable", message_id="<s18-filter@x.example>",
    ))
    await db.commit()

    r = await client.get("/api/v1/mail/inbox", headers=admin_headers, params={
        "account_key": mail.account_key, "limit": 200,
    })
    assert "Filterable" in [m["subject"] for m in r.json()["items"]]

    r = await client.get("/api/v1/mail/inbox", headers=admin_headers, params={
        "account_key": "no-such-mailbox",
    })
    assert r.status_code == 200
    assert r.json()["items"] == [] and r.json()["unread"] == 0


@pytest.mark.asyncio
async def test_reply_can_switch_mailbox(
    client: AsyncClient, admin_user, fern42_user, tenants, db, smtp_capture, monkeypatch,
):
    """D98 (the operator’s hands-on): a mail arrives on info@ and may be answered from
    a personal address, or the other way round. Two things must hold — the
    thread stays intact, and the Sent copy is filed in the mailbox it LEFT
    from, not the one that received the original. Filing it in the shared
    mailbox would put a private reply in front of the whole team."""
    umber, fern42 = tenants
    personal = farm_account(
        umber.id, key="u-priv-reply", address="me@umberworks.example",
        tenant_name="umber_works", scope="personal", owner_user_id=admin_user.id,
    )
    patch_accounts(monkeypatch, farm_account(fern42.id), personal)

    parent = await ingest(db, tenants, make_raw(
        subject="Question", from_addr="guest@example.com", message_id="<s18-switch@x.example>",
    ))
    await db.commit()

    r = await client.post(
        f"/api/v1/mail/{parent.id}/reply", headers=auth_headers(admin_user),
        data={"body_html": "<p>Answering privately</p>", "account_key": "u-priv-reply"},
    )
    assert r.status_code == 201, r.text
    sent = r.json()
    assert sent["account_key"] == "u-priv-reply"
    assert sent["from_addr"] == "me@umberworks.example"
    assert sent["thread_id"] == parent.thread_id       # conversation intact
    assert sent["in_reply_to"] == parent.message_id
    assert sent["tenant_id"] == umber.id               # filed with its own mailbox

    # And the copy is private: it belongs to the personal mailbox's owner.
    row = await db.get(Mail, sent["id"])
    await db.refresh(row)
    assert row.owner_user_id == admin_user.id
    r = await client.get(f"/api/v1/mail/{sent['id']}", headers=auth_headers(fern42_user))
    assert r.status_code == 404, "a reply sent from a personal mailbox stays private"

    # Someone else's personal mailbox is still not a valid override.
    r = await client.post(
        f"/api/v1/mail/{parent.id}/reply", headers=auth_headers(fern42_user),
        data={"body_html": "<p>Nope</p>", "account_key": "u-priv-reply"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_deleting_a_shared_mail_hides_it_for_everyone_and_trash_brings_it_back(
    client: AsyncClient, admin_user, fern42_user, tenants, db,
):
    """D99 (the operator’s question): who does a delete affect on a SHARED mailbox?

    Everyone — `soft_deleted` sits on the mail row, exactly like read/replied/
    starred, which is the shared-inbox semantics of D29 rather than an
    oversight. What WAS an oversight is that nothing listed those mails again,
    so a delete was unreachable afterwards. The trash view is the undo.
    """
    mail = await ingest(db, tenants, make_raw(
        subject="Shared and deleted", message_id="<s18-trash@x.example>",
    ))
    await db.commit()

    r = await client.patch(
        f"/api/v1/mail/{mail.id}", headers=auth_headers(admin_user),
        json={"soft_deleted": True},
    )
    assert r.status_code == 200

    # Gone from the inbox for BOTH users, not just the one who deleted it.
    for headers in (auth_headers(admin_user), auth_headers(fern42_user)):
        r = await client.get("/api/v1/mail/inbox", headers=headers, params={"limit": 200})
        assert "Shared and deleted" not in [m["subject"] for m in r.json()["items"]]

        # And visible in the trash for both, which is what makes it reversible.
        r = await client.get(
            "/api/v1/mail/inbox", headers=headers, params={"deleted": True, "limit": 200},
        )
        assert "Shared and deleted" in [m["subject"] for m in r.json()["items"]]

    # The other user can put it back.
    r = await client.patch(
        f"/api/v1/mail/{mail.id}", headers=auth_headers(fern42_user),
        json={"soft_deleted": False},
    )
    assert r.status_code == 200
    r = await client.get("/api/v1/mail/inbox", headers=auth_headers(admin_user), params={"limit": 200})
    assert "Shared and deleted" in [m["subject"] for m in r.json()["items"]]


@pytest.mark.asyncio
async def test_trash_respects_the_personal_boundary(
    client: AsyncClient, admin_headers, fern42_user, tenants, db,
):
    """The trash is a view, not a bypass: it runs the same visibility clause."""
    private = await ingest(db, tenants, make_raw(
        subject="Private deleted", message_id="<s18-trash-priv@x.example>",
    ))
    private.owner_user_id = fern42_user.id
    private.soft_deleted = True
    db.add(private)
    await db.commit()
    try:
        r = await client.get(
            "/api/v1/mail/inbox", headers=admin_headers, params={"deleted": True, "limit": 200},
        )
        assert "Private deleted" not in [m["subject"] for m in r.json()["items"]]
        r = await client.get(
            "/api/v1/mail/inbox", headers=auth_headers(fern42_user),
            params={"deleted": True, "limit": 200},
        )
        assert "Private deleted" in [m["subject"] for m in r.json()["items"]]
    finally:
        private.owner_user_id = None
        db.add(private)
        await db.commit()


# ── CRM links: detaching (D95) ───────────────────────────────────


@pytest.mark.asyncio
async def test_contact_link_can_be_detached(client: AsyncClient, admin_headers, tenants, db):
    """Auto-matching is generous by design (a domain fallback attaches a whole
    company off one address) and had no undo until this session."""
    from app.models.company import Company

    company = Company(name="Detach Test Ltd", tenant_id=tenants[1].id, primary_email="hello@detach.test")
    db.add(company)
    await db.commit()
    await db.refresh(company)

    mail = await ingest(db, tenants, make_raw(subject="Link me", message_id="<s18-link@x.example>"))
    await db.commit()

    r = await client.post(
        f"/api/v1/mail/{mail.id}/link-contact", headers=admin_headers,
        json={"company_id": company.id},
    )
    assert r.status_code == 200, r.text
    link_id = next(l["id"] for l in r.json()["contact_links"] if l["company_id"] == company.id)

    r = await client.delete(
        f"/api/v1/mail/{mail.id}/contact-links/{link_id}", headers=admin_headers,
    )
    assert r.status_code == 200
    assert all(l["id"] != link_id for l in r.json()["contact_links"])

    # A link that belongs to a different mail must not be removable through this one.
    other = await ingest(db, tenants, make_raw(subject="Other", message_id="<s18-other@x.example>"))
    await db.commit()
    r = await client.post(
        f"/api/v1/mail/{other.id}/link-contact", headers=admin_headers,
        json={"company_id": company.id},
    )
    other_link_id = next(l["id"] for l in r.json()["contact_links"] if l["company_id"] == company.id)
    r = await client.delete(
        f"/api/v1/mail/{mail.id}/contact-links/{other_link_id}", headers=admin_headers,
    )
    assert r.status_code == 404
