"""Instance arming: outward action only where THIS machine was armed (SAFE-1b).

R6 in `docs/mail-safety.md` §7. A database restored somewhere else does not
bring its arming with it, because arming is stored as "armed for machine X"
and the other box is not machine X (`app/core/instance.py`).

    outbound_allowed(channel) = env_gate(channel) AND armed(channel)

`env_gate` is what existed before: A1's `mail_outbound_allowed()` for mail,
nothing for the HTTP channels (they never had one). This module adds the
second half and changes neither the first nor R1–R5.

── Where the state lives ────────────────────────────────────────────────────

One `app_settings` row, key `instance_arming`, JSON:

    {"channels_in_use": null | ["mail", ...],
     "channels": {"mail": {"instance_hash": "…", "armed_at": "…",
                           "armed_by": "…", "tested_at": "…"}, …}}

`channels_in_use: null` means all of them (seven until POS-BTC-1 added
`btcpay`). A list is the E2 addition: a freshly
set-up instance does not have to run every channel. CHOOSING that list is the
blueprint strand's job; here it is only the data shape and its effect (a
channel outside the list can never read armed).

There is deliberately NO migration that writes this row. M2 in SAFE-1a was
rejected for exactly that reason: a migration that arms "the current machine"
would arm any old dump restored on a foreign box with new code.

── Why a cache ──────────────────────────────────────────────────────────────

`mail_transport._guard` is synchronous and runs in a worker thread; it cannot
query the database. The row is loaded into process memory at startup, reloaded
after every arm/disarm through the API, and every 30 seconds by a background
loop so `deploy/bf2-arm.sh --disarm` (which writes with psql) takes effect
without a restart. One process only: `--workers` is forbidden in
docker-compose.prod.yml for other reasons already.

Before the first load the cache is EMPTY, and empty reads unarmed.

── Two modes (M4) ───────────────────────────────────────────────────────────

`ARMING_ENFORCE=false` (SAFE-1b): an unarmed channel logs
`WOULD BLOCK <channel> — <context>` once per channel and process and the call
goes through. `ARMING_ENFORCE=true` (SAFE-1c): it is refused — jobs return
`{"skipped": "instance not armed"}`, requests get 409.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Iterator, Optional

from fastapi import HTTPException

from app.core.config import settings
from app.core.instance import current_instance_hash, module_enabled

logger = logging.getLogger(__name__)

SETTING_KEY = "instance_arming"
REFRESH_SECONDS = 30


@dataclass(frozen=True)
class Channel:
    key: str
    label: str
    description: str


#: The channels (E2; the eighth, `btcpay`, since POS-BTC-1; the ninth,
#: `boltcard`, since POS-BTC-2). Order is the
#: order the settings screen shows.
CHANNELS: tuple[Channel, ...] = (
    Channel("mail", "Mail", "IMAP poll and every SMTP send: company mailboxes, system mail, guest automation, digest, newsletter"),
    Channel("ai_cloud", "AI (cloud)", "Paid AI providers — every call that leaves the LAN"),
    Channel("ai_local", "AI (local)", "Local AI endpoints such as Ollama"),
    Channel("social", "Social", "Facebook, Instagram and X — catalogue pull and media download"),
    # tenant B-WEB-1: was "wordpress" (WordPress REST). The company site: its
    # blog feed, pull requests on its GitHub repository, picture upload (FTPS).
    Channel("website", "Company website", "Company website: blog feed, GitHub pull requests, picture upload"),
    Channel("feeds", "Calendar feeds", "Subscribed calendars (Google, Outlook and others) and Airbnb/Booking iCal feeds"),
    # POS-BTC-1. A restored dump with this box's .env would otherwise create
    # invoices in the real store and settle sales against it from a machine
    # nobody meant to run the till on.
    Channel("btcpay", "BTCPay", "BTCPay Server — Bitcoin invoices at the till (create and read)"),
    # POS-BTC-2. The issuer of a guest's Bolt Card — any public host, which
    # is why it is not folded into `btcpay`: it can be switched off alone
    # while the QR keeps working.
    Channel("boltcard", "Bolt Card", "Bolt Card issuers — a tapped card pays the open Lightning invoice"),
    # BOT-1a (D198). The messenger bot container. Unarmed it opens NO
    # connection to the messenger at all, not even to answer: a restored
    # snapshot carries the bot token in its .env, and a copy that polled would
    # answer real users from old data and take their messages away from the
    # real bot. The bot asks `armed("messenger")` (strict, observe mode does not
    # loosen it) through `POST /messenger/heartbeat`.
    Channel("messenger", "Messenger bot", "The instance's messenger bot: answers, reminders, pairing"),
)
CHANNEL_KEYS: tuple[str, ...] = tuple(c.key for c in CHANNELS)

#: Every scheduled job id → the channels it can use. `()` means "no outward
#: action" and has to be stated, not implied: T5 fails for a job that is in
#: neither. A job with several channels is only SKIPPED when all of them are
#: blocked; the per-call bottlenecks handle the rest.
JOB_CHANNELS: dict[str, tuple[str, ...]] = {
    "mail_poll": ("mail",),
    "guest_automation": ("mail",),
    # RENT-MAIL-1b: reads `mails` (no connection) and sends through the system
    # mailbox. Skipped in enforce mode only when mail is not armed.
    "needs_you": ("mail",),
    "document_intake": ("ai_cloud", "ai_local"),
    "document_intake_box": ("ai_cloud", "ai_local"),
    "weekly_digest": ("mail", "feeds"),
    "newsletter_send": ("mail",),
    "content_pull": ("social", "website"),
    "pos_bitcoin_reconcile": ("btcpay",),
    "booking_bitcoin_reconcile": ("btcpay",),  # GS-BTC: guest pay page
    "invoice_bitcoin_reconcile": ("btcpay",),  # INV-BTC-1: invoice pay page
    # MEET-1: skipped only when BOTH AI channels are blocked, i.e. on a box that
    # is not this installation (T1). With only `ai_local` armed the job runs and
    # transcribes; the minutes call then FAILS the recording with a reason
    # (`meeting_pipeline.analyse_stage` checks `armed("ai_cloud")` itself, which
    # is the operator’s rule for this task: no silent switch to another model).
    "meeting_pipeline": ("ai_cloud", "ai_local"),
    # BOT-1b (D199): forgets answers after 30 minutes and traces after 90 days.
    # Database only, but under the house rule (T1: a copy on a foreign machine
    # runs no job). Tied to the AI channels because without one of them armed the
    # assistant answers nothing, so there is nothing new to forget.
    "bot_assistant_purge": ("ai_cloud", "ai_local"),
    # FIN-PL-1: no outside call of its own; it queues a file for the host script.
    # Every channel on purpose: it runs as soon as this machine is armed for
    # anything, and a copy on a foreign machine (armed for nothing) stays quiet.
    "profit_loss_sheets": CHANNEL_KEYS,
    # END-EMP-1: database only, same reasoning as the line above.
    "employment_end": CHANNEL_KEYS,
}


#: Every scheduled job id → the module it belongs to, or None (NI-2 b, J).
#: A job of a module the installation has switched off stays REGISTERED and
#: returns `{"skipped": "module disabled"}` on each run, so switching the
#: module back on takes effect within 30 seconds, without a restart (N3).
#: Same completeness rule as JOB_CHANNELS: a new job has to be named here.
#:
#: `weekly_digest` is None on purpose: it belongs to no module, and it already
#: builds each recipient's feed through `load_permissions`, which drops the
#: switched-off modules — so their items leave the digest on their own.
JOB_MODULES: dict[str, str | None] = {
    "mail_poll": "mail",
    "guest_automation": "rentals",
    # RENT-MAIL-1b: None like the digest. A switched-off mailbox is news with
    # Rentals off too; the NightsBridge ingest inside checks Rentals itself.
    "needs_you": None,
    "document_intake": "finance",
    "document_intake_box": "finance",
    "weekly_digest": None,
    "newsletter_send": "marketing",
    "content_pull": "marketing",
    "pos_bitcoin_reconcile": "pos",
    "booking_bitcoin_reconcile": "rentals",
    "invoice_bitcoin_reconcile": "finance",
    "meeting_pipeline": "contacts",
    # BOT-1b: None like the digest. The assistant reads through every module the
    # asker holds; its housekeeping belongs to none of them.
    "bot_assistant_purge": None,
    "profit_loss_sheets": "finance",
    "employment_end": "staff",
}


class InstanceNotArmed(RuntimeError):
    """This instance is not armed for a channel and the mode is enforce.

    A `RuntimeError`, never an `OSError`/`httpx.HTTPError`/`SMTPException`, for
    the reason `MailOutboundDisabled` gives: per-item loops catch exactly
    those families and would turn a refusal into 92 tidy 'failed' rows.
    """

    def __init__(self, channel: str, context: str = ""):
        self.channel = channel
        self.context = context
        super().__init__(message(channel))


def message(channel: str) -> str:
    return (
        f"This instance is not armed for {channel}. An admin arms it on this "
        f"machine in Settings → Instance (docs/mail-safety.md §7)."
    )


# ── State ────────────────────────────────────────────────────────────────────

_state: Optional[dict[str, Any]] = None
_announced: set[str] = set()
_probing: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "arming_probe", default=None
)


def parse(value: Optional[str]) -> dict[str, Any]:
    """The row's JSON, normalised. Anything unreadable is an EMPTY state —
    a damaged row must not be a way to arm something."""
    empty: dict[str, Any] = {"channels_in_use": None, "channels": {}}
    if not value:
        return empty
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        logger.warning("instance_arming row is not valid JSON — treating every channel as unarmed")
        return empty
    if not isinstance(data, dict):
        return empty
    channels = data.get("channels")
    in_use = data.get("channels_in_use")
    return {
        "channels_in_use": (
            [c for c in in_use if c in CHANNEL_KEYS] if isinstance(in_use, list) else None
        ),
        "channels": {
            k: v for k, v in (channels.items() if isinstance(channels, dict) else ())
            if k in CHANNEL_KEYS and isinstance(v, dict)
        },
    }


def set_state(state: Optional[dict[str, Any]]) -> None:
    """Replace the cache. Used by `refresh()` and by tests."""
    global _state
    _state = state


def get_state() -> dict[str, Any]:
    return _state if _state is not None else parse(None)


def reset_announcements() -> None:
    _announced.clear()


async def load(session) -> dict[str, Any]:
    from app.models.app_setting import AppSetting

    row = await session.get(AppSetting, SETTING_KEY)
    return parse(row.value if row else None)


async def refresh() -> None:
    """Reload the cache from the database. Failure keeps the previous state
    rather than wiping it: a database hiccup must not flip production to
    unarmed, and before the first successful load the cache is empty anyway."""
    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            set_state(await load(session))
    except Exception:  # pragma: no cover - defensive
        logger.warning("instance_arming: reload failed, keeping the previous state", exc_info=True)


async def refresh_loop() -> None:  # pragma: no cover - timing loop, exercised on the box
    while True:
        await asyncio.sleep(REFRESH_SECONDS)
        await refresh()


# ── The question ─────────────────────────────────────────────────────────────

#: Channels that serve exactly one module (NI-2 b). With that module switched
#: off the channel reads "not in use": it cannot be armed and never reads
#: armed. Derived at READ time, not written into `channels_in_use`, so turning
#: the module back on restores the earlier arming without anyone re-testing.
#:
#: Deliberately NOT `feeds` → rentals, which NI-0 C proposed: the same channel
#: carries the subscribed calendars on the dashboard and in the weekly digest
#: (`JOB_CHANNELS["weekly_digest"]`), so switching Rentals off would have
#: silently emptied the dashboard calendar. Mail and the two AI channels are
#: shared by several modules for the same reason.
CHANNEL_MODULES: dict[str, str] = {
    "social": "marketing",
    "website": "marketing",
    "btcpay": "pos",
    "boltcard": "pos",
}


def in_use(channel: str, state: Optional[dict[str, Any]] = None) -> bool:
    owner = CHANNEL_MODULES.get(channel)
    if owner is not None and not module_enabled(owner):
        return False
    state = state or get_state()
    listed = state.get("channels_in_use")
    return listed is None or channel in listed


def armed(channel: str) -> bool:
    """Is `channel` armed for THIS machine? No identity → no."""
    current = current_instance_hash()
    if current is None:
        return False
    state = get_state()
    if not in_use(channel, state):
        return False
    entry = state["channels"].get(channel) or {}
    return entry.get("instance_hash") == current


def allow(channel: str, context: str) -> bool:
    """The check every bottleneck makes. True = go ahead.

    Unarmed in observe mode: one `WOULD BLOCK` line per channel and process,
    then True. Unarmed in enforce mode: one `BLOCKED` line, then False.
    """
    if channel not in CHANNEL_KEYS:  # a typo must not be a way around the gate
        raise ValueError(f"unknown arming channel {channel!r}")
    if _probing.get() == channel:
        return True
    if armed(channel):
        return True
    enforce = settings.arming_enforce
    if channel not in _announced:
        _announced.add(channel)
        if enforce:
            logger.warning("BLOCKED %s — instance not armed: %s", channel, context)
        else:
            logger.warning(
                "WOULD BLOCK %s — instance not armed (observe mode, ARMING_ENFORCE=false): %s",
                channel, context,
            )
    return not enforce


def require(channel: str, context: str) -> None:
    if not allow(channel, context):
        raise InstanceNotArmed(channel, context)


def require_request(channel: str) -> Callable[[], None]:
    """FastAPI dependency: 409 on an explicit action route for an unarmed
    channel (enforce mode only)."""

    def dependency() -> None:
        if not allow(channel, "request"):
            raise HTTPException(409, message(channel))

    return dependency


@contextmanager
def probe(channel: str) -> Iterator[None]:
    """Let exactly this channel through for the duration of a "Test & arm".

    Only the arming half is lifted. The env gate (A1) and every circuit
    breaker still apply, so a probe on a dev stack without
    MAIL_OUTBOUND_ENABLED still refuses to dial. A ContextVar, so it follows
    `run_in_threadpool` into the worker thread and nothing else sees it.
    """
    token = _probing.set(channel)
    try:
        yield
    finally:
        _probing.reset(token)


def ai_channel_for(base_url: str) -> str:
    from app.services.ai_provider import is_local_endpoint

    return "ai_local" if is_local_endpoint(base_url) else "ai_cloud"


# ── Jobs ─────────────────────────────────────────────────────────────────────

def gated_job(job_id: str, func: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """Wrap a scheduled job: skipped only when EVERY channel it uses is blocked.

    `KeyError` for an unregistered id is intended — a new job has to be put in
    `JOB_CHANNELS` (T5), not fall through as "no channels".
    """
    channels = JOB_CHANNELS[job_id]
    module = JOB_MODULES[job_id]

    @functools.wraps(func)
    async def wrapper(*args, **kwargs):
        # NI-2 b: the module check comes first. A switched-off module is a
        # choice, not a fault, so it logs at info and only once per process.
        if module is not None and not module_enabled(module):
            key = f"module:{job_id}"
            if key not in _announced:
                _announced.add(key)
                logger.info("Scheduled job %s skipped — module %s is switched off", job_id, module)
            return {"skipped": "module disabled"}
        # ⚠️ Deliberately NOT `allow()`: that logs, and a job runs whether or not
        # its channel is CONFIGURED — a job ticks on a box without credentials
        # and returns "not configured" itself. Logging here produced
        # `WOULD BLOCK brevo` (MK-4-B) for a channel that could never be armed (nothing to
        # test), so the SAFE-1c measurement "zero WOULD BLOCK after arming"
        # could never be met. Observe mode: run, and let the real connection
        # attempt log. Enforce mode: skip when no channel of the job is armed.
        if (
            channels
            and settings.arming_enforce
            and not any(armed(c) for c in channels)
        ):
            if job_id not in _announced:
                _announced.add(job_id)
                logger.warning("BLOCKED scheduled job %s — instance not armed for %s", job_id, ", ".join(channels))
            return {"skipped": "instance not armed"}
        return await func(*args, **kwargs)

    return wrapper


# ── Writes ───────────────────────────────────────────────────────────────────

async def _save(session, state: dict[str, Any], user_id: Optional[int]) -> None:
    from app.models.app_setting import AppSetting

    row = await session.get(AppSetting, SETTING_KEY)
    value = json.dumps(state, sort_keys=True)
    if row is None:
        row = AppSetting(key=SETTING_KEY, value=value, updated_by_user_id=user_id)
        session.add(row)
    else:
        row.value = value
        row.updated_at = datetime.utcnow()
        row.updated_by_user_id = user_id
    await session.commit()
    set_state(parse(value))
    _announced.clear()


async def mark_armed(session, channel: str, *, by: str, user_id: Optional[int], tested_at: datetime) -> None:
    current = current_instance_hash()
    if current is None:  # the API checks first; this is the last line
        raise RuntimeError("no machine identity — cannot arm")
    state = await load(session)
    now = datetime.now(timezone.utc).isoformat()
    state["channels"][channel] = {
        "instance_hash": current,
        "armed_at": now,
        "armed_by": by,
        "tested_at": tested_at.isoformat(),
    }
    await _save(session, state, user_id)


async def disarm(session, channels: list[str], *, user_id: Optional[int]) -> None:
    state = await load(session)
    for channel in channels:
        state["channels"].pop(channel, None)
    await _save(session, state, user_id)


def last_armed_hash(state: Optional[dict[str, Any]] = None) -> Optional[str]:
    """The hash of the most recent arming, whatever machine it was for — the
    "last armed on: 3f9a…" half of the E3 screen."""
    state = state or get_state()
    entries = [e for e in state["channels"].values() if e.get("instance_hash")]
    if not entries:
        return None
    latest = max(entries, key=lambda e: str(e.get("armed_at") or ""))
    return latest["instance_hash"]


def channel_status(channel: str, configured: bool, state: Optional[dict[str, Any]] = None) -> str:
    """One of: armed · armed_elsewhere · unarmed · not_configured · not_in_use."""
    state = state or get_state()
    if not in_use(channel, state):
        return "not_in_use"
    entry = state["channels"].get(channel) or {}
    current = current_instance_hash()
    if entry.get("instance_hash") and current and entry["instance_hash"] == current:
        return "armed"
    if not configured:
        return "not_configured"
    if entry.get("instance_hash"):
        return "armed_elsewhere"
    return "unarmed"


def announce_startup(configured: dict[str, bool]) -> None:
    """At boot: one line per configured, in-use, unarmed channel.

    Without this, the deploy check "WOULD BLOCK shows every channel" could
    not be met — a channel logs only when it is USED, and WordPress or the
    calendar feeds may not be used for days (A2 in the SAFE-1b scope sync).
    Does not consume the once-per-process slot: the first real call still
    logs its own context.
    """
    current = current_instance_hash()
    if current is None:
        logger.warning(
            "Instance identity unknown (%s missing or empty) — every channel is unarmed",
            settings.instance_machine_id_path,
        )
    mode = "enforce" if settings.arming_enforce else "observe mode, ARMING_ENFORCE=false"
    for channel in CHANNEL_KEYS:
        if not configured.get(channel) or not in_use(channel) or armed(channel):
            continue
        verb = "BLOCKED" if settings.arming_enforce else "WOULD BLOCK"
        logger.warning("%s %s — instance not armed (startup, %s)", verb, channel, mode)
