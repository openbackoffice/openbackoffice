"""Regression tests for docs/mail-safety.md — A0, A1, A3, A4.

These nail down rules that were written down on 2026-09-10 after a local dev
stack polled the production mailboxes with stale credentials, produced ten
failed logins an hour and got the whole line's IP blocked at domains.co.za for
several days. Every rule below has a failure it is holding shut.

Section 5 of the document sketches three tests against an API that does not
exist in this codebase (`configure_mail_poll`, `scheduler.job_names()`,
`get_smtp_connection`). They are written here against the real functions
instead, asserting the same three guarantees — a test that passes against an
invented seam proves nothing about the code that ships.
"""
from datetime import datetime, timedelta

import imaplib
import smtplib

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlmodel import select

from app.core import config
from app.models.mail_account import MailAccountConfig
from app.services import mail_health, mail_transport
from app.services.mail_transport import MailOutboundDisabled


# ── A0: an interval of zero means OFF, not "as fast as possible" ─────────────


@pytest.mark.parametrize("value", [0, -1, -5, 0.1, 0.9])
def test_zero_or_negative_interval_disables_or_floors_the_job(value):
    """The measured trap, both halves of it.

    APScheduler in this container answers:

        IntervalTrigger(minutes=0)  -> 0:00:01
        IntervalTrigger(minutes=-5) -> -1 day, 23:55:00

    So the value every human reads as "off" was the most aggressive setting
    available, and a negative one is worse still — a next run time permanently
    in the past, i.e. a continuous loop with no suspicious interval in the log
    to notice. That is what somebody DEFUSING the incident would have typed.
    """
    scheduler = AsyncIOScheduler()
    from app.main import MIN_INTERVAL_MINUTES, add_interval_job

    registered = add_interval_job(
        scheduler, lambda: None, minutes=value, id="probe"
    )

    if value <= 0:
        assert registered is False
        assert scheduler.get_job("probe") is None
        assert [j.id for j in scheduler.get_jobs()] == []
    else:
        # 0.1 and 0.9 are positive, so the job exists — but never faster than
        # the floor. Without it the same one-second trap reopens on a typo.
        assert registered is True
        job = scheduler.get_job("probe")
        assert job is not None
        assert job.trigger.interval == timedelta(minutes=MIN_INTERVAL_MINUTES)


def test_a_positive_interval_is_honoured_unchanged():
    """The floor must not quietly rewrite a sane value — a guard that also
    changes correct configuration is a second bug waiting to be found."""
    from app.main import add_interval_job

    scheduler = AsyncIOScheduler()
    assert add_interval_job(scheduler, lambda: None, minutes=5, id="probe") is True
    assert scheduler.get_job("probe").trigger.interval == timedelta(minutes=5)


def test_mail_poll_is_not_registered_when_the_interval_is_zero(monkeypatch):
    """The concrete case from the incident, through the real `register_jobs`.

    `MAIL_POLL_INTERVAL_MINUTES=0` was reached for by somebody trying to stop a
    mailbox from being polled. It has to mean stopped.
    """
    from app.main import register_jobs

    monkeypatch.setattr(config.settings, "mail_poll_interval_minutes", 0)
    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)

    ids = {j.id for j in scheduler.get_jobs()}
    assert "mail_poll" not in ids
    # The other jobs are untouched — one variable switches off one job.
    assert "weekly_digest" in ids
    assert "newsletter_send" in ids


def test_needs_you_is_not_registered_when_the_interval_is_zero(monkeypatch):
    """RENT-MAIL-1b: the alert job follows A0 like every other — 0 is off,
    and the default is the ten minutes it was built for."""
    from app.main import register_jobs

    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)
    job = scheduler.get_job("needs_you")
    assert job is not None and job.trigger.interval == timedelta(minutes=10)

    monkeypatch.setattr(config.settings, "needs_you_interval_minutes", 0)
    scheduler = AsyncIOScheduler()
    register_jobs(scheduler)
    ids = {j.id for j in scheduler.get_jobs()}
    assert "needs_you" not in ids and "guest_automation" in ids


def test_every_interval_job_goes_through_the_guard():
    """A0 is a PATTERN, not a fix to one line (the document says so, and the
    seven jobs prove it). A future job added with a bare
    `scheduler.add_job(..., "interval", minutes=<variable>)` would reopen the
    trap silently, so the source is read here rather than the scheduler.
    """
    import inspect

    from app import main

    source = inspect.getsource(main.register_jobs)
    assert 'scheduler.add_job(' not in source, (
        "register_jobs must add interval jobs through add_interval_job(), "
        "which is what enforces the zero/negative/floor rule (A0)."
    )
    scheduler = AsyncIOScheduler()
    main.register_jobs(scheduler)
    # Eight since POS-BTC-1 (the Bitcoin reconcile), nine since GS-BTC (the
    # booking Bitcoin reconcile, through add_interval_job like the rest), ten
    # since XE-1 (`x_engage`, interval from X_ENGAGE_INTERVAL_MINUTES). A new
    # job moves this number on purpose, which is the moment to check it went
    # through the guard. Eleven since RENT-MAIL-1b (`needs_you`, interval from
    # NEEDS_YOU_INTERVAL_MINUTES).
    # MEET-1 added `meeting_pipeline`, the twelfth. INV-BTC-1 the thirteenth,
    # `invoice_bitcoin_reconcile`, through add_interval_job like its twin.
    # BOT-BELEG-1 the fourteenth, `document_intake_box` (box folders every
    # minute, DOCUMENT_INTAKE_BOX_INTERVAL_MINUTES, `<= 0` off).
    # FERN42-WEB-1 took one away: `brevo_pull` is gone with Brevo, so thirteen.
    # BOT-1b the fourteenth, `bot_assistant_purge` (fixed 10 minutes, no setting).
    # 2026-12-16 took one away again: `x_engage` went with the X search, so
    # thirteen.
    # FIN-PL-1 the fourteenth, `profit_loss_sheets` (fixed 30 minutes, no
    # setting, sends nothing: it queues the year's sheet for the host script).
    # END-EMP-1 the fifteenth, `employment_end` (fixed 60 minutes, no setting,
    # sends nothing: it sets ended personnel records to inactive).
    assert len(scheduler.get_jobs()) == 15


# ── A1: no outbound connection outside production without an opt-in ──────────


def test_no_outbound_mail_in_development(monkeypatch):
    """Section 5's first test, against the real connection factory.

    Both protocols, because the incident used both: IMAP for the poll that
    tripped the login threshold, SMTP for the `535`s from `erp@`.
    """
    monkeypatch.setattr(config.settings, "environment", "development")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", False)

    with pytest.raises(MailOutboundDisabled):
        with mail_transport.imap_connection("mail.example.test", 993, timeout=5):
            pass  # pragma: no cover - the guard raises before the body
    with pytest.raises(MailOutboundDisabled):
        with mail_transport.smtp_connection("smtp.example.test", 465, timeout=5):
            pass  # pragma: no cover


def test_staging_is_not_production_for_this_purpose(monkeypatch):
    """`ENVIRONMENT=staging` is a non-production stack and gets no free pass.

    Worth its own test because "not development" is the tempting way to write
    the check, and it would let every future environment name through.
    """
    monkeypatch.setattr(config.settings, "environment", "staging")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", False)
    assert mail_transport.mail_outbound_allowed() is False


def test_production_may_always_send(monkeypatch):
    """The box exists to send mail. It must not need a second variable set
    correctly to do its job — that is one more thing that can be wrong on the
    only machine where being wrong is expensive."""
    monkeypatch.setattr(config.settings, "environment", "production")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", False)
    assert mail_transport.mail_outbound_allowed() is True


def test_the_opt_in_actually_opens_the_gate(monkeypatch):
    """Otherwise the guard is not a switch but a wall, and the next person
    testing a real send would reach for something worse."""
    monkeypatch.setattr(config.settings, "environment", "development")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", True)
    assert mail_transport.mail_outbound_allowed() is True


def test_the_refusal_survives_the_newsletter_send_loop():
    """`MailOutboundDisabled` must not be catchable as an SMTP or OS error.

    `newsletter.send` catches `(smtplib.SMTPException, OSError)` per recipient
    and writes 'failed'. An exception from that family would turn one refusal
    into 92 tidy failure rows and a green run — the same trap the suite's
    `AssertionError` refusals were shaped around.
    """
    assert not issubclass(MailOutboundDisabled, OSError)
    assert not issubclass(MailOutboundDisabled, smtplib.SMTPException)
    assert issubclass(MailOutboundDisabled, RuntimeError)


def test_the_block_is_announced_once_not_per_attempt(monkeypatch, caplog):
    """A poll every five minutes and an hourly digest would otherwise make the
    log the second problem. The document asks for one INFO line at start and
    silence afterwards."""
    monkeypatch.setattr(config.settings, "environment", "development")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", False)
    mail_transport._announced = False

    with caplog.at_level("INFO", logger="app.services.mail_transport"):
        for _ in range(5):
            with pytest.raises(MailOutboundDisabled):
                with mail_transport.smtp_connection("smtp.test", 587, timeout=5):
                    pass  # pragma: no cover

    lines = [r for r in caplog.records if "Outgoing mail is disabled" in r.message]
    assert len(lines) == 1


@pytest.mark.asyncio
async def test_the_poll_makes_no_connection_when_outbound_is_off(monkeypatch):
    """The whole point, in one assertion: with the gate shut the poll does not
    reach `imaplib` at all — it does not even resolve the account list."""
    from app.services import mail_imap

    monkeypatch.setattr(config.settings, "environment", "development")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", False)

    def explode(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("the poll opened an IMAP connection")

    monkeypatch.setattr(mail_transport.imaplib, "IMAP4_SSL", explode)
    assert await mail_imap.poll_all_accounts() == []


# ── A3: an auth error is permanent, a network error is transient ─────────────


@pytest.mark.parametrize(
    "exc,expected",
    [
        (smtplib.SMTPAuthenticationError(535, b"authentication failed"), mail_health.AUTH),
        (smtplib.SMTPResponseException(535, b"Incorrect authentication data"), mail_health.AUTH),
        (smtplib.SMTPResponseException(454, b"temporary auth failure"), mail_health.NETWORK),
        (smtplib.SMTPResponseException(451, b"greylisted, try later"), mail_health.NETWORK),
        (imaplib.IMAP4.error("AUTHENTICATIONFAILED Invalid credentials"), mail_health.AUTH),
        (imaplib.IMAP4.error("LOGIN failed"), mail_health.AUTH),
        (imaplib.IMAP4.error("SELECT INBOX failed: NO"), mail_health.NETWORK),
        (TimeoutError("timed out"), mail_health.NETWORK),
        (ConnectionRefusedError("refused"), mail_health.NETWORK),
        (OSError("Name or service not known"), mail_health.NETWORK),
        (RuntimeError("something else entirely"), mail_health.NETWORK),
    ],
)
def test_auth_and_network_errors_are_told_apart(exc, expected):
    """The classification the whole circuit breaker rests on.

    `535` is the code the incident produced. An unknown error counts as
    NETWORK on purpose: wrong in that direction delays a poll, wrong in the
    other direction disables a working mailbox on the third odd exception.
    """
    assert mail_health.classify_mail_error(exc) == expected


def test_the_backoff_climbs_and_then_stops_climbing():
    """5 -> 10 -> 20 -> 40 -> 60, then 60 forever. A line that is down for a
    day must not push the next attempt into next week."""
    steps = [mail_health.backoff_for(n).total_seconds() / 60 for n in range(1, 8)]
    assert steps == [5, 10, 20, 40, 60, 60, 60]


@pytest.mark.asyncio
async def test_auth_failure_disables_account_after_three_tries(
    session_factory, sending_account
):
    """Section 5's second test. Three `535`s and the mailbox is switched off.

    Not one: a provider under load can refuse a valid login once. Not ten: ten
    failed logins an hour is exactly the csf/lfd threshold that blocked the IP.
    """
    exc = smtplib.SMTPAuthenticationError(535, b"Incorrect authentication data")

    for attempt in (1, 2):
        async with session_factory() as s:
            assert await mail_health.record_failure(s, sending_account, exc) == "auth"
        async with session_factory() as s:
            row = (await s.exec(
                select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
            )).first()
            assert row.consecutive_auth_failures == attempt
            assert row.active is True, "two strikes must not be enough"

    async with session_factory() as s:
        await mail_health.record_failure(s, sending_account, exc)
    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
        assert row.active is False
        assert row.disabled_reason == "auth_failed"
        assert "535" in (row.last_error or "")
        assert row.last_error_at is not None
        # No retry window: this is not something that gets better by waiting.
        assert row.retry_after is None


@pytest.mark.asyncio
async def test_network_failures_back_off_and_never_disable(
    session_factory, sending_account
):
    """The other half of R3, and the half that protects the user rather than
    the provider: a flaky line must not cost anybody their mailbox."""
    async with session_factory() as s:
        assert await mail_health.record_failure(
            s, sending_account, TimeoutError("timed out")
        ) == "network"

    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
        assert row.active is True
        assert row.disabled_reason is None
        assert row.consecutive_auth_failures == 0
        assert row.consecutive_network_failures == 1
        assert row.retry_after is not None
        assert row.retry_after > datetime.utcnow()

    # Ten in a row: still active, still only backing off.
    for _ in range(9):
        async with session_factory() as s:
            await mail_health.record_failure(s, sending_account, TimeoutError("t"))
    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
        assert row.active is True
        assert row.consecutive_network_failures == 10


@pytest.mark.asyncio
async def test_one_success_clears_the_counters(session_factory, sending_account):
    """Two failures on Monday and one on Friday are not three in a row. Without
    a reset the breaker eventually trips on any account that has ever hiccuped.
    """
    exc = smtplib.SMTPAuthenticationError(535, b"nope")
    async with session_factory() as s:
        await mail_health.record_failure(s, sending_account, exc)
    async with session_factory() as s:
        await mail_health.record_failure(s, sending_account, TimeoutError("t"))
    async with session_factory() as s:
        await mail_health.record_success(s, sending_account)

    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
        assert row.consecutive_auth_failures == 0
        assert row.consecutive_network_failures == 0
        assert row.retry_after is None
        assert row.last_error is None
        assert row.active is True


@pytest.mark.asyncio
async def test_a_disabled_account_is_not_polled_again(session_factory, sending_account):
    """The consequence that matters. `get_mail_accounts` returns active rows
    only, so a disabled mailbox disappears from the poll entirely — no further
    login attempt without a person reactivating it."""
    from app.services.mail_accounts import get_mail_accounts

    exc = smtplib.SMTPAuthenticationError(535, b"nope")
    for _ in range(3):
        async with session_factory() as s:
            await mail_health.record_failure(s, sending_account, exc)

    async with session_factory() as s:
        keys = {a.key for a in await get_mail_accounts(s)}
    assert sending_account not in keys


@pytest.mark.asyncio
async def test_an_account_inside_its_backoff_window_is_skipped(
    session_factory, sending_account
):
    """`skip_reason` is what the poll loop asks. A window in the future means
    skip; a window in the past means try again."""
    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()

        row.retry_after = datetime.utcnow() + timedelta(minutes=20)
        assert mail_health.skip_reason(row) is not None

        row.retry_after = datetime.utcnow() - timedelta(minutes=1)
        assert mail_health.skip_reason(row) is None

        row.active = False
        row.disabled_reason = "auth_failed"
        assert mail_health.skip_reason(row) == "auth_failed"


# ── A4: an unreadable credential disables, it never dials ────────────────────


@pytest.mark.asyncio
async def test_unreadable_credentials_disable_the_account(
    session_factory, sending_account, monkeypatch
):
    """A4, with the correction the document needs.

    `docs/mail-safety.md` §1 says the wrong app key decrypted the password "to
    garbage" and that garbage went out as a password. It cannot: Fernet is
    authenticated, so `decrypt_secret` RAISES, `credentials_readable` goes
    false and the account already failed `imap_configured`. What was missing is
    that the condition is permanent — the plaintext is unrecoverable — so the
    mailbox belongs in a state the settings screen can explain rather than in a
    loop that rediscovers it every five minutes.
    """
    from app.core.secrets import SecretDecryptionError
    from app.services import mail_accounts

    def unreadable(_ciphertext):
        raise SecretDecryptionError("SECRET_KEY changed")

    monkeypatch.setattr(mail_accounts, "decrypt_secret", unreadable)

    async with session_factory() as s:
        account = next(
            a for a in await mail_accounts.get_mail_accounts(s)
            if a.key == sending_account
        )
    assert account.credentials_readable is False
    assert account.smtp_configured is False
    assert account.imap_configured is False

    async with session_factory() as s:
        await mail_health.disable_for_unreadable_credentials(s, sending_account)

    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
        assert row.active is False
        assert row.disabled_reason == "decryption_failed"
        assert "re-enter" in (row.last_error or "").lower()


@pytest.mark.asyncio
async def test_the_poll_disables_unreadable_accounts_without_connecting(
    session_factory, sending_account, monkeypatch, allow_mail_outbound
):
    """End to end through `poll_all_accounts`, with the gate deliberately OPEN
    so the assertion is about A4 and not about A1 quietly covering for it."""
    from app.core.secrets import SecretDecryptionError
    from app.services import mail_accounts, mail_imap

    def unreadable(_ciphertext):
        raise SecretDecryptionError("SECRET_KEY changed")

    monkeypatch.setattr(mail_accounts, "decrypt_secret", unreadable)

    def explode(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("a connection was attempted with unreadable credentials")

    monkeypatch.setattr(mail_transport.imaplib, "IMAP4_SSL", explode)

    results = await mail_imap.poll_all_accounts()

    assert any(
        r.get("account") == sending_account and r.get("error") == "credentials unreadable"
        for r in results
    ), results
    async with session_factory() as s:
        row = (await s.exec(
            select(MailAccountConfig).where(MailAccountConfig.key == sending_account)
        )).first()
        assert row.active is False
        assert row.disabled_reason == "decryption_failed"


# ── A3 for the system mailbox (erp@), which has no row to count on ───────────


def test_the_system_mailbox_stops_after_three_auth_failures(monkeypatch):
    """The `535` half of the incident: hourly, from `erp@umberworks.example`, out
    of a developer notebook's `.env`. The breaker is process-local because this
    configuration is `app_settings` rows plus environment, not a table."""
    from app.services import system_email

    monkeypatch.setattr(config.settings, "environment", "development")
    monkeypatch.setattr(config.settings, "mail_outbound_enabled", True)

    cfg = system_email.SystemEmailConfig(
        host="smtp.test", port=587, user="erp@test", password="wrong",
        from_email="erp@test", from_name="ERP", use_tls=True,
    )
    breaker = system_email._AuthBreaker()
    exc = smtplib.SMTPAuthenticationError(535, b"Incorrect authentication data")

    for _ in range(3):
        breaker.check(cfg)  # still allowed
        breaker.record_auth_failure(cfg, exc)

    with pytest.raises(system_email.SystemEmailAuthBlocked):
        breaker.check(cfg)


def test_correcting_the_password_clears_the_system_breaker():
    """Keyed on the credentials, so the act of fixing the cause IS the reset.
    A breaker that needs a separate manual clear is one that stays tripped."""
    from app.services import system_email

    breaker = system_email._AuthBreaker()
    wrong = system_email.SystemEmailConfig(
        host="smtp.test", port=587, user="erp@test", password="wrong",
        from_email="erp@test", from_name="ERP", use_tls=True,
    )
    exc = smtplib.SMTPAuthenticationError(535, b"nope")
    for _ in range(3):
        breaker.record_auth_failure(wrong, exc)
    with pytest.raises(system_email.SystemEmailAuthBlocked):
        breaker.check(wrong)

    fixed = system_email.SystemEmailConfig(
        host="smtp.test", port=587, user="erp@test", password="correct",
        from_email="erp@test", from_name="ERP", use_tls=True,
    )
    breaker.check(fixed)  # must not raise
