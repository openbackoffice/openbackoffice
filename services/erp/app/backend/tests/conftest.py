"""
Test infrastructure.

Key design:
- engine is session-scoped (one connection pool for all tests)
- fixture_session is session-scoped (used only for fixture setup/teardown)
- App requests get a FRESH session per request via override_get_session
  so endpoints don't share state with fixture setup
- All async fixtures are session-scoped to share the same event loop
"""
import asyncio
import os

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession
from httpx import AsyncClient, ASGITransport

from app.main import app
from app.core.database import get_session
from app.core.permissions import MODULES
from app.core.security import hash_password, create_access_token
from app.models.tenant import Tenant
from app.models.user import User
from app.models.user_permission import UserModulePermission, UserTenantPermission

TEST_DB_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://bf2:changeme_local@postgres:5432/brightfuture_test",
)


@pytest.fixture(scope="session")
def event_loop():
    """Single event loop for the whole test session."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(autouse=True)
def kb_export_off(monkeypatch):
    """Switch the KB export off for every test (Session 19).

    `KB_EXPORT_PATH` points at a REAL bind-mount — in dev that is
    `knowledge-test-subset/raw/company/erp`, i.e. inside the knowledge base
    itself. Without this, every test that creates a contact writes a Markdown
    file there, and one suite run left ~120 fixture contacts ("Ghost Tag Ltd",
    "Crowd3 Person03") sitting in the corpus. On a machine where that variable
    points at the real KB, they would be corpus content.

    The export tests opt back in by depending on this fixture and then pointing
    the setting at their own tmp_path — autouse fixtures are set up first, so
    theirs wins.
    """
    from app.core import config
    monkeypatch.setattr(config.settings, "kb_export_path", "")


@pytest.fixture(autouse=True)
def document_intake_off(monkeypatch):
    """Switch the folder watcher off for every test (Session 25).

    Exactly the hazard above, one feature later: `DOCUMENT_INTAKE_PATH` is a
    REAL bind mount, and saving a watch folder republishes the control file
    into it. A test that created a folder would rewrite the mirror config of
    whatever machine the suite runs on — including the the production box, where that
    file drives what rclone pulls out of OneDrive.

    The intake tests opt back in by pointing the setting at their own tmp_path.
    Autouse fixtures are set up first, so theirs wins.

    ALSO: no test may sit through the on-demand mirror wait (FB1). `POST /scan`
    asks the host to run rclone and waits up to 90 seconds for it to answer —
    there is no host here, so every scanning test would pay the full timeout and
    the file would take an hour. Zero means "look once, then carry on", which is
    the honest no-host answer and leaves `mirror_refreshed` correctly False. The
    handshake itself is tested by writing the done-file directly.
    """
    from app.core import config
    from app.services import document_intake
    monkeypatch.setattr(config.settings, "document_intake_path", "")
    monkeypatch.setattr(document_intake, "REFRESH_WAIT_SECONDS", 0)


@pytest.fixture(autouse=True)
def accounting_filing_off(monkeypatch):
    """No test writes into the real filing outbox (FIN-FILE-1).

    The same hazard as the intake one above, pointed outwards: on the box
    `ACCOUNTING_OUTBOX_PATH` is the directory the host timer empties into the
    accountants' OneDrive. Every test that sends an invoice would otherwise
    queue a real upload of a test PDF into a real company's Debtors folder.
    The filing tests opt back in with their own tmp_path.
    """
    from app.core import config
    monkeypatch.setattr(config.settings, "accounting_outbox_path", "")


@pytest.fixture(autouse=True)
def ai_calls_never_leave_the_suite(monkeypatch):
    """No test may reach a real AI provider (Session 22-C).

    Fourth instance of the hazard behind `kb_export_off`, `document_intake_off`
    and `ai_usage_to_the_test_db`, and the one with the longest fuse. The
    `embedding` and `collaboration_chat` tasks are seeded pointing at the
    the production box's own Ollama (`10.0.0.6:11434`), and D141's rule that a LOCAL
    endpoint needs no key means such a config reads as fully `configured`.
    Since 22-C those tasks have callers on ordinary request paths — pinning a
    branch, drafting a mail with a large attachment — so a suite run on the LAN
    would quietly send real requests to the operator’s box, and one run off the LAN
    would sit through connection timeouts instead.

    Failing loudly is the point: a test that wants an AI call stubs `_post`
    itself (monkeypatch is undone in reverse order, so the test's own patch
    wins), and a test that does not want one now finds out immediately.

    ⚠️ **This fixture is narrower than its name suggests, and MK-4-B is where
    that mattered.** It patches ONE function, so it contains callers that go
    through `ai_client._post` and nothing else — it is not an HTTP block. The
    Brevo door needed its own fixture for exactly that reason; see
    `brevo_calls_never_leave_the_suite` below. Any future module that talks to
    the outside needs one too, or it is simply not covered.
    """
    from app.services import ai_client

    async def refuse(url, payload, headers, timeout):
        raise AssertionError(
            f"A test tried to call a real AI provider at {url}. Stub "
            "`ai_client._post` in the test, or point the task somewhere inert."
        )

    monkeypatch.setattr(ai_client, "_post", refuse)


@pytest.fixture(autouse=True)
def system_email_never_leaves_the_suite(monkeypatch):
    """No test may open a real SMTP connection (Session 23-A).

    FIFTH instance of the hazard behind `kb_export_off`, `document_intake_off`,
    `ai_usage_to_the_test_db` and `ai_calls_never_leave_the_suite`, and this one
    was already live before this session: the dev container carries real
    `SMTP_*` credentials, so `system_email.env_config().configured` is **True**
    during a suite run. Everything that routes through the system account —
    password-reset links, the 4f HR notifications, and now the weekly digest —
    was therefore free to dial out.

    ⚠️ CORRECTED 2026-08-10 (FB8). This docstring used to claim it "went
    unnoticed because the recipients are `@example.com` fixtures that a provider
    discards, so nothing ever bounced back to say so". The second half is
    measurably wrong, and the evidence was sitting in the system mailbox the
    whole time: `@example.com` publishes no MX record, so the relay answers "an
    MX or SRV record indicated no SMTP service" and returns a HARD BOUNCE. One of
    them carries the subject "Your week at a glance" — a weekly digest sent to
    `test_admin@example.com` while 23-A was being built. Nothing bounced back
    *into anyone's field of view*; the mailbox was simply never read. Keep the
    distinction: "no complaint arrived" and "no damage occurred" are different
    claims, and the second one costs sender reputation on the account the
    invoices go out on. The house rule that follows from it lives in CLAUDE.md
    (Standing Rule: mail-triggering actions go to the operator’s real address).

    ⚠️ EXTENDED IN MK-2 TEIL B. The sentence "the mail MODULE was never exposed:
    its tests have patched `mail_smtp._deliver` since Session 7" was true right
    up to the newsletter, and stopped being true in a way worth spelling out.
    The newsletter sends past BOTH functions patched below — it goes one level
    down, straight at `mail_smtp._deliver`, precisely so it does not write 92
    Sent rows and 92 CRM links. And `POST /marketing/campaigns/{id}/test` sends
    SYNCHRONOUSLY inside the request, so the most obvious test anybody would
    write — call the endpoint, look at the mail — would have opened a real SMTP
    connection with the dev container's real credentials.

    Every test's patch still wins: autouse fixtures are set up FIRST and
    monkeypatch unwinds in reverse, so a test that patches `_deliver` itself to
    inspect the built message gets its own function.

    Failing loudly rather than silently swallowing: a test that wants to inspect
    an outgoing system mail patches `send_via` itself (monkeypatch unwinds in
    reverse, so the test's own patch wins), and a test that did not mean to send
    one finds out on the spot instead of in somebody's inbox.

    ⚠️ AND THE REFUSAL HAS TO SURVIVE THE SEND LOOP'S ERROR ISOLATION. The
    newsletter job catches a failure PER RECIPIENT and writes 'failed', which
    would happily swallow this fixture's complaint 92 times over and leave a
    green test with a mute guard. `AssertionError` is therefore deliberately not
    an `Exception` the loop catches — `newsletter.send` catches `OSError` and
    `smtplib.SMTPException`, not everything.
    """
    from app.services import system_email

    def refuse(config, to_address, message):
        raise AssertionError(
            f"A test tried to send real system email to {to_address} via "
            f"{config.host}. Patch `system_email.send_via` in the test, or "
            "assert on the unconfigured path instead."
        )

    monkeypatch.setattr(system_email, "send_via", refuse)
    # `services.email` imported the name at module load, so patching the
    # definition alone would leave the old reference bound and the door open.
    from app.services import email as email_service

    monkeypatch.setattr(email_service, "send_via", refuse)

    # The newsletter's door (MK-2 Teil B). Patched on the MODULE object, which
    # is also how `services/newsletter.py` reaches it — a `from … import
    # _deliver` there would bind the original and walk straight past this.
    from app.services import mail_smtp

    def refuse_smtp(account, msg):
        raise AssertionError(
            f"A test tried to open a real SMTP connection to {account.smtp_host} "
            f"as {account.address}. Patch `mail_smtp._deliver` in the test and "
            "assert on the built EmailMessage."
        )

    monkeypatch.setattr(mail_smtp, "_deliver", refuse_smtp)


@pytest.fixture(autouse=True)
def system_email_is_fake_but_complete(monkeypatch):
    """The system mailbox is CONFIGURED for every test, with values that are
    complete and false.

    Until 2026-09-10 the suite read whatever `SMTP_*` the machine happened to
    carry, and the dev container carries the real ones. That is a dependency on
    a credential, and it broke in both directions on the same day:

    * `captured_mail` in `test_login_hardening.py` asserted
      `env_config().configured` outright, so five tests ERRORED the moment
      `SMTP_HOST` was emptied while the mail incident was being contained;
    * two digest tests went red for the same reason one layer down —
      `send_weekly_digests` reports `not_sent_no_smtp` and returns before it
      renders anything.

    Neither failure meant a defect. The suite was reporting the state of a
    `.env` file, and a suite that is red for a reason nobody can fix by writing
    code is a suite people stop reading. the operator’s call, 2026-09-10: "lieber
    schlechte tests raus, als immer rot akzeptieren" — the coupling goes, and
    the coverage stays, because the coupling was never what the tests were for.

    ⚠️ **Fake and COMPLETE, in that order.** `.invalid` is reserved by RFC 2606
    and can never resolve, so a value escaping this fixture fails to connect
    rather than reaching somebody. And nothing sends anyway: `send_via` is
    refused above, and `mail_transport` blocks the socket a second time. Three
    layers, because this one exists to make `configured` TRUE, which is exactly
    the switch the other two used to be protected by.

    A test that wants the UNCONFIGURED path patches these back to "" itself —
    autouse fixtures are set up first and monkeypatch unwinds in reverse, so the
    test's own patch wins. `test_test_send_refuses_while_unconfigured_and_
    reports_failures` already did it that way and needed no change.
    """
    from app.core import config

    monkeypatch.setattr(config.settings, "smtp_host", "smtp.bf2-suite.invalid")
    monkeypatch.setattr(config.settings, "smtp_port", 587)
    monkeypatch.setattr(config.settings, "smtp_user", "erp@bf2-suite.invalid")
    monkeypatch.setattr(config.settings, "smtp_password", "not-a-real-password")
    monkeypatch.setattr(config.settings, "smtp_from_email", "erp@bf2-suite.invalid")
    monkeypatch.setattr(config.settings, "smtp_from_name", "OpenBackoffice")
    monkeypatch.setattr(config.settings, "smtp_use_tls", True)


@pytest.fixture(autouse=True)
def mail_outbound_announcement_reset():
    """`mail_transport` says "outgoing mail is off" once per PROCESS, and a
    pytest run is one process (A1).

    Without this reset the first test that trips the guard consumes the only
    announcement, and every later test that wants to assert on it sees silence —
    a shared module-level flag doing to the suite exactly what it is designed to
    do to the log. Cheap, autouse, and it makes the log-once behaviour testable
    at all.
    """
    from app.services import mail_transport

    mail_transport._announced = False
    yield
    mail_transport._announced = False


#: The machine-id the suite runs as. Deliberately not the dev box's own
#: /etc/machine-id: a test must never depend on (or reveal) the host it runs on.
TEST_MACHINE_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def test_instance_is_armed(monkeypatch, tmp_path):
    """E5: arming exists in dev and in the suite too — the suite runs as an
    ARMED instance, on every channel.

    Without this, the suite would only pass because ARMING_ENFORCE defaults to
    false, and flipping it in SAFE-1c would turn a thousand tests red at once
    for a reason none of them is about. `tests/test_instance_arming.py` takes
    this away again wherever it tests the gate itself.
    """
    from app.core import config
    from app.core.instance import instance_hash_of
    from app.services import instance_arming

    machine_id = tmp_path / "machine-id"
    machine_id.write_text(TEST_MACHINE_ID + "\n")
    monkeypatch.setattr(config.settings, "instance_machine_id_path", str(machine_id))
    current = instance_hash_of(TEST_MACHINE_ID)
    instance_arming.set_state({
        "channels_in_use": None,
        "channels": {
            key: {"instance_hash": current, "armed_at": "2026-09-25T00:00:00+00:00",
                  "armed_by": "suite", "tested_at": "2026-09-25T00:00:00+00:00"}
            for key in instance_arming.CHANNEL_KEYS
        },
    })
    instance_arming.reset_announcements()
    yield
    instance_arming.set_state(None)
    instance_arming.reset_announcements()


@pytest.fixture
def allow_mail_outbound(monkeypatch):
    """Opt one test OUT of the outbound guard (A1).

    The guard is closed for the whole suite because `ENVIRONMENT` is
    `development` in the dev container and `MAIL_OUTBOUND_ENABLED` defaults to
    false — which is the point: a test that reaches a real socket now fails at
    the factory instead of dialling a mail server, for IMAP as well as for SMTP.
    The SMTP half already had `system_email_never_leaves_the_suite`; the IMAP
    half had nothing at all.

    A test that drives a FAKE server through the real connection path
    (`test_mail.py`'s `FakeIMAP`) has to open the gate deliberately. It still
    reaches no network: `imaplib.IMAP4_SSL` itself is replaced.
    """
    from app.core import config

    monkeypatch.setattr(config.settings, "mail_outbound_enabled", True)


@pytest.fixture(autouse=True)
def connection_settings_start_empty(monkeypatch):
    """BTCPay and the social channels begin every test loaded and empty.

    Loaded, because before the first load NOTHING is configured (CRED-UI-1) and
    the suite never runs the lifespan that loads it. Empty in both layers: a
    developer's `.env` must not decide what a test sees, and rows a test wrote
    must not reach the next one through the process cache.
    """
    from app.core import config
    from app.services import connection_settings

    for items in connection_settings.ITEMS.values():
        for item in items:
            monkeypatch.setattr(config.settings, item.env, "")
    connection_settings.set_rows({})
    yield
    connection_settings.set_rows(None)


@pytest.fixture(autouse=True)
def btcpay_calls_never_leave_the_suite(monkeypatch):
    """No test may reach the real BTCPay Server (POS-BTC-1).

    Seventh instance of the hazard the (since FERN42-WEB-1 removed) Brevo fixture named,
    and it closes TWO doors, because the dev container carries a real
    `bf2-dev` key once the operator has entered it:

    * **The settings are blanked**, by `connection_settings_start_empty` above.
      Otherwise every test that looks at the payment methods would see Bitcoin
      as configured on a developer's machine and greyed out on the box — a suite
      whose result depends on whose `.env` it ran next to.
    * **The one door is a refusal.** `btcpay._request` goes through an httpx
      client whose transport is replaced here, so even a test that configures
      the settings reaches no network unless it installs its own transport
      (monkeypatch unwinds in reverse, so the test's wins). An AssertionError,
      not an httpx error: `pos_bitcoin` catches BTCPay's errors by name and
      would otherwise record this as "BTCPay not reachable" and go green.
    """
    import httpx

    from app.services import btcpay, pos_bitcoin

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(
            f"A test tried to call the real BTCPay: {request.method} {request.url}. "
            "Install a transport with `btcpay_fake` from tests/test_pos_bitcoin.py."
        )

    monkeypatch.setattr(btcpay, "_transport", httpx.MockTransport(refuse))
    pos_bitcoin.reset_reachability()
    yield
    pos_bitcoin.reset_reachability()


@pytest.fixture(autouse=True)
def boltcard_issuers_never_reached(monkeypatch):
    """No test may resolve or call a real Bolt Card issuer (POS-BTC-2).

    The issuer is whoever made the card, so there is no one host to block.
    The door is the resolver: every call resolves its host first (to prove it
    public), and here that raises unless the test installs its own answer.
    An AssertionError, for the reason above: `boltcard` turns OSError into a
    polite "issuer could not be found" and the test would go green on it.
    """
    from app.services import boltcard, external_calendars, pos_bitcoin, public_host

    async def refuse(host: str, port: int) -> list[str]:
        raise AssertionError(
            f"A test tried to resolve a real host: {host}. Install `issuer` from "
            "tests/test_boltcard.py or `feeds` from tests/test_external_calendars.py."
        )

    monkeypatch.setattr(boltcard, "_resolve", refuse)
    monkeypatch.setattr(public_host, "_resolve", refuse)
    external_calendars.clear_cache()
    pos_bitcoin._card_in_flight.clear()
    yield
    pos_bitcoin._card_in_flight.clear()


@pytest.fixture(autouse=True)
def newsletter_throttle_off(monkeypatch):
    """No test waits out the newsletter send throttle (MK-2 Teil B).

    Same shape as `document_intake_off`'s `REFRESH_WAIT_SECONDS` line: the real
    value is 10 seconds between recipients, which is right for 92 real people
    and absurd for a test with three.

    AUTOUSE rather than per-test, and that is the whole point. A forgotten patch
    makes a test SLOW, not RED — in a suite that already runs over ten minutes
    nobody notices, right up until somebody writes a test with 92 ledger rows
    and the suite takes a quarter of an hour longer for no reason.
    """
    from app.services import newsletter

    monkeypatch.setattr(newsletter, "THROTTLE_SECONDS", 0)


@pytest.fixture(autouse=True)
def unsubscribe_throttle_reset():
    """Clear the public unsubscribe rate limiters between tests (MK-2 Teil B).

    Same reasoning as `login_throttle_reset` above, and the same trap: the
    counters are process-global and `ASGITransport` gives every test the same
    client IP, so the suite looks like one very busy visitor. T-B1 alone fires
    four requests at these two routes.

    A 429 in the middle of an unrelated test depends on the clock and does not
    reproduce, which is the least pleasant kind of failure there is.
    """
    from app.api.v1 import newsletter_public

    newsletter_public.view_limit.reset()
    newsletter_public.act_limit.reset()


@pytest.fixture(autouse=True)
def login_throttle_reset():
    """Clear the sign-in lockout counters between tests (Session 24-PRE-2).

    Same reasoning as `FixedWindowRateLimiter.reset` already documents: the
    counters are process-global and a suite fires far more attempts at one
    "address" than a human ever would. Without this, the first test that asserts
    a 401 on a wrong password leaves failures behind, and the fifth such test in
    the same run starts getting 429s from a limit meant for people.

    Cleared BEFORE the test rather than after, so a test may deliberately fill
    the bucket and leave it full.
    """
    from app.api.v1 import auth

    auth.login_throttle.reset()
    auth.forgot_password_limit.reset()
    auth.reset_password_limit.reset()


@pytest.fixture(autouse=True)
def screenshots_stay_in_tmp(monkeypatch, tmp_path):
    """No test may write into the real artefact tree (Session 23-X).

    SIXTH instance of the hazard behind `kb_export_off`, `document_intake_off`,
    `ai_usage_to_the_test_db`, `ai_calls_never_leave_the_suite` and
    `system_email_never_leaves_the_suite` — and the first one where the target
    is `/app/data` itself.

    `screenshots.SCREENSHOTS_DIR` is a real bind mount: in dev it is
    `backend/data`, on the box `~/bf2/data`, the directory the
    nightly artefact archive tars whole. Left alone, every screenshot test would
    drop a PNG in there that no row references, nothing cleans up, and the
    backup then carries forever. Redirected rather than switched off, because
    unlike the five above this feature has nothing to disable — writing the file
    IS the endpoint.
    """
    from app.services import screenshots

    monkeypatch.setattr(screenshots, "SCREENSHOTS_DIR", tmp_path / "channel-screenshots")


@pytest.fixture(autouse=True)
def content_calls_never_leave_the_suite(monkeypatch):
    """No test may reach Meta, X or WordPress (Session SO-1).

    SEVENTH instance of the hazard behind `kb_export_off`, `document_intake_off`,
    `ai_usage_to_the_test_db`, `ai_calls_never_leave_the_suite`,
    `system_email_never_leaves_the_suite` and `brevo_calls_never_leave_the_suite`.
    The reasoning of the sixth applies here word for word: there is no
    `pytest-socket`, no transport patch and no `respx` in this project, so a
    module that calls httpx directly opts out of the whole safety net.

    ⚠️ **What makes ONE patch sufficient is a property of the module under it.**
    `content_import` routes every outbound request through `_http()` for exactly
    this reason, and `content_assets.fetch` is the second and last door — it
    downloads the bytes. Both are patched. A third call site growing elsewhere
    would silently escape, which is why the module docstring states the rule
    rather than leaving it to be noticed.

    ⚠️ The stakes are higher than a read. The Meta credential this feature is
    configured with is a SYSTEM-USER token carrying `pages_manage_posts` and
    `instagram_content_publish` — there is no read-only variant of it in the
    current app. An uncontained call from the suite would be authenticated
    against the real Fern42 page with the ability to post to it.

    A test that wants an import stubs `content_import._http` itself (monkeypatch
    unwinds in reverse, so the test's own patch wins) or, more usually, calls
    `apply_records` with records it built by hand — which needs no network at all.
    """
    from app.services import content_assets, content_import

    async def refuse_http(method, url, *args, **kwargs):
        raise AssertionError(
            f"A test tried to call a real content API: {method} {url}. Stub "
            "`content_import._http` in the test, or drive `apply_records` "
            "directly with hand-built records."
        )

    async def refuse_fetch(url, *args, **kwargs):
        raise AssertionError(
            f"A test tried to download a real asset: {url}. Stub "
            "`content_assets.fetch` in the test."
        )

    monkeypatch.setattr(content_import, "_http", refuse_http)
    monkeypatch.setattr(content_assets, "fetch", refuse_fetch)

@pytest.fixture(autouse=True)
def website_calls_never_leave_the_suite(monkeypatch):
    """No test may reach the real company website, GitHub or the FTP server
    (FERN42-WEB-1). Replaces the Brevo fixture as the newest instance of the
    hazard: the dev container may hold a real GitHub token once the operator enters
    it, and a stray test would open a real pull request on the live site's
    repository.

    `services/company_website.py` has exactly two doors, `_http` (GitHub REST
    and the feed) and `_ftp` (picture upload). Both are shut here; a test that
    wants either stubs that one name itself (monkeypatch unwinds in reverse,
    so the test's own patch wins).
    """
    from app.services import company_website

    async def refuse_http(method, url, *args, **kwargs):
        raise AssertionError(
            f"A test tried to call the real company website or GitHub: {method} {url}. "
            "Stub `company_website._http` in the test."
        )

    def refuse_ftp(config, action):
        raise AssertionError(
            f"A test tried to log in to the real FTP server {config.ftp_host}. "
            "Stub `company_website._ftp` in the test."
        )

    monkeypatch.setattr(company_website, "_http", refuse_http)
    monkeypatch.setattr(company_website, "_ftp", refuse_ftp)



@pytest.fixture(autouse=True)
def content_assets_stay_in_tmp(monkeypatch, tmp_path):
    """No test may write catalogue media into the real artefact tree (SO-1).

    The second instance of the hazard behind `screenshots_stay_in_tmp`, and the
    same shape: `content_assets.CONTENT_DIR` is a real bind mount, in dev
    `backend/data`, on the box `~/bf2/data` — the directory the
    nightly artefact archive tars whole. Redirected rather than disabled,
    because writing the file IS what the service does.

    ⚠️ Videos make this sharper than it was for screenshots: the cap here is
    60 MB per file, and a leaked one rides in every nightly archive from then on.
    """
    from app.services import content_assets

    monkeypatch.setattr(content_assets, "CONTENT_DIR", tmp_path / "content")


@pytest.fixture(autouse=True)
def logos_stay_in_tmp(monkeypatch, tmp_path):
    """No test writes a logo into the real data volume (NI-2). The third
    instance of the shape above: `branding.LOGOS_DIR` is `/app/data/logos`,
    which in dev is `backend/data` and on the box the live letterheads."""
    from app.services import branding

    monkeypatch.setattr(branding, "LOGOS_DIR", tmp_path / "logos")


@pytest.fixture(autouse=True)
def meeting_audio_stays_in_tmp(monkeypatch, tmp_path):
    """No test writes meeting audio into the real data volume (MEET-1). Same
    shape as the three above, and the content is the most sensitive of them:
    recorded conversations. Also makes sure no test ever starts whisper — the
    transcriber subprocess is replaced by a refusal; a test that wants a
    transcript stubs `meeting_pipeline.run_transcriber` itself."""
    from app.services import meeting_pipeline, meeting_storage

    monkeypatch.setattr(meeting_storage, "MEETINGS_DIR", tmp_path / "meetings")

    async def refuse(job):
        raise AssertionError("A test tried to start the real whisper subprocess.")

    monkeypatch.setattr(meeting_pipeline, "run_transcriber", refuse)


@pytest_asyncio.fixture(scope="session")
async def engine():
    # NullPool: no connection is cached between operations, so every statement
    # opens its own asyncpg connection in whatever event loop is currently
    # running. Without it, the pool hands a test a connection that was opened in
    # the session-scoped fixture loop and asyncpg raises "got Future attached to
    # a different loop" — under pytest-asyncio 0.23.x the session-scoped
    # `event_loop` override governs the session FIXTURES, while each test
    # function still gets a loop of its own.
    e = create_async_engine(TEST_DB_URL, poolclass=NullPool)
    async with e.begin() as conn:
        # DROP SCHEMA rather than metadata.drop_all (changed 2026-07-25).
        # drop_all replays today's model definitions against yesterday's tables,
        # so the moment a model grows a named constraint the previous run's
        # schema does not have — `users.person_id`, declared with use_alter to
        # break the users<->persons foreign-key cycle — the very first DDL
        # statement dies on "constraint ... does not exist" and no test runs.
        # The test database is disposable by definition; dropping it wholesale
        # is both simpler and immune to that class of drift.
        await conn.exec_driver_sql("DROP SCHEMA public CASCADE")
        await conn.exec_driver_sql("CREATE SCHEMA public")
        await conn.run_sync(SQLModel.metadata.create_all)
    yield e
    await e.dispose()


@pytest_asyncio.fixture(scope="session")
async def session_factory(engine):
    return sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture(scope="session")
async def fixture_session(session_factory):
    """Dedicated session for fixture setup only — never shared with app."""
    async with session_factory() as s:
        yield s


@pytest_asyncio.fixture(autouse=True)
async def ai_usage_to_the_test_db(session_factory, monkeypatch):
    """Point the AI usage log at the TEST database (extra round after S22).

    Third instance of the same hazard as `kb_export_off` and
    `document_intake_off`, and the sharpest one. The usage log deliberately
    writes through a session of its OWN rather than the caller's — a cost fact
    has to survive the rollback of whatever failed around it, and the intake
    loop holds uncommitted state across its scan call. That session comes from
    `app.core.database.AsyncSessionLocal`, which is bound to the APPLICATION
    engine, i.e. the dev database. Without this, an AI test would leave rows in
    real usage history and the cost panel would show calls nobody made.

    Rebinding rather than switching off, because the usage rows are the subject
    of their own tests. Function-scoped so it re-applies per test; the engine it
    points at is the session-scoped test engine.
    """
    from app.core import database

    monkeypatch.setattr(database, "AsyncSessionLocal", session_factory)


@pytest_asyncio.fixture(scope="session")
async def tenants(fixture_session: AsyncSession):
    # NI-4: both carry the South African package, like the bot's two
    # companies after migration `a4c8e2f1d7b9`. The staff suite was written
    # against BCEA leave, UIF/SARS and ZA holidays; the schema comes from the
    # models, so without this every staff test would run as a company without
    # a jurisdiction and fail for a reason unrelated to what it tests. Tests of
    # the neutral case build their own company rather than change these two.
    umber = (await fixture_session.exec(
        select(Tenant).where(Tenant.name == "umber_works")
    )).first()
    if not umber:
        umber = Tenant(
            name="umber_works", display_name="Umber Works (Pty) Ltd",
            invoice_prefix="U", vat_enabled=True, invoice_due_days=30,
            jurisdiction="ZA",
        )
        fixture_session.add(umber)
        await fixture_session.commit()
        await fixture_session.refresh(umber)

    fern42 = (await fixture_session.exec(
        select(Tenant).where(Tenant.name == "fern42")
    )).first()
    if not fern42:
        fern42 = Tenant(
            name="fern42", display_name="Fern42 (Pty) Ltd",
            invoice_prefix="F", vat_enabled=False, invoice_due_days=30,
            jurisdiction="ZA",
        )
        fixture_session.add(fern42)
        await fixture_session.commit()
        await fixture_session.refresh(fern42)

    return umber, fern42


async def grant_full_access(session: AsyncSession, user: User, tenant_ids: list[int]) -> None:
    """Give a user every module at 'manage' plus the given companies.

    Session 12 turned rights into a real gate, and the two shared fixture users
    stand for the operator/a colleague/a colleague, who the migration backfills to full access.
    Without this every pre-Session-12 test would 403 — and would be testing the
    permission layer by accident instead of what it means to test.

    Tests that care about RESTRICTED users build their own (see
    test_permissions.py); this helper is the "unchanged world" baseline.
    """
    for module in MODULES:
        existing = (await session.exec(
            select(UserModulePermission).where(
                UserModulePermission.user_id == user.id,
                UserModulePermission.module == module,
            )
        )).first()
        if not existing:
            session.add(
                UserModulePermission(user_id=user.id, module=module, level="manage")
            )
    for tenant_id in tenant_ids:
        existing_tenant = (await session.exec(
            select(UserTenantPermission).where(
                UserTenantPermission.user_id == user.id,
                UserTenantPermission.tenant_id == tenant_id,
            )
        )).first()
        if not existing_tenant:
            session.add(UserTenantPermission(user_id=user.id, tenant_id=tenant_id))
    await session.commit()


@pytest_asyncio.fixture(scope="session")
async def admin_user(fixture_session: AsyncSession, tenants):
    umber, _ = tenants
    user = (await fixture_session.exec(
        select(User).where(User.email == "test_admin@example.com")
    )).first()
    if not user:
        user = User(
            email="test_admin@example.com",
            name="Test Admin",
            role="admin",
            password_hash=hash_password("testpass"),
            default_tenant_id=umber.id,
        )
        fixture_session.add(user)
        await fixture_session.commit()
        await fixture_session.refresh(user)
    fern42 = tenants[1]
    await grant_full_access(fixture_session, user, [umber.id, fern42.id])
    return user


@pytest_asyncio.fixture(scope="session")
async def fern42_user(fixture_session: AsyncSession, tenants):
    _, fern42 = tenants
    user = (await fixture_session.exec(
        select(User).where(User.email == "test_fern42@example.com")
    )).first()
    if not user:
        user = User(
            email="test_fern42@example.com",
            name="Fern42 User",
            role="user",
            password_hash=hash_password("testpass"),
            default_tenant_id=fern42.id,
        )
        fixture_session.add(user)
        await fixture_session.commit()
        await fixture_session.refresh(user)
    umber = tenants[0]
    await grant_full_access(fixture_session, user, [umber.id, fern42.id])
    return user


@pytest_asyncio.fixture
async def sending_account(session_factory, tenants):
    """A company mailbox that can actually send, for the tenant `admin_user`
    works in. Yields its KEY (MK-2 Teil B).

    **The test database ships no mail account at all** — `MailAccountConfig` is
    only ever built by hand inside `test_mail_accounts.py`. Without this fixture
    every newsletter endpoint that resolves a sender answers 422, and about a
    dozen gates go red without touching what they were written to check.

    ⚠️ One of them would go GREEN instead, which is worse: T-B4 asserts that a
    row stuck on 'sending' is never picked up again. With no resolvable account
    the job aborts the tick and leaves every row untouched — so the assertion
    passes for entirely the wrong reason.

    **It yields the key rather than letting callers write "fern42"**, because
    that string is a result of insertion ORDER: `generate_key` counts across ALL
    accounts, personal ones included, so it is `fern42` here, `fern42-2` on
    production, and something else again after the next mailbox is added.

    **FUNCTION-scoped with a teardown, and that is not tidiness.**
    `test_key_reuses_tenant_name` asserts that `generate_key` returns `fern42`
    for a company with no mailbox yet, and `fern42-2` for the second. A
    session-scoped row would sit in the table while those run and shift both
    answers by one.

    `smtp_password_enc` is REALLY encrypted. An empty one fails
    `smtp_configured` (no password), an undecryptable one fails
    `credentials_readable` — both end in the same 422, through different checks,
    and two checks whose meanings get swapped is the exact confusion
    `smtp_configured` already warns about by folding one into the other.
    """
    from app.core.secrets import encrypt_secret
    from app.models.mail_account import MailAccountConfig
    from app.services import mail_accounts as registry

    _, fern42 = tenants
    async with session_factory() as s:
        key = await registry.generate_key(
            s, scope="company", tenant=fern42, owner_user_id=None
        )
        config = MailAccountConfig(
            key=key,
            scope="company",
            tenant_id=fern42.id,
            address="newsletter@fern42.test",
            display_name="Fern42 Newsletter",
            smtp_host="smtp.fern42.test",
            smtp_port=465,
            smtp_user="newsletter@fern42.test",
            smtp_password_enc=encrypt_secret("s3cret"),
            active=True,
        )
        s.add(config)
        await s.commit()
        await s.refresh(config)
        config_id = config.id

    try:
        yield key
    finally:
        async with session_factory() as s:
            row = await s.get(MailAccountConfig, config_id)
            if row is not None:
                await s.delete(row)
                await s.commit()


@pytest_asyncio.fixture(scope="session", autouse=True)
async def _bootstrap(admin_user, fern42_user, client):
    """Force all session-scoped fixtures to init sequentially before any test runs."""
    pass


def auth_headers(user: User) -> dict:
    """Build Bearer token headers for the given user."""
    token = create_access_token(str(user.id))
    return {"Authorization": f"Bearer {token}"}


async def create_user_via_api(
    client: AsyncClient, admin_headers: dict, tenant_id: int,
    email: str, password: str = "TestPass123", role: str = "user", name: str = "Test User",
    full_access: bool = True, tenant_ids: list[int] | None = None,
) -> dict:
    """
    Create a throwaway user through the real admin API (not a direct DB insert),
    so tests that need to mutate a user (password, active status, role) never touch
    the shared session-scoped admin_user/fern42_user fixtures other test files rely on.
    """
    r = await client.post("/api/v1/users", headers=admin_headers, json={
        "email": email, "name": name, "role": role,
        "default_tenant_id": tenant_id, "password": password,
    })
    assert r.status_code == 201, r.text
    created = r.json()
    if full_access:
        # Session 12: created users start with no modules (deny by default), so
        # anything a pre-Session-12 test did with them would now 403. Granted
        # through the real endpoint rather than a DB insert, so this path is
        # exercised too.
        #
        # Both companies by default, not just the one the user was created for:
        # pre-Session-12 tests switch these throwaway users between tenants
        # freely, which is what the three real users can do.
        if tenant_ids is None:
            all_tenants = await client.get("/api/v1/tenants/basic", headers=admin_headers)
            assert all_tenants.status_code == 200, all_tenants.text
            tenant_ids = [t["id"] for t in all_tenants.json()]
        perms = await client.put(
            f"/api/v1/users/{created['id']}/permissions",
            headers=admin_headers,
            json={
                "role_preset": "full_access",
                "modules": {module: "manage" for module in MODULES},
                "tenant_ids": tenant_ids,
            },
        )
        assert perms.status_code == 200, perms.text
    return created


async def create_user_with_modules(
    client: AsyncClient, admin_headers: dict, tenant_id: int, email: str,
    modules: dict[str, str], tenant_ids: list[int] | None = None,
    role: str = "user", password: str = "TestPass123",
) -> dict:
    """A throwaway user holding EXACTLY these modules. Returns auth headers.

    The shape the 2026-09-18 permission round needs everywhere: a `role == "user"`
    account with `manage` on one module, which is what a colleague is. The two shared
    fixtures cannot stand in for it — `admin_user` passes any `admin_user` gate
    by definition, and `fern42_user` has the right role but the wrong active
    company, so a refusal there could equally be tenant isolation. Testing a
    module gate with a user who would 404 anyway proves nothing about the gate.

    Logs the user in through the real endpoint, so the returned headers carry a
    browser-session JWT rather than a token (which the module axis caps at view).
    """
    created = await create_user_via_api(
        client, admin_headers, tenant_id, email, role=role,
        password=password, full_access=False,
    )
    r = await client.put(
        f"/api/v1/users/{created['id']}/permissions",
        headers=admin_headers,
        json={
            "role_preset": None,
            "modules": modules,
            "tenant_ids": tenant_ids if tenant_ids is not None else [tenant_id],
        },
    )
    assert r.status_code == 200, r.text
    login = await client.post(
        "/api/v1/auth/login", data={"username": email, "password": password}
    )
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest_asyncio.fixture(scope="session")
async def client(session_factory):
    """
    HTTP client where each app request gets a fresh DB session.
    This prevents session-state leakage between endpoint calls and fixture setup.
    """
    async def override_get_session():
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = override_get_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()




@pytest.fixture(autouse=True)
def regional_as_instance_a():
    """Every test runs on the bot's regional values unless it sets its own
    (NI-2 b2).

    The suite was written against Africa/Johannesburg, ZAR and South African
    holidays — hundreds of assertions ("22:00 on the 27th is the 28th", "ZAR"
    on a dashboard row) encode them. The test schema comes from the models, not
    from the migrations, so no row sets them; without this every such test
    would run on the neutral fallback (UTC, EUR) and fail for a reason that has
    nothing to do with what it tests.

    Set BEFORE the test and restored after, so a test that switches the
    installation to Zurich cannot leak Zurich into the next one. The b2 tests
    that need the fallback call `regional.set_current(regional.FALLBACK)`.
    """
    from app.core import regional

    value = regional.Regional(
        time_zone="Africa/Johannesburg", currency="ZAR", locale="en-ZA",
        holiday_country="ZA", holiday_region=None,
    )
    regional.set_current(value)
    yield value
    regional.set_current(value)


@pytest.fixture(autouse=True)
def guest_site_as_instance_a(monkeypatch):
    """the bot's guest site and indemnity sender, on the ENVIRONMENT layer.

    Same reasoning as `regional_as_the bot`: GS-1 wrote its tests against these
    two values when they were code defaults. Since they became instance values
    (NI-1 follow-up, migration a9e3f5c1b7d2) the default is empty = off, and the
    test schema has no app_settings row — so without this every guest-link and
    indemnity test would run on "no guest site". A row still wins over this
    (instance_values.get), which the tests of "off" rely on.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "guest_site_base_url", "https://guest-site.example")
    monkeypatch.setattr(settings, "indemnity_sender", "website@fern42.example")


@pytest.fixture
async def indemnity_online_on(monkeypatch, session_factory):
    """GS-IND-OFF: the online indemnity as GS-1 built it (reminder, bell, link).

    Off is the default since 2026-10-10; a test of the online flow asks for this
    fixture. It sets the ENVIRONMENT fallback and removes any `indemnity_online`
    row first: the suite shares one database, and a row some earlier test left
    behind would win over the environment."""
    from sqlmodel import delete

    from app.core import config
    from app.models.app_setting import AppSetting

    async with session_factory() as s:
        await s.exec(delete(AppSetting).where(AppSetting.key == "indemnity_online"))
        await s.commit()
    monkeypatch.setattr(config.settings, "indemnity_online", "true")
