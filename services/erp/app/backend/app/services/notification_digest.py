"""The Monday morning digest (Session 23-A, D152).

the operator asked for "anfang der woche": one mail that opens the week. It is the
same feed the bell shows, rendered as an email — deliberately, because a digest
assembled from its own queries is a second set of rules that will drift from the
first and then disagree with the screen the reader opens next.

THREE PROPERTIES WORTH KEEPING
------------------------------
1. **Opt-in.** Only accounts with `notification_digest == "weekly_monday"` are
   considered, and the column ships as `off`. Nobody gets post they did not ask
   for — the reason the choice exists at all (the operator 2026-08-01).
2. **The mail goes out every Monday, including a quiet one** (REVERSED in FB8,
   2026-08-10 — see the box below).
3. **Best-effort per recipient.** One person's broken address must not stop the
   other two from getting theirs, so every send is wrapped and logged. Same rule
   as the HR notifications in `services/notifications.py`.

⚠️ PROPERTY 2 USED TO SAY THE OPPOSITE, AND THE OLD ARGUMENT WAS NOT SILLY
--------------------------------------------------------------------------
Until FB8 it read: *"Nothing to say means nothing sent. An empty week produces
no mail. A weekly 'you have 0 items' is how a digest teaches people to filter it
away."* That is a real risk and it is why the reversal is written down here
rather than quietly applied.

What outweighed it, on 2026-08-10: with three people and a self-hosted box, the
Monday mail is the only regular evidence that the machine is alive. **Silence is
indistinguishable from failure.** Establishing that the digest had NOT broken —
that the job ran, found nothing and said nothing — cost hours that morning, and
the tell-tale was a stamp in a column nobody can see. A digest that arrives and
says "nothing this week, here is what is coming" cannot produce that afternoon.

The noise objection is answered rather than ignored: a quiet week is not an
empty page. It carries the LOOKAHEAD (`notifications_feed.build_lookahead`) —
the next three tasks, the next three stays, the next few calendar entries — so
the mail is worth opening even when nothing is due. the operator’s wording:
"Wenn diese woche nichts anfällt: Nächste Buchungen (die 3 nächsten) und
nächste Tasks (die 3 nächsten) ... Und wenn möglich, auch einträge des
google-calendars einbauen."

`docs/MVP-1.0-SPEC.md` carried the old rule as an accepted line and has been
corrected in the same round. If this docstring and that file ever disagree
again, one of them is stale — they were deliberately changed together.

⚠️ WHY THIS IS "STILL OWED" AND NOT "IS IT THE HOUR"
----------------------------------------------------
The first cut ran hourly and sent when the local hour EQUALLED 7. the operator read
the boot log and asked the right question: the the production box is off between 22:00
and 08:00, so 07:00 never happens on it. The digest would not have been late —
it would never have fired, and the log line would have claimed it was scheduled.

Moving the hour to 08:00 fixes today's symptom and leaves the mechanism just as
brittle: one power cut during the digest hour, and that week is gone in silence.
So the question changed. The job now asks **is this week's digest still owed**,
which needs two things:

  - an anchor: this week's Monday at DIGEST_HOUR, in business time;
  - a memory: `users.notification_digest_last_sent_at`.

Anything before the anchor is owed and gets sent whenever the machine is next
awake — Monday at 08:05, or Tuesday if Monday was a blackout. It is the one
stored fact in a feature that otherwise derives everything, and the exception is
principled: "a mail left the building" is an EVENT, and D150's own argument is
that events need rows while states do not.

A cron trigger stays wrong for the separate original reason: APScheduler cron
fires in the CONTAINER's timezone, which is UTC.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Optional

from fastapi.concurrency import run_in_threadpool
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.timezone import business_now, business_tz
from app.models.user import User
from app.services.email import _env, send_email
from app.services.notifications_feed import (
    SourceFeed,
    build_feed,
    build_lookahead,
    capped,
)
from app.services.permission_loading import load_permissions
from app.services.system_email import SystemEmailConfig, resolve

logger = logging.getLogger(__name__)

#: Monday, and the hour in BUSINESS time.
#:
#: 08:00 and not earlier because that is when the the production box comes back up —
#: it shuts down at 22:00 every evening (docs/known-context.md). The hour is
#: no longer load-bearing on its own (see the module docstring: a missed hour
#: is caught up), but there is no point anchoring to a time the machine is
#: never awake for.
DIGEST_WEEKDAY = 0  # Monday, matching datetime.weekday()
DIGEST_HOUR = 8

WEEKLY = "weekly_monday"

#: A digest is a summary, so it may run a little longer than the bell panel —
#: but not to forty lines, which is where a weekly mail becomes a thing people
#: filter. What is left out is named ("and N more"), never dropped in silence.
DIGEST_ITEMS_PER_SOURCE = 8


@dataclass(frozen=True)
class DigestSection:
    label: str
    items: list
    #: The real number behind `items`, which is capped for readability. The
    #: template prints "and N more" rather than stopping silently.
    total: int = 0


def digest_anchor(now: Optional[datetime] = None) -> datetime:
    """This week's Monday at DIGEST_HOUR, as NAIVE UTC.

    Naive UTC because it is compared against `notification_digest_last_sent_at`,
    and every stored timestamp in this codebase is naive UTC.

    "This week's" means the most recent Monday at or before `now`, so on a
    Wednesday the anchor is two days behind and a digest that never went out on
    Monday still counts as owed.
    """
    moment = now or business_now()
    monday = moment.date() - timedelta(days=moment.weekday())
    local = datetime.combine(monday, time(hour=DIGEST_HOUR), tzinfo=business_tz())
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def is_digest_owed(last_sent: Optional[datetime], now: Optional[datetime] = None) -> bool:
    """Does this account still have this week's digest coming?

    True once the anchor has passed and nothing has been sent since it. That is
    what makes the job survive the nightly shutdown: at 08:05 on Monday the
    anchor is five minutes old and untouched, so the digest goes out; if the box
    was down all Monday it goes out on Tuesday instead, which is late but not
    lost.

    A `None` stamp means never sent. In practice the migration backfilled every
    existing row and switching the digest ON stamps it, so `None` only reaches
    here for an account created directly in the database.
    """
    moment = now or business_now()
    anchor = digest_anchor(moment)
    if moment.astimezone(timezone.utc).replace(tzinfo=None) < anchor:
        return False
    return last_sent is None or last_sent < anchor


def _sections(feeds: list[SourceFeed]) -> list[DigestSection]:
    """Only sources that are available AND have something to report.

    An unavailable source is silent here rather than saying "you may not see
    this": in the bell that distinction stops a reader drawing a wrong
    conclusion from an empty list, but an email nobody asked a question of has
    no wrong conclusion to prevent — it would just be noise about permissions.
    """
    return [
        DigestSection(label=feed.label, items=feed.items, total=feed.total)
        for feed in capped(feeds, DIGEST_ITEMS_PER_SOURCE)
        if feed.available and feed.items
    ]


#: What a quiet week says, in both bodies.
#:
#: Carefully NOT "we checked all four sources". `build_feed` knows three
#: different reasons a source contributes nothing — the reader switched it off,
#: the reader may not open the module, or it genuinely has no rows — and a
#: sentence naming the sources would be untrue for two of the three. So the text
#: claims only what is true in every case: nothing is waiting.
NOTHING_DUE = "Nothing needs your attention this week."

#: And when even the lookahead is empty. Still sent: an account with nothing due
#: and nothing scheduled is exactly the account whose owner most needs to know
#: the system is still running.
NOTHING_AT_ALL = (
    "Nothing needs your attention this week, and nothing is scheduled ahead."
)


def _render_sections(lines: list[str], sections: list[DigestSection]) -> None:
    for section in sections:
        lines.append(f"{section.label.upper()}")
        for item in section.items:
            suffix = f" - {item.detail}" if item.detail else ""
            lines.append(f"  - {item.title}{suffix}")
        hidden = section.total - len(section.items)
        if hidden > 0:
            lines.append(f"  ... and {hidden} more")
        lines.append("")


def _text_body(
    name: str,
    sections: list[DigestSection],
    outlook: list[DigestSection],
    link: str,
) -> str:
    """The plain-text half.

    It gets the empty state and the lookahead too, and that is the whole point
    of splitting this out: the HTML body is the one people see, but the text
    part is what a stripped client shows — and before FB8 it rendered a quiet
    week as "Hi X, / Your week at a glance: / Open OpenBackoffice", which is
    the very silence this round set out to remove.
    """
    lines = [f"Hi {name},", ""]
    if sections:
        lines += ["Your week at a glance:", ""]
        _render_sections(lines, sections)
    else:
        lines += [NOTHING_DUE if outlook else NOTHING_AT_ALL, ""]
    if outlook:
        lines += ["COMING UP", ""]
        _render_sections(lines, outlook)
    lines.append(f"Open OpenBackoffice: {link}")
    lines.append("")
    lines.append(
        "You receive this because your profile has the weekly digest switched on. "
        "Turn it off under Settings > Profile."
    )
    return "\n".join(lines)


def _send(
    user: User,
    sections: list[DigestSection],
    outlook: list[DigestSection],
    config: SystemEmailConfig,
) -> None:
    """Render and send one digest. Sync (smtplib), so callers use a threadpool.

    Two bodies leave this function, and both carry the empty state and the
    lookahead. Keeping them in step is not cosmetic: the existing test decodes
    EVERY text part of the message, so a divergence shows up as a failure rather
    than as a quietly worse mail for whoever reads plain text.
    """
    link = settings.frontend_base_url
    text_body = _text_body(user.name, sections, outlook, link)
    template = _env.get_template("weekly_digest_email.html.jinja")
    html_body = template.render(
        recipient_name=user.name,
        generated_on=business_now(),
        sections=sections,
        outlook=outlook,
        nothing_due=NOTHING_DUE if outlook else NOTHING_AT_ALL,
        app_link=link,
    )
    send_email(user.email, "Your week at a glance", html_body, text_body, config)


async def send_weekly_digests(
    session: Optional[AsyncSession] = None, *, force: bool = False
) -> dict[str, int]:
    """Build and send every subscribed user's digest. Returns a small tally.

    The tally is what the scheduler logs and what the test asserts on; the
    alternative (returning nothing and reading the log) makes the behaviour
    untestable without capturing output.

    `force` ignores the owed check. The scheduler never passes it — doing so
    would send a fresh copy every hour — but a test that wants to exercise the
    rendering path should not have to wait until Monday.
    """
    if session is not None:
        return await _run(session, force=force)
    async with AsyncSessionLocal() as own_session:
        return await _run(own_session, force=force)


async def _run(session: AsyncSession, *, force: bool = False) -> dict[str, int]:
    """`force` skips the owed check — for the "send me one now" path a test uses.
    The scheduler never forces; it would send a second copy every hour."""
    # `empty` is GONE, not renamed (FB8). It used to mean "not sent BECAUSE it
    # was empty", a case that can no longer occur — leaving the key in place and
    # filling it with "sent although empty" would be the same name carrying the
    # opposite claim, and no test would have noticed. The four names the test
    # suite pins (considered, not_due, sent, failed) keep their meaning exactly;
    # everything new stands beside them.
    tally = {
        "considered": 0,
        "sent": 0,
        #: Of `sent`, how many had nothing due. This is the distinction `empty`
        #: used to carry, and it becomes interesting precisely now: a run where
        #: every recipient got a quiet-week mail looks identical to a healthy
        #: busy week in the `sent` counter alone.
        "sent_without_items": 0,
        "failed": 0,
        "not_due": 0,
        "not_sent_no_smtp": 0,
    }
    config = await resolve(session)

    subscribed = (
        await session.exec(
            select(User).where(
                User.notification_digest == WEEKLY,
                User.is_active == True,  # noqa: E712
            )
        )
    ).all()

    users = []
    for user in subscribed:
        if force or is_digest_owed(user.notification_digest_last_sent_at):
            users.append(user)
        else:
            tally["not_due"] += 1

    if not config.configured and users:
        # Same dev fallback as password reset: say what would have gone out
        # rather than failing quietly. On staging SMTP is deliberately empty
        # (the operator 2026-07-28), so this is the normal path there, not an error.
        #
        # FB8: this path now carries the TALLY rather than a bare sentence, and
        # it counts as a run for logging purposes. A warning without numbers was
        # the thing that made 2026-08-10 expensive. It repeats hourly on a system
        # without SMTP, which is deliberate: on production SMTP is configured, so
        # an hourly line here means something is actually wrong.
        tally["not_sent_no_smtp"] = len(users)
        logger.warning("Weekly digest not sent, system email not configured: %s", tally)
        return tally

    stamped = False
    for user in users:
        tally["considered"] += 1
        try:
            perms = await load_permissions(session, user)
            feeds = await build_feed(session, user, perms)
            sections = _sections(feeds)
            # The lookahead rides along in EVERY mail, under what is due, not
            # only in a quiet week (the operator, FB8). Same shape every Monday, so
            # the heartbeat is legible in a busy week too.
            outlook = _sections(await build_lookahead(session, user, perms))
            await run_in_threadpool(_send, user, sections, outlook, config)
            tally["sent"] += 1
            if not sections:
                tally["sent_without_items"] += 1
            # Stamped on a quiet week too. The week has been dealt with either
            # way, and without this the job would rebuild a quiet user's whole
            # feed every hour until Sunday.
            user.notification_digest_last_sent_at = datetime.utcnow()
            session.add(user)
            stamped = True
        except Exception:
            # Best-effort per recipient: one broken address must not cost the
            # others their digest. Deliberately NOT stamped — a failed send is
            # still owed, and the next tick retries it.
            tally["failed"] += 1
            logger.exception("Weekly digest failed for %s", user.email)

    if stamped:
        await session.commit()
    # ALWAYS, not just when something moved (FB8). The old condition
    # (`sent or failed`) meant the one outcome nobody could explain — the job
    # ran and found nothing — was also the one that left no trace. A tick where
    # everyone is `not_due` is the normal hourly case and now says so.
    logger.info("Weekly digest: %s", tally)
    return tally


async def run_weekly_digest_tick() -> None:
    """The APScheduler entry point.

    Runs hourly and no-ops until this week's digest is owed. It does NOT check
    the clock itself — `_run` asks per account, because two accounts can be owed
    different weeks (one subscribed yesterday, one has had theirs already).
    """
    from app.services.mail_transport import announce_blocked, mail_outbound_allowed

    if not mail_outbound_allowed():
        # A1. This is the tick that produced the `535` half of the 2026-09-10
        # incident: hourly, from `someone@example.com`, out of a developer
        # notebook's `.env`. Stopped before `_run` so the "already sent this
        # week" anchor is not advanced for a digest nobody received.
        announce_blocked("the weekly digest tick was skipped")
        return
    try:
        await send_weekly_digests()
    except Exception:  # pragma: no cover - defensive, never kill the scheduler
        logger.warning("Weekly digest run failed", exc_info=True)
