import { describe, expect, it } from "vitest";
import { describeAfterSendTimeout } from "./guestSendTimeout";
import type { GuestTouchpointStatus } from "./types";

function tp(over: Partial<GuestTouchpointStatus>): GuestTouchpointStatus {
  return {
    touchpoint: "confirmation", applicable: true, enabled: true, manual: true,
    due_date: null, last_valid_date: null, state: "manual", sent_at: null,
    mail_id: null, error: null, template_source: "default", empty_placeholders: [],
    ...over,
  } as GuestTouchpointStatus;
}

describe("describeAfterSendTimeout", () => {
  it("reports sent when the reload shows a fresh send (a measured case)", () => {
    const r = describeAfterSendTimeout(tp({}), tp({ state: "sent", sent_at: "2026-10-09T10:43:38" }));
    expect(r).toEqual({ message: "Sending took long. Status reloaded: sent.", kind: "success" });
  });

  it("does not call an old send a new one on a resend", () => {
    const old = tp({ state: "sent", sent_at: "2026-10-01T09:00:00" });
    const r = describeAfterSendTimeout(old, old);
    expect(r.kind).toBe("error");
    expect(r.message).toMatch(/not sent yet/);
  });

  it("passes the server's failure through", () => {
    const r = describeAfterSendTimeout(tp({}), tp({ state: "failed", error: "550 mailbox unavailable" }));
    expect(r.message).toBe("Sending took long. Status reloaded: failed: 550 mailbox unavailable");
  });

  it("never says 'Could not send' and never promises nothing happened", () => {
    for (const after of [undefined, tp({}), tp({ state: "failed" })]) {
      const { message } = describeAfterSendTimeout(tp({}), after);
      expect(message).not.toMatch(/could not send/i);
      expect(message).not.toContain("—");
    }
  });
});
