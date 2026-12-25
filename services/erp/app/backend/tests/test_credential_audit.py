"""A non-production stack must say what production credentials it is holding (A2).

`docs/mail-safety.md` R2 wants sanitising to be "part of the restore script, not
of the developer's discipline". There was no restore script — the dump behind the
2026-09-09/10 incident was loaded by hand — so the removal lives in
`scripts/sanitize-nonprod-db.sh`, and a script somebody has to remember IS the
discipline R2 refuses to rely on. This check is the half that does not need
remembering.

What it must get right, and what these tests pin down:

* it counts things that can be USED against a live service, not everything that
  looks secret;
* it says nothing at all when the database is clean, because a warning that
  appears every boot is a warning people stop reading;
* it never deletes and never raises, because a stack that wipes its own database
  or refuses to boot over an audit is a guardrail that gets switched off.
"""
import pytest
from sqlmodel import select

from app.models.mail_account import MailAccountConfig
from app.services import credential_audit


# ── The message ─────────────────────────────────────────────────────────────


def test_a_clean_database_says_nothing():
    """Silence is the whole point of the clean case. A line every boot on a
    stack that has nothing to fix trains people to skip the line on the stack
    that does."""
    assert credential_audit.describe_leftover_credentials({
        "mailbox passwords": 0,
        "encrypted app settings": 0,
        "AI provider keys": 0,
        "service tokens": 0,
        "TOTP secrets": 0,
        "calendar addresses": 0,
    }) is None


def test_the_message_names_what_is_there_and_how_to_remove_it():
    """A warning that says "credentials found" and stops is a warning that costs
    somebody twenty minutes of grep. It has to carry the command."""
    message = credential_audit.describe_leftover_credentials({
        "mailbox passwords": 2,
        "encrypted app settings": 0,
        "AI provider keys": 1,
        "service tokens": 0,
        "TOTP secrets": 0,
        "calendar addresses": 0,
    })
    assert message is not None
    assert "2 mailbox passwords" in message
    assert "1 AI provider keys" in message
    assert credential_audit.SANITIZE_COMMAND in message
    # The zero rows must not be listed — "0 TOTP secrets" is noise that makes
    # the two real numbers harder to find.
    assert "0 " not in message
    assert "TOTP" not in message


def test_the_message_explains_that_nothing_is_being_used_yet():
    """Without this the reader's first conclusion is "we are leaking mail right
    now", which is wrong and sends them down the wrong path. A1 is holding; this
    is about what one flag would arm."""
    message = credential_audit.describe_leftover_credentials({"mailbox passwords": 1})
    assert "MAIL_OUTBOUND_ENABLED" in message


# ── The query ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_count_reports_every_key_including_the_zeros(session_factory):
    """A caller that only ever receives non-zero keys cannot tell "clean" from
    "this check stopped looking at that table"."""
    async with session_factory() as session:
        counts = await credential_audit.stored_credential_counts(session)

    assert set(counts) == {
        "mailbox passwords",
        "encrypted app settings",
        "AI provider keys",
        "service tokens",
        "TOTP secrets",
        "calendar addresses",
    }
    assert all(isinstance(v, int) for v in counts.values())


@pytest.mark.asyncio
async def test_a_stored_mailbox_password_is_counted(session_factory, sending_account):
    """`sending_account` is a real row with a really encrypted password — the
    same shape a production dump brings along."""
    async with session_factory() as session:
        counts = await credential_audit.stored_credential_counts(session)
    assert counts["mailbox passwords"] >= 1

    message = credential_audit.describe_leftover_credentials(counts)
    assert message is not None and "mailbox password" in message


@pytest.mark.asyncio
async def test_a_mailbox_without_a_password_is_not_counted(session_factory, tenants):
    """The state `scripts/sanitize-nonprod-db.sh` leaves behind must read as
    clean, or the boot warning cries wolf on a stack that was just cleaned.

    Empty string rather than NULL, because both columns are NOT NULL — the SQL
    sketched in the document would have aborted the transaction.
    """
    from app.services import mail_accounts as registry

    _, fern42 = tenants
    async with session_factory() as session:
        key = await registry.generate_key(
            session, scope="company", tenant=fern42, owner_user_id=None
        )
        session.add(MailAccountConfig(
            key=key, scope="company", tenant_id=fern42.id,
            address="sanitised@fern42.test", display_name="Sanitised",
            imap_password_enc="", smtp_password_enc="",
            active=False, disabled_reason="sanitized_nonprod",
        ))
        await session.commit()
        before = await credential_audit.stored_credential_counts(session)

    try:
        assert before["mailbox passwords"] == 0
    finally:
        async with session_factory() as session:
            row = (await session.exec(
                select(MailAccountConfig).where(MailAccountConfig.key == key)
            )).first()
            if row is not None:
                await session.delete(row)
                await session.commit()


@pytest.mark.asyncio
async def test_the_boot_check_never_raises(session_factory, monkeypatch):
    """A stack that refuses to start because an audit query failed is a worse
    outcome than the thing being audited."""
    async def explode(_session):
        raise RuntimeError("the audit query is broken")

    monkeypatch.setattr(credential_audit, "stored_credential_counts", explode)
    async with session_factory() as session:
        assert await credential_audit.warn_about_leftover_credentials(session) is None


@pytest.mark.asyncio
async def test_the_boot_check_deletes_nothing(session_factory, sending_account):
    """It counts and complains. Wiping a database as a side effect of starting
    an application is the kind of surprise that gets a guardrail switched off —
    and the removal is a deliberate, separate command for that reason."""
    async with session_factory() as session:
        message = await credential_audit.warn_about_leftover_credentials(session)
    assert message is not None

    async with session_factory() as session:
        row = (await session.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
    assert row is not None
    assert row.smtp_password_enc != "", "the audit must not have removed anything"
