/**
 * The two time thresholds a signed-in session lives by (FB10 Teil 2b).
 *
 * Pure functions, deliberately, and split out of `useSessionKeepAlive` for one
 * reason: the frontend has no DOM test environment, so anything left inside the
 * hook can only be verified by clicking. A 15-minute click test is cheap; a
 * 30- and 60-minute one is not, which is exactly how a broken 30/60 would ship
 * behind a green 15.
 *
 * THE TWO THRESHOLDS ARE SEPARATE AND MUST STAY SEPARATE:
 *
 *   - `shouldStopExtending` (20 min, fixed) — the keep-alive gives up on a
 *     session nobody is using. It has always existed.
 *   - `shouldSignOut` (the user's own setting, off by default) — the session
 *     ENDS. New.
 *
 * Collapsing them, or checking the second one behind the first, is the trap
 * this file exists to make impossible: the old tick began with an early return
 * at 20 minutes, so a logout check placed after it could never be reached for a
 * 30- or 60-minute setting, and a 15-minute test would still pass.
 */

/** Nobody touched anything for this long: stop extending the session. */
export const IDLE_AFTER_MS = 20 * 60 * 1000;

/** Refresh once the token has this little left, provided the user is around. */
export const REFRESH_WHEN_UNDER_SECONDS = 5 * 60;

/** How often the tick asks. Also the granularity of the logout, which is why
 *  settings below 15 minutes are not offered. */
export const TICK_MS = 60 * 1000;

/** The choices offered in Settings. 0 is "off" on the wire (null in the DB). */
export const AUTO_LOGOUT_CHOICES = [0, 15, 30, 60] as const;

/**
 * Is it time to sign this session out?
 *
 * `minutes` is the user's setting: null/0 means the feature is off, and off is
 * the default, so an account that never opened the setting behaves exactly as
 * before.
 */
export function shouldSignOut(
  idleMs: number,
  minutes: number | null | undefined,
  held = false,
): boolean {
  // MEET-1: a running recording is activity, whatever the clock says. Checked
  // FIRST, for the same reason the logout check comes first in the tick: a
  // condition placed after an early return is a condition that never runs.
  if (held) return false;
  if (!minutes || minutes <= 0) return false;
  return idleMs >= minutes * 60 * 1000;
}

/**
 * Should the keep-alive stop renewing the token?
 *
 * Independent of the setting above: a session with auto-logout OFF still stops
 * being extended after 20 minutes of nothing — that is the pre-existing
 * behaviour and removing it would make idle sessions live LONGER than before.
 */
export function shouldStopExtending(idleMs: number, held = false): boolean {
  // MEET-1: a three-hour recording must still own a valid token at the end,
  // or the upload starts with a refresh that may already have lapsed.
  if (held) return false;
  return idleMs > IDLE_AFTER_MS;
}

/**
 * Should the token be renewed right now?
 *
 * `secondsLeft` of 0 means "no token, or already expired" — that belongs to the
 * 401 path, which knows how to end a session properly.
 */
export function shouldRefreshToken(secondsLeft: number): boolean {
  return secondsLeft > 0 && secondsLeft < REFRESH_WHEN_UNDER_SECONDS;
}
