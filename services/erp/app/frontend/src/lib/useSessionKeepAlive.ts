import { useEffect } from "react";
import { accessTokenSecondsLeft, refreshAccessToken } from "@/lib/api";
import { sessionHeld } from "@/lib/sessionActivity";
import {
  TICK_MS,
  shouldRefreshToken,
  shouldSignOut,
  shouldStopExtending,
} from "@/lib/sessionTimers";

/**
 * Keep an ACTIVE user signed in, and sign an inactive one out (FB1 + FB10).
 *
 * The complaint FB1 answered: a CRM record 90% typed, the last detail finally
 * found, and the session gone. Typing produces no HTTP traffic, so nothing ever
 * told the server the person was still there — the 15-minute access token simply
 * ran out beneath a screen someone was working on.
 *
 * Two things had to be true to fix it, and the other one lives in `api.ts`: the
 * refresh had to stop racing itself. This half is the cheaper, quieter one — if
 * the user has done anything recently and the token is nearly out, renew it
 * before anything fails.
 *
 * WHY A TIMER AND NOT A LISTENER THAT REFRESHES:
 * firing a request per keystroke would be absurd, and debouncing keystrokes into
 * a request is the same idea with extra machinery. Activity only sets a
 * timestamp — synchronous, allocation-free, safe to run on every keypress. A
 * once-a-minute tick then asks the questions that matter.
 *
 * FB10 Teil 2b added the second half: an OPTIONAL, per-user inactivity logout.
 * Until then "idle" only meant the keep-alive stopped extending, and the 30-day
 * refresh token in localStorage revived the session on the next click — a phone
 * put down in a restaurant stayed signed in.
 *
 * TWO THINGS THIS ARRANGEMENT GETS RIGHT ON PURPOSE:
 *
 * 1. THE LOGOUT CHECK COMES FIRST. The tick used to open with an early return
 *    at 20 minutes of idle. A logout check placed after it could never fire for
 *    a 30- or 60-minute setting — and a 15-minute click test would still pass,
 *    because 15 is under the 20. Two thresholds, two comparisons, in this order.
 *
 * 2. RETURNING TO THE TAB IS NOT ACTIVITY WHEN IT MIGHT BE A LOGOUT. The
 *    `visibilitychange` handler marks activity (switching to OneDrive to look a
 *    number up and back is the interruption that ate the form). But marking
 *    FIRST would erase the very absence it is meant to measure: the phone in a
 *    pocket is the main case, and there the tick does not run at all — browsers
 *    throttle timers in hidden tabs. So the handler tests the threshold before
 *    it marks.
 */
export function useSessionKeepAlive(enabled: boolean, autoLogoutMinutes: number | null) {
  useEffect(() => {
    if (!enabled) return;

    let lastActivity = Date.now();
    const mark = () => {
      lastActivity = Date.now();
    };

    // Imported lazily so this module does not depend on the auth context, which
    // depends on it. The event is the plainest possible contract: "end the
    // session", handled where the session is owned.
    const signOut = () => {
      window.dispatchEvent(new CustomEvent("bf2:idle-logout"));
    };

    // `keydown` is what the FB1 report was actually about; the rest cover
    // reading, scrolling and clicking around without submitting anything.
    const events = ["keydown", "pointerdown", "scroll", "wheel", "touchstart"] as const;
    for (const e of events) window.addEventListener(e, mark, { passive: true });

    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      // Threshold BEFORE mark — see (2) above. The whole point of the setting is
      // the device that was put down, and that device comes back through here.
      if (shouldSignOut(Date.now() - lastActivity, autoLogoutMinutes, sessionHeld())) {
        signOut();
        return;
      }
      mark();
    };
    document.addEventListener("visibilitychange", onVisible);

    const tick = window.setInterval(() => {
      // MEET-1: a recording in progress counts as activity (sessionActivity.ts).
      const held = sessionHeld();
      if (held) mark();
      const idleMs = Date.now() - lastActivity;
      if (shouldSignOut(idleMs, autoLogoutMinutes, held)) {
        signOut();
        return;
      }
      if (shouldStopExtending(idleMs, held)) return;
      if (shouldRefreshToken(accessTokenSecondsLeft())) {
        refreshAccessToken().catch(() => {});
      }
    }, TICK_MS);

    return () => {
      for (const e of events) window.removeEventListener(e, mark);
      document.removeEventListener("visibilitychange", onVisible);
      window.clearInterval(tick);
    };
    // The setting belongs in the deps: without it the timer would keep running
    // against whatever the value was when the session started.
  }, [enabled, autoLogoutMinutes]);
}
