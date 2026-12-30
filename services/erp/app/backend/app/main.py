import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core import instance, regional
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import settings
from app.core.database import AsyncSessionLocal, init_db
from app.core.timezone import business_tz
from app.api.v1.router import api_router
from app.services import ai_keyfile, connection_settings, instance_arming, newsletter
from app.services.arming_probes import configured_channels
from app.services.content_import import run_content_pull_tick
from app.services.meeting_pipeline import run_meeting_pipeline_tick
from app.services.credential_audit import warn_about_leftover_credentials
from app.services.document_intake import scan_all_folders, scan_box_folders, scan_lock
from app.services.guest_automation import process_due_messages
from app.services.attention import run_needs_you_tick
from app.services.knowledge import knowledge_service
from app.services.mail_accounts import get_mail_accounts
from app.services.mail_imap import poll_all_accounts
from app.services.mail_transport import announce_blocked, mail_outbound_allowed
from app.services.newsletter import run_newsletter_tick
from app.services.pos_bitcoin import run_reconcile_tick as run_pos_bitcoin_reconcile_tick
from app.services.booking_bitcoin import run_reconcile_tick as run_booking_bitcoin_reconcile_tick
from app.services.invoice_bitcoin import run_reconcile_tick as run_invoice_bitcoin_reconcile_tick
from app.services import employment_end, profit_loss_sheet
from app.services.notification_digest import DIGEST_HOUR, run_weekly_digest_tick
from app.services.content_assets import CONTENT_DIR
from app.services.uploads import AVATARS_DIR, PRODUCTS_DIR
from app.services.branding import LOGOS_DIR

logging.basicConfig(level=logging.INFO)
# httpx logs every request at INFO with its full URL, query string included.
# The Graph API takes its access token as a query parameter
# (services/content_import.py), so at INFO the token lands in the log.
for _chatty in ("httpx", "httpcore"):
    logging.getLogger(_chatty).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


async def _warm_knowledge_index() -> None:
    """Pre-read the KB into memory so the first search/auto-match is fast.

    Runs in the background off the startup path (the KB mount can be slow or
    absent); failures are logged, never fatal.
    """
    try:
        count = await run_in_threadpool(knowledge_service.warm)
        logger.info("Knowledge index warmed: %d files", count)
    except Exception:  # pragma: no cover - defensive, never block the app
        logger.warning("Knowledge index warm-up failed", exc_info=True)


#: No interval job may run more often than this, whatever a variable says (A0).
MIN_INTERVAL_MINUTES = 1


def add_interval_job(
    scheduler: AsyncIOScheduler,
    func,
    *,
    minutes,
    id: str,
    **kwargs,
) -> bool:
    """Register one interval job, or don't. Returns whether it was registered.

    Every `scheduler.add_job(..., "interval", minutes=<a variable>)` in this
    file goes through here, and it exists because of a measured trap rather than
    for tidiness (`docs/mail-safety.md` A0):

        IntervalTrigger(minutes=0)  -> 0:00:01
        IntervalTrigger(minutes=-5) -> -1 day, 23:55:00

    `0` is not "off", it is ONE SECOND — the most aggressive setting available,
    reached by the value every human reads as "disabled". That is how somebody
    trying to defuse the 2026-09-10 incident would have turned twelve failed
    logins an hour into roughly three thousand six hundred. A negative value is
    worse still and does not even look wrong in a log: the next run time lands
    permanently in the past, so the job fires continuously with no visible
    one-second interval to notice.

    So: `<= 0` means the job is not registered at all, and positive values get a
    floor of one minute, because the same trap reopens at `0.1`.

    The floor is deliberately NOT applied by rounding a bad value up silently
    without a word — the log line is what turns "why is nothing polling" into a
    two-second answer.
    """
    if minutes is None or minutes <= 0:
        logger.info(
            "Scheduled job '%s' is DISABLED (interval=%s minutes). "
            "Set a positive number of minutes to switch it on.", id, minutes,
        )
        return False
    effective = max(MIN_INTERVAL_MINUTES, minutes)
    if effective != minutes:
        logger.warning(
            "Scheduled job '%s': interval %s minutes is below the %s-minute "
            "floor and was raised to it.", id, minutes, MIN_INTERVAL_MINUTES,
        )
    scheduler.add_job(
        func,
        "interval",
        minutes=effective,
        id=id,
        coalesce=True,       # missed runs collapse into one
        max_instances=1,     # a slow run never overlaps the next
        **kwargs,
    )
    return True


def register_jobs(scheduler: AsyncIOScheduler) -> None:
    """Every scheduled job of this application, in one callable.

    Pulled out of `lifespan` in MK-2 Teil B, and NOT for tidiness. `main.py:50`
    already records the hole it closes: "Tests never reach this (httpx
    ASGITransport does not run lifespan)". So the entire newsletter send path
    could be dead in production while T-B3 to T-B5 stayed green — the job that
    calls it would simply never have been registered.

    `test_b13_the_newsletter_job_is_registered` calls this against a real,
    UNSTARTED `AsyncIOScheduler` and reads `get_jobs()`. Five lines, the house
    pattern of "a shared rule moves out of its caller"
    (services/marketing.py:1-8), and it closes the same hole for the four jobs
    that were here before.

    All five are registered UNCONDITIONALLY. Session 18's reasoning holds for
    every one of them: anything gated on "does a mailbox/folder exist at boot"
    leaves a thing configured at 10am dead until the next restart. Each job
    re-reads its own preconditions and no-ops while there is nothing to do.
    """
    # Mail poll (Session 7): APScheduler inside the app process — scope-sync
    # decision over threading.Timer (fragile) and Celery (overkill for 3 users).
    add_interval_job(
        scheduler,
        instance_arming.gated_job("mail_poll", poll_all_accounts),
        minutes=settings.mail_poll_interval_minutes,
        id="mail_poll",
    )
    # Guest-communication runner (Session 9): due times are day-granular,
    # hourly is plenty; the boot run catches up after PC downtime.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("guest_automation", process_due_messages),
        minutes=settings.guest_automation_interval_minutes,
        id="guest_automation",
    )
    # RENT-MAIL-1b: booking mails read and needs-you cases mailed every ten
    # minutes, so an unknown unit reaches the inbox shortly after the mail does.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("needs_you", run_needs_you_tick),
        minutes=settings.needs_you_interval_minutes,
        id="needs_you",
    )
    # Document intake (Session 25): watch the mirrored OneDrive folders for new
    # supplier invoices. It no-ops while no folder is enabled, and the FIRST
    # pass over a new folder only records what is already there.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("document_intake", run_document_intake),
        minutes=settings.document_intake_interval_minutes,
        id="document_intake",
    )
    # BOT-BELEG-1: box folders, new files only, every minute — a slip the bot
    # just dropped is booked while the chat is still open. Same lock as above.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("document_intake_box", run_box_intake),
        minutes=settings.document_intake_box_interval_minutes,
        id="document_intake_box",
    )
    # Weekly digest (Session 23-A). Hourly tick that sends whatever is still
    # OWED rather than firing on an exact hour — this box used to be off between
    # 22:00 and 08:00, so an hour-equality check would have missed the window
    # every single week (the operator caught it in this log line). Also deliberately
    # not APScheduler's cron trigger, which fires in the container's timezone
    # (UTC).
    #
    # ⚠️ `next_run_time` added in MK-3, and it fixes a MEASURED bug rather than a
    # worry: an `interval` trigger without one fires for the first time a whole
    # interval after start, so the digest went out at 09:00 instead of 08:00 on
    # 2026-08-17.
    #
    # The boot run is harmless HERE specifically, and the reason is the shape of
    # the tick rather than good luck: it sends what is still OWED (measured
    # against an anchor and the last run) instead of firing on a clock reading.
    # A job written the other way would send a digest on every deploy.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("weekly_digest", run_weekly_digest_tick),
        minutes=60,
        id="weekly_digest",
        next_run_time=datetime.now(timezone.utc),
    )
    # Newsletter send (MK-2 Teil B). A run takes 16-25 minutes and can be cut by
    # a restart (the 04:30 reboot, a deploy), so a JOB rather than a task off the
    # request: after a restart it simply picks the remaining 'pending' rows up.
    #
    # ⚠️ `next_run_time` rather than a separate `asyncio.create_task` for the
    # boot run, and BOTH halves of that matter:
    #
    #   * An `interval` trigger with no `next_run_time` fires for the FIRST time
    #     one full interval after start. That is a measured bug, not a worry —
    #     it is why the weekly digest went out at 09:00 instead of 08:00 on
    #     2026-08-17. (Fixed for the digest in MK-3, see that job above.)
    #   * The three boot runs below hang off `app.state` and are therefore
    #     INVISIBLE to `scheduler.get_jobs()`. Stated in the job, the first run
    #     is part of the job and T-B13 can see it.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("newsletter_send", run_newsletter_tick),
        minutes=newsletter.TICK_MINUTES,
        id="newsletter_send",
        next_run_time=datetime.now(timezone.utc),
    )
    # Content catalogue pull (SO-1). Reads back what was published on Facebook,
    # Instagram, X and WordPress so the catalogue keeps up with the bot, which
    # still does the posting until SO-2 decides otherwise.
    #
    # Registered UNCONDITIONALLY like every job here, and it matters more than
    # usual: the credentials are a Handgriff for the operator that had NOT happened
    # when this was built (measured 2026-08-20 — `~/bf2/.env` carried none of
    # them). A job gated on configuration at boot would stay absent until the
    # next restart after they arrive, which is exactly the failure Session 18
    # named. This one checks itself and returns `{"skipped": "not configured"}`.
    #
    # ⚠️ `next_run_time` for the third time in this function, same measured
    # reason: an `interval` trigger without one waits a full interval before its
    # first run. The boot run is safe because the importer is idempotent by
    # construction — publications are found again through
    # `UNIQUE (channel, external_id)`, assets through `UNIQUE (tenant_id,
    # sha256)`, so a second run inside a minute writes nothing new.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("content_pull", run_content_pull_tick),
        minutes=settings.content_pull_interval_minutes,
        id="content_pull",
        next_run_time=datetime.now(timezone.utc),
    )
    # The X search (XE-1 … XE-3) had its tick here until 2026-12-16. the operator had
    # it removed: searching X for conversations to join was never worth the
    # calls it cost. Posting to X stays — it goes through `content_import`'s
    # OAuth header and has nothing to do with this job.
    # MEET-1: transcribe and write minutes, one recording at a time. The tick
    # only STARTS work in the background and returns; a 2-hour meeting runs
    # ~21 minutes past it. The boot run is the resume: after a restart no task
    # handle exists, so a recording left in `transcribing` is picked up again at
    # once instead of a minute later (meeting_pipeline docstring).
    add_interval_job(
        scheduler,
        instance_arming.gated_job("meeting_pipeline", run_meeting_pipeline_tick),
        minutes=settings.meeting_pipeline_interval_minutes,
        id="meeting_pipeline",
        next_run_time=datetime.now(timezone.utc),
    )
    # Bitcoin at the till (POS-BTC-1): moves open Bitcoin sales to settled or
    # failed from BTCPay's word. The till polls the one sale on screen; this
    # catches the rest — a guest who walked off mid-payment, a seller who
    # handed over before the confirmation, a late payment after cancel (D2).
    #
    # ⚠️ The boot run is the POINT here, not a convenience: after a restart
    # (the 04:30 reboot, a deploy) a guest who paid meanwhile must be settled
    # at once, not whenever someone next opens that sale. (Until HOST-24 the
    # box slept 23:00–08:00; this comment said so until POS-BTC-2.) Idempotent by construction —
    # `apply_snapshot` only moves forward, so a second run in a minute changes
    # nothing. Registered unconditionally; it returns "not configured" itself.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("pos_bitcoin_reconcile", run_pos_bitcoin_reconcile_tick),
        minutes=settings.btcpay_reconcile_interval_minutes,
        id="pos_bitcoin_reconcile",
        next_run_time=datetime.now(timezone.utc),
    )
    # GS-BTC: the same for invoices opened on the guest pay page (/pay/{token}).
    # Own job, same interval and boot run: a guest who paid for the stay while
    # the box was down is settled at boot, not when the page is next opened.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("booking_bitcoin_reconcile", run_booking_bitcoin_reconcile_tick),
        minutes=settings.btcpay_reconcile_interval_minutes,
        id="booking_bitcoin_reconcile",
        next_run_time=datetime.now(timezone.utc),
    )
    # INV-BTC-1: and for invoices opened from the QR on an invoice PDF. Same
    # interval and boot run; a settlement here writes the invoice's Payment row.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("invoice_bitcoin_reconcile", run_invoice_bitcoin_reconcile_tick),
        minutes=settings.btcpay_reconcile_interval_minutes,
        id="invoice_bitcoin_reconcile",
        next_run_time=datetime.now(timezone.utc),
    )
    # BOT-1b (D199): the assistant keeps an answer 30 minutes for follow-ups
    # and a trace 90 days (operator, 2026-11-25). Gated like every job (T1); a
    # fixed interval, not a setting, so nobody can type a 0.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("bot_assistant_purge", run_bot_assistant_purge),
        minutes=10,
        id="bot_assistant_purge",
        next_run_time=datetime.now(timezone.utc),
    )
    # FIN-PL-1: the profit and loss sheet in each company's accounting folder.
    # It files a year only when its content changed, so the boot run after a
    # deploy uploads nothing new. No mail, no outside call: it writes jobs for
    # the host script and returns at once while filing is off.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("profit_loss_sheets", profit_loss_sheet.run_tick),
        minutes=profit_loss_sheet.TICK_MINUTES,
        id="profit_loss_sheets",
        next_run_time=datetime.now(timezone.utc),
    )
    # END-EMP-1: a personnel record turns inactive the day after the employment
    # ends. Compares dates, so the boot run catches up on days the box was off.
    add_interval_job(
        scheduler,
        instance_arming.gated_job("employment_end", employment_end.run_tick),
        minutes=employment_end.TICK_MINUTES,
        id="employment_end",
        next_run_time=datetime.now(timezone.utc),
    )


async def run_bot_assistant_purge() -> None:
    from app.services.bot_assistant import pipeline as bot_pipeline
    from app.services.bot_assistant import voice as bot_voice

    async with AsyncSessionLocal() as session:
        blanked, dropped = await bot_pipeline.purge(session)
        # BOT-1c (D200): voice drafts nobody tapped expire here, in the same
        # job (no new scheduler entry): the same housekeeping, the same gate.
        expired = await bot_voice.expire(session)
    if blanked or dropped:
        logger.info("Assistant: %d answers forgotten, %d traces dropped", blanked, dropped)
    if expired:
        logger.info("Assistant: %d voice drafts expired, nothing saved", expired)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting OpenBackoffice backend")
    await init_db()
    asyncio.create_task(_warm_knowledge_index())

    # Session 18 changed WHEN the mail jobs run, not how: mailboxes are database
    # rows an admin creates in Company Settings, so "start the scheduler only if
    # an account exists at boot" would leave a freshly configured mailbox dead
    # until the next restart. Every job is registered unconditionally in
    # `register_jobs` and no-ops while nothing is configured — the account list
    # is re-read on every run, inside the job.
    #
    # Tests never reach this (httpx ASGITransport does not run lifespan), which
    # is exactly why the registration itself lives in a function they CAN call.
    # SAFE-1b: load the arming row BEFORE any job or boot run can fire. Until
    # this returns the cache is empty, and empty reads unarmed.
    await instance_arming.refresh()
    app.state.arming_refresh_task = asyncio.create_task(instance_arming.refresh_loop())
    # AI-1b: the cloud key file for the host's programs follows arming. First
    # sync inside the loop, after the arming cache above is loaded.
    app.state.ai_keyfile_task = asyncio.create_task(ai_keyfile.sync_loop())
    # NI-2 b: the installation's module list, same pattern. Loaded before the
    # first job so a switched-off module's boot run already skips; the loop
    # picks up a change written by another way than the API within 30 s.
    await instance.refresh_modules()
    logger.info("Modules switched on: %s", ", ".join(sorted(instance.enabled_modules())))
    # NI-2 b2: time zone, currency, locale, holidays. Same cache, same loop
    # (`modules_refresh_loop` reloads both). Before the first job: a boot run
    # of the digest or the guest automation must already see the right zone.
    await regional.refresh()
    _reg = regional.current()
    logger.info(
        "Regional settings: %s, %s, %s, holidays %s",
        _reg.time_zone, _reg.currency, _reg.locale,
        "/".join(x for x in (_reg.holiday_country, _reg.holiday_region) if x) or "off",
    )
    # CRED-UI-1: BTCPay and the social channels, same loop. Until this returns
    # neither is configured, so it has to come before the boot reconcile.
    await connection_settings.refresh()
    app.state.modules_refresh_task = asyncio.create_task(instance.modules_refresh_loop())

    scheduler = AsyncIOScheduler()
    scheduler.start()
    register_jobs(scheduler)
    registered = {job.id for job in scheduler.get_jobs()}

    # A1: one line at boot when this stack may not talk to a mail server, and
    # then silence. Everything below still registers and still runs — the jobs
    # no-op on their own — so a mailbox configured at 10am is not dead until the
    # next restart, which is Session 18's rule and it still holds.
    if not mail_outbound_allowed():
        announce_blocked("the backend started with outgoing mail off")

    # A2: a non-production stack says out loud what production credentials it is
    # still sitting on, every boot, with the command that removes them. It does
    # not delete anything — see services/credential_audit.py for why, and for
    # why `password_hash` is deliberately not counted.
    if not settings.is_production:
        async with AsyncSessionLocal() as session:
            await warn_about_leftover_credentials(session)

    # SAFE-1b: one line per configured, unarmed channel at boot, so the deploy
    # check "WOULD BLOCK for every channel" is measurable even for a channel
    # that is not used for days.
    try:
        async with AsyncSessionLocal() as session:
            instance_arming.announce_startup(await configured_channels(session))
    except Exception:  # pragma: no cover - a status line must never stop the boot
        logger.warning("Arming status at startup could not be computed", exc_info=True)

    async with AsyncSessionLocal() as session:
        accounts = await get_mail_accounts(session)
    imap_accounts = [a for a in accounts if a.imap_configured]
    smtp_accounts = [a for a in accounts if a.smtp_configured]
    if "mail_poll" not in registered:
        logger.info(
            "Mail poll is OFF (MAIL_POLL_INTERVAL_MINUTES=%s) — no boot poll, "
            "no scheduled poll.", settings.mail_poll_interval_minutes,
        )
    elif imap_accounts:
        # First poll right after boot (baseline on first ever contact), off the
        # startup path so a slow IMAP server can't delay app readiness. Keep a
        # reference — asyncio only holds weak refs and could GC a bare task.
        app.state.initial_mail_poll_task = asyncio.create_task(_initial_mail_poll())
        logger.info(
            "Mail poll scheduled every %d min for: %s",
            settings.mail_poll_interval_minutes,
            ", ".join(a.key for a in imap_accounts),
        )
    else:
        logger.info(
            "Mail poll scheduled every %d min — no mailbox configured yet, "
            "the job idles until one is added in Settings",
            settings.mail_poll_interval_minutes,
        )
    # The three boot runs below stay HERE rather than moving into
    # `register_jobs`: they need `app.state` to hold a reference (asyncio keeps
    # only weak ones) and the account query above. That is also why they cannot
    # satisfy T-B13 — a bare task never appears in `scheduler.get_jobs()`, which
    # is precisely why the newsletter's first run is a `next_run_time` instead.
    if smtp_accounts and "guest_automation" in registered:
        app.state.initial_guest_automation_task = asyncio.create_task(
            _initial_guest_automation()
        )
    if "guest_automation" not in registered:
        logger.info(
            "Guest automation is OFF (GUEST_AUTOMATION_INTERVAL_MINUTES=%s)",
            settings.guest_automation_interval_minutes,
        )
    else:
        logger.info(
            "Guest automation scheduled every %d min%s",
            settings.guest_automation_interval_minutes,
            "" if smtp_accounts else " — idle until a mailbox can send",
        )

    if "needs_you" not in registered:
        logger.info(
            "Needs-you alerts are OFF (NEEDS_YOU_INTERVAL_MINUTES=%s); the bell still shows the cases",
            settings.needs_you_interval_minutes,
        )
    else:
        logger.info(
            "Needs-you alerts scheduled every %d min (booking mails read, one mail per case)",
            settings.needs_you_interval_minutes,
        )

    if "document_intake" not in registered:
        logger.info(
            "Document intake is OFF (DOCUMENT_INTAKE_INTERVAL_MINUTES=%s)",
            settings.document_intake_interval_minutes,
        )
    elif settings.document_intake_path:
        app.state.initial_document_intake_task = asyncio.create_task(
            instance_arming.gated_job("document_intake", run_document_intake)()
        )
        logger.info(
            "Document intake scheduled every %d min, mirror at %s",
            settings.document_intake_interval_minutes,
            settings.document_intake_path,
        )
    else:
        logger.info(
            "Document intake scheduled every %d min — no mirror directory set "
            "(DOCUMENT_INTAKE_PATH), the job idles",
            settings.document_intake_interval_minutes,
        )

    logger.info(
        "Weekly digest tick scheduled hourly — sends from Monday %02d:00 %s onwards, "
        "catching up if the machine was down",
        DIGEST_HOUR,
        business_tz().key,
    )
    logger.info(
        "Newsletter send tick scheduled every %d min, first run now",
        newsletter.TICK_MINUTES,
    )

    yield
    scheduler.shutdown(wait=False)
    logger.info("Shutdown")


async def run_document_intake() -> None:
    """Scheduled pass. Takes the same lock as the manual endpoint so a slow scan
    and a button press can never walk the same folder at once."""
    if scan_lock.locked():
        logger.info("Document intake already running, skipping this tick")
        return
    async with scan_lock:
        try:
            totals = await scan_all_folders()
        except Exception:  # pragma: no cover - defensive, never kill the scheduler
            logger.warning("Document intake run failed", exc_info=True)
            return
    if totals.get("created") or totals.get("failed") or totals.get("baseline"):
        logger.info("Document intake: %s", totals)


async def run_box_intake() -> None:
    """The minute pass over box folders. Skips quietly while the regular pass
    holds the lock; it reads the same folders a moment later anyway."""
    if scan_lock.locked():
        return
    async with scan_lock:
        try:
            totals = await scan_box_folders()
        except Exception:  # pragma: no cover - defensive, never kill the scheduler
            logger.warning("Box intake run failed", exc_info=True)
            return
    if totals.get("created") or totals.get("failed"):
        logger.info("Box intake: %s", totals)


async def _initial_mail_poll() -> None:
    try:
        await instance_arming.gated_job("mail_poll", poll_all_accounts)()
    except Exception:  # pragma: no cover - defensive, never crash startup
        logger.warning("Initial mail poll failed", exc_info=True)


async def _initial_guest_automation() -> None:
    try:
        await instance_arming.gated_job("guest_automation", process_due_messages)()
    except Exception:  # pragma: no cover - defensive, never crash startup
        logger.warning("Initial guest automation run failed", exc_info=True)


# SEC-A-12: no interactive docs and no schema in production. Today the schema is
# unreachable on the box anyway, but only by accident — the Caddy matcher is
# `path /api/* /media/* /health`, so `/docs` falls into the SPA catch-all and
# returns index.html. That is a coincidence of routing, not a decision, and it
# stops being true the moment somebody adds a path to that line. `openapi.json`
# is 515 KB describing 267 paths; it is the map, and after step C it would be a
# map anyone can fetch.
_DOCS_ENABLED = not settings.is_production

app = FastAPI(
    title="OpenBackoffice",
    description="Self-hosted ERP/CRM",
    version="2.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)


# ── Security headers (SEC-A-06) ──────────────────────────────────────────────
# Caddy sets these too, and that is the layer that matters for the SPA. This
# middleware exists because the backend is NOT only reached through Caddy: the
# dev stack talks to uvicorn directly, and any future path that reverse-proxies
# `/api` from somewhere else would otherwise inherit nothing. Setting them in
# both places costs one dict and removes an assumption.
#
# `nosniff` is the one that pairs with SEC-A-10: uploaded avatars are served
# from this origin, their declared Content-Type is trusted rather than derived,
# and this header is the explicit promise that a browser will not go looking for
# a better guess.
#
# No CSP here — it belongs on the document response, which Caddy serves. Putting
# a second, different CSP on API JSON would only invite the two to drift.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


@app.exception_handler(instance_arming.InstanceNotArmed)
async def instance_not_armed(request, exc: instance_arming.InstanceNotArmed):
    """SAFE-1b, enforce mode: a request that reached an unarmed channel gets a
    409 in plain words instead of the generic 500. Only reachable with
    ARMING_ENFORCE=true — in observe mode nothing raises."""
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=409, content={"detail": instance_arming.message(exc.channel)})


# Added FIRST, so it is the innermost of the three: a 413 still passes through
# the security headers and CORS below, and a browser can read it.
app.add_middleware(BodyLimitMiddleware)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router, prefix="/api/v1")

# Public static mounts — deliberately narrow, not the whole /app tree:
# - avatars: user-uploaded, low-sensitivity
# - products: POS product photos (Session 16), a bottle of beer on a grid tile
# - logos: tenant and installation logos (NI-2, uploaded into the data volume).
#   Public by fact: every one is printed on an invoice, and a newsletter
#   recipient's mail client has to be able to fetch the mail fassung.
# - content: catalogue images and videos (Session SO-1). Public not by analogy
#   but by fact — every one of them was already published to Instagram, Facebook,
#   X or a public WordPress media library, and 32 were reachable unauthenticated
#   at tenant-b.example before this mount existed, because Instagram REQUIRES
#   publicly fetchable image URLs. Serving a copy here widens nothing.
# Invoice PDFs under /app/data/invoices stay unmounted — those go through the
# authenticated /invoices/{id}/pdf endpoint instead, and staff photos likewise:
# a personnel file is class 4, so it never gets a public URL (staff_documents.py).
AVATARS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/avatars", StaticFiles(directory=str(AVATARS_DIR)), name="avatars")
PRODUCTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/products", StaticFiles(directory=str(PRODUCTS_DIR)), name="products")
CONTENT_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/content", StaticFiles(directory=str(CONTENT_DIR)), name="content")
LOGOS_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media/logos", StaticFiles(directory=str(LOGOS_DIR)), name="logos")
# NI-2 b: no `/media/static` mount any more. The image carries no logo, so the
# directory does not exist (git keeps no empty folders), and StaticFiles on a
# missing directory refuses to start — or, with check_dir=False, answers 500 on
# first use. Without the mount an old stored path is a plain 404.


@app.get("/health")
async def health():
    # No version field (SEC-E-08, measured in the internet-facing answer on
    # 2026-08-10). This endpoint is unauthenticated and reachable from outside
    # through the tunnel, and it used to answer {"status":"ok","version":"2.0.0"}.
    # The version of a self-built application tells an attacker nothing about
    # known CVEs — but it does say which deploy a box is on, and that is free
    # reconnaissance for no operational gain: nothing reads this field. The app
    # version still lives on the FastAPI object above, where the OpenAPI schema
    # uses it, and that schema is off in production (SEC-A-12).
    #
    # `status` stays exactly as it was: two host checks assert on it — the
    # external tunnel probe greps the BODY for '"ok"' and deploy.sh treats this
    # endpoint as its go/no-go gate (both in deploy/).
    return {"status": "ok"}
