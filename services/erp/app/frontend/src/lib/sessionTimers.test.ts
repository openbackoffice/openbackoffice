import { describe, it, expect } from "vitest";
import {
  IDLE_AFTER_MS,
  shouldRefreshToken,
  shouldSignOut,
  shouldStopExtending,
} from "@/lib/sessionTimers";

const MIN = 60 * 1000;

/** FB10 Teil 2b — the auto-logout thresholds.
 *
 * These exist because of a specific way this feature could ship broken and look
 * fine: the tick used to begin with an early return at 20 minutes of idle, so a
 * logout check placed after it would never be reached for a 30- or 60-minute
 * setting — and the only cheap manual test, 15 minutes, sits below the 20 and
 * would have passed. So 30 and 60 are tested here, in a form that costs
 * milliseconds instead of an hour.
 */
describe("shouldSignOut", () => {
  it("is off unless the user chose a value", () => {
    expect(shouldSignOut(99 * MIN, null)).toBe(false);
    expect(shouldSignOut(99 * MIN, undefined)).toBe(false);
    expect(shouldSignOut(99 * MIN, 0)).toBe(false);
  });

  it("fires at 15 minutes for the 15-minute setting", () => {
    expect(shouldSignOut(14 * MIN, 15)).toBe(false);
    expect(shouldSignOut(15 * MIN, 15)).toBe(true);
  });

  it("fires at 30 — past the old 20-minute early return", () => {
    // The regression this file was written for: 25 minutes is idle enough to
    // stop extending, and NOT yet a logout. Both facts have to hold at once.
    expect(shouldSignOut(25 * MIN, 30)).toBe(false);
    expect(shouldStopExtending(25 * MIN)).toBe(true);
    expect(shouldSignOut(30 * MIN, 30)).toBe(true);
  });

  it("fires at 60, three times past that same return", () => {
    expect(shouldSignOut(45 * MIN, 60)).toBe(false);
    expect(shouldSignOut(60 * MIN, 60)).toBe(true);
    expect(shouldSignOut(75 * MIN, 60)).toBe(true);
  });

  it("treats a device that was away for hours as away", () => {
    // The visibilitychange path: the phone comes back after a night.
    expect(shouldSignOut(9 * 60 * MIN, 15)).toBe(true);
  });
});

describe("shouldStopExtending", () => {
  it("keeps its own fixed threshold, independent of the setting", () => {
    expect(shouldStopExtending(IDLE_AFTER_MS - 1)).toBe(false);
    expect(shouldStopExtending(IDLE_AFTER_MS + 1)).toBe(true);
  });

  it("still applies when auto-logout is off — idle sessions must not live longer", () => {
    const idle = 21 * MIN;
    expect(shouldSignOut(idle, null)).toBe(false);
    expect(shouldStopExtending(idle)).toBe(true);
  });
});

describe("shouldRefreshToken", () => {
  it("renews only a live token that is nearly out", () => {
    expect(shouldRefreshToken(0)).toBe(false);      // gone — the 401 path owns it
    expect(shouldRefreshToken(299)).toBe(true);
    expect(shouldRefreshToken(600)).toBe(false);
  });
});

/** MEET-1 — a running recording holds the session open.
 *
 * The phone lies on the table for two hours and nobody touches it. Both
 * thresholds must yield to the hold, and the hold must not leak into the
 * ordinary case: without it everything behaves exactly as before.
 */
describe("a held session (recording in progress)", () => {
  it("never signs out while held, whatever the setting", () => {
    expect(shouldSignOut(180 * MIN, 15, true)).toBe(false);
    expect(shouldSignOut(180 * MIN, 60, true)).toBe(false);
    expect(shouldSignOut(180 * MIN, 15, false)).toBe(true);
    expect(shouldSignOut(180 * MIN, 15)).toBe(true);
  });

  it("keeps extending while held", () => {
    expect(shouldStopExtending(IDLE_AFTER_MS + 1, true)).toBe(false);
    expect(shouldStopExtending(IDLE_AFTER_MS + 1, false)).toBe(true);
    expect(shouldStopExtending(IDLE_AFTER_MS + 1)).toBe(true);
  });
});
