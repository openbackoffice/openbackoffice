import { describe, expect, it } from "vitest";
import { SEND_GRACE_HOURS, sendState } from "./contentSchedule";

/** SO-2 Teil C — the three states a scheduled draft can be in.
 *
 *  ⚠️ **The values are written out rather than derived from the constant.** A
 *  test that computes its own expectation from `SEND_GRACE_HOURS` agrees with
 *  whatever the constant happens to say, which is exactly the property that
 *  makes it useless: the number is a MIRROR of `OVERDUE_GRACE` in
 *  `backend/app/api/v1/content.py`, and if somebody changes one side, this file
 *  is where the mismatch has to become visible.
 */
describe("sendState", () => {
  // Naive UTC, no zone suffix — the shape this API always sends.
  const plan = "2027-04-10T07:00:00";
  const at = (iso: string) => new Date(iso);

  it("is 'waiting' before the plan time", () => {
    expect(sendState(plan, at("2027-04-10T06:59:00Z"))).toBe("waiting");
  });

  it("is 'overdue' from the plan time until the grace runs out", () => {
    expect(sendState(plan, at("2027-04-10T07:00:01Z"))).toBe("overdue");
    // 23 hours late: still inside the window, still going out.
    expect(sendState(plan, at("2027-04-11T06:00:00Z"))).toBe("overdue");
    // Exactly 24 hours is the last moment that counts as merely late.
    expect(sendState(plan, at("2027-04-11T07:00:00Z"))).toBe("overdue");
  });

  it("is 'too_old' past the grace, which is a DIFFERENT thing from overdue", () => {
    // 24 hours and one minute. Nothing will send this any more, and saying
    // "Overdue" would leave somebody waiting for a post that is not coming.
    expect(sendState(plan, at("2027-04-11T07:01:00Z"))).toBe("too_old");
    expect(sendState(plan, at("2027-05-01T07:00:00Z"))).toBe("too_old");
  });

  it("is 'unscheduled' with no plan time, which is the ordinary state", () => {
    expect(sendState(null)).toBe("unscheduled");
  });

  it("mirrors the backend window", () => {
    expect(SEND_GRACE_HOURS).toBe(24);
  });
});
