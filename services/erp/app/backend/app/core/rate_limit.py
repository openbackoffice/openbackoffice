"""Per-IP fixed-window rate limiting for the unauthenticated routes.

Every public surface in this app needs one, and until Session 16-B each wrote its
own copy inside its router. One implementation, one place to fix — and, more
importantly, one place that documents the two things that are easy to get wrong:

  * **The window is per LIMITER, not global.** A guest opening a receipt and an
    employee filing leave through a magic link must not share a bucket, or a busy
    Saturday at the till would lock the HR form.
  * **In-memory is correct here and only here.** The backend runs as a single
    uvicorn process (docker-compose, and `docker-compose.prod.yml` does not add
    workers). The moment that changes, these counters go per-worker and the
    effective limit multiplies — at which point this needs a shared store, and
    this comment is where to start looking.

LAN-only is never the argument for skipping it: a receipt link is designed to be
forwarded, and a magic link is WhatsApp'd by definition, so both leave the LAN.
"""
import json
import logging
import time
from collections import defaultdict
from pathlib import Path

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

#: Beyond this many tracked IPs, dead entries get swept before the next check, so
#: the dict cannot grow without bound on a route anyone can hit.
_PRUNE_ABOVE = 1000


class FixedWindowRateLimiter:
    """Allows `max_requests` per client IP per `window_seconds`.

    Use it as a FastAPI dependency: `Depends(my_limiter)`.
    """

    def __init__(self, *, max_requests: int, window_seconds: int = 60, message: str | None = None):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.message = message or "Too many requests — please wait a minute and try again"
        self._hits: dict[str, list[float]] = defaultdict(list)

    def reset(self) -> None:
        """Drop all counters. For tests — a suite that fires a hundred requests at
        one route would otherwise trip a limit meant for humans."""
        self._hits.clear()

    def __call__(self, request: Request) -> None:
        ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        if len(self._hits) > _PRUNE_ABOVE:
            for stale in [
                k for k, v in self._hits.items()
                if not v or now - v[-1] > self.window_seconds
            ]:
                self._hits.pop(stale, None)
        hits = [t for t in self._hits[ip] if now - t < self.window_seconds]
        if len(hits) >= self.max_requests:
            raise HTTPException(429, self.message)
        hits.append(now)
        self._hits[ip] = hits


class FailureThrottle:
    """Counts FAILURES per arbitrary key, and answers "is this key locked out?".

    Two differences from the limiter above, both load-bearing for a sign-in form
    (Session 24-PRE-2):

      * **it counts failures, not requests.** A rate limiter on `/auth/login`
        would punish the person who logs in five times a day from three devices.
        What deserves a lockout is five WRONG passwords.
      * **the key is caller-supplied**, so the same class covers both axes the
        login needs: one bucket per IP and one per account. Prefixed keys
        (`ip:…`, `account:…`) keep them from colliding.

    **Persisted since the B/1 security round (SEC-A-13), and the 24-PRE-2
    reasoning survives intact — because what it argued against was a STORED
    LOCKOUT FLAG, not stored counters.** That distinction is the whole design:

        a flag   = someone is locked out until a human clears it
        counters = five timestamps that age out on their own after 15 minutes

    Nobody can be locked out for longer than the window, so the failure mode
    24-PRE-2 refused to accept — "a director mistypes, and stays out until
    somebody SSHes in" — cannot happen here either. What changed is the measured
    context: the box runs 08:00-22:00, so it restarts EVERY DAY, and an
    in-memory counter handed an attacker a guaranteed fresh allowance each
    morning. Reproduced in Teil A: five failures -> 429, `docker restart
    bf2_backend`, next attempt -> 401 with the counter gone.

    **Wall-clock, not `time.monotonic()`.** monotonic counts from an arbitrary
    origin that resets with the process, so persisted monotonic stamps would be
    meaningless after exactly the event this exists to survive. `time.time()`
    can jump if someone sets the clock; the cost of that is a lockout window
    that ends early or late once, which is the lesser problem.

    The store is a small JSON file under the same host-persisted data directory
    the avatars and invoice PDFs already use — no migration, no table, and it
    keeps working if Postgres is the thing that is down. Same single-process
    caveat as the limiter above: with multiple workers this needs a real shared
    store, and this comment stays the place to start looking.
    """

    def __init__(
        self,
        *,
        max_failures: int,
        window_seconds: int,
        store_path: "Path | None" = None,
    ):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)
        self.store_path = store_path
        self._load()

    # ── persistence ─────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.store_path:
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # missing or corrupt: start empty, never crash the app over it
        now = time.time()
        for key, stamps in raw.items():
            recent = [t for t in stamps if now - t < self.window_seconds]
            if recent:
                self._failures[key] = recent

    def _save(self) -> None:
        if not self.store_path:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._failures), encoding="utf-8")
            tmp.replace(self.store_path)  # atomic, so a crash cannot leave half a file
        except OSError:
            logger.warning("Could not persist sign-in throttle counters", exc_info=True)

    # ── counting ────────────────────────────────────────────────────────────
    def _recent(self, key: str, now: float) -> list[float]:
        return [t for t in self._failures.get(key, []) if now - t < self.window_seconds]

    def blocked(self, key: str) -> bool:
        now = time.time()
        recent = self._recent(key, now)
        if recent:
            self._failures[key] = recent
        else:
            self._failures.pop(key, None)
        return len(recent) >= self.max_failures

    def record_failure(self, key: str) -> None:
        now = time.time()
        if len(self._failures) > _PRUNE_ABOVE:
            for stale in [
                k for k, v in self._failures.items()
                if not v or now - v[-1] > self.window_seconds
            ]:
                self._failures.pop(stale, None)
        self._failures[key] = self._recent(key, now) + [now]
        self._save()

    def clear(self, key: str) -> None:
        """Forget this key's failures. Called on a successful sign-in, so four
        fumbled attempts followed by the right password leave nothing behind."""
        if self._failures.pop(key, None) is not None:
            self._save()

    def retry_after_seconds(self, key: str) -> int:
        """Whole seconds until the oldest counted failure ages out. Only ever
        told to a caller whose IP is blocked — saying it for an ACCOUNT would
        confirm the account exists."""
        recent = self._recent(key, time.time())
        if len(recent) < self.max_failures:
            return 0
        return max(1, int(self.window_seconds - (time.time() - recent[0])) + 1)

    def reset(self) -> None:
        """Drop all counters. For tests."""
        self._failures.clear()
        self._save()
