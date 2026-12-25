import { describe, expect, it } from "vitest";
import { defaultPaymentDate, todayLocal } from "./paymentDate";

/* Measured on 2026-12-11: two receipts were corrected and re-recorded,
 * and both payments came out dated 11 December instead of 9 December and
 * 1 December. The year's expense sheet counts by the slip's own date and never
 * noticed; a reconciliation against the bank statement notices at once. */
const DEC_11_EVENING = new Date(2026, 11, 11, 22, 30);

describe("defaultPaymentDate", () => {
  it("takes the slip's own date for an expense", () => {
    expect(
      defaultPaymentDate({
        documentKind: "payment_slip",
        issueDate: "2026-12-01",
        today: DEC_11_EVENING,
      }),
    ).toBe("2026-12-01");
  });

  it("takes today for a supplier invoice, which is being paid now", () => {
    expect(
      defaultPaymentDate({
        documentKind: "invoice",
        issueDate: "2026-11-02",
        today: DEC_11_EVENING,
      }),
    ).toBe("2026-12-11");
  });

  it("falls back to today when a slip has no date at all", () => {
    expect(
      defaultPaymentDate({ documentKind: "payment_slip", issueDate: null, today: DEC_11_EVENING }),
    ).toBe("2026-12-11");
    expect(defaultPaymentDate({ today: DEC_11_EVENING })).toBe("2026-12-11");
  });

  it("formats the day from the parts it is given", () => {
    expect(todayLocal(new Date(2026, 11, 12, 0, 30))).toBe("2026-12-12");
    expect(todayLocal(new Date(2026, 0, 1, 0, 0))).toBe("2026-01-01");
    expect(todayLocal(new Date(2026, 8, 9, 13, 0))).toBe("2026-09-09");
  });

  it("reads the local clock, not UTC", () => {
    /* WHY THIS USES A STUB RATHER THAN A REAL DATE. In Riverbend (UTC+2) the
     * half hour after midnight is still yesterday in UTC, so
     * `new Date().toISOString().slice(0, 10)` dates a payment entered then to
     * the day before — silently, and only for two hours a night. The backend's
     * `business_today()` exists for the same reason, from the other side.
     *
     * It cannot be shown with a real Date here: these containers run on UTC
     * (`TZ` unset, `getTimezoneOffset()` is 0), so local and UTC agree and a
     * mutation back to `toISOString()` passes a real-Date test without
     * changing anything. Measured on 2026-12-11 — the first version of this
     * test went green against exactly that mutation and proved nothing.
     *
     * The stub gives the two readings different answers, so the assertion bites
     * wherever the suite runs. */
    const midnightInRiverbend = {
      getFullYear: () => 2026,
      getMonth: () => 11,
      getDate: () => 12,
      // The same instant in UTC: still the 11th.
      toISOString: () => "2026-12-11T22:30:00.000Z",
    } as unknown as Date;

    expect(todayLocal(midnightInRiverbend)).toBe("2026-12-12");
  });
});
