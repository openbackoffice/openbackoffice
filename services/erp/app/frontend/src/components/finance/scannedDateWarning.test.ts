import { describe, expect, it } from "vitest";
import { scannedDateWarning } from "./scannedDateWarning";

/* The measured case: on 2026-12-11 a Hansen Workwear slip of 1 December 2026
 * was recorded as 12 January 2026, because the till prints `12/1/2026` and the
 * reader took it as day-first. Nothing on the screen said the expense had just
 * jumped into a month closed eleven months ago. */
const DEC_11 = new Date(2026, 11, 11);

describe("scannedDateWarning", () => {
  it("warns when the other reading is the one near today", () => {
    const note = scannedDateWarning({ value: "2026-01-12", today: DEC_11 });
    expect(note).toContain("January 12");
    expect(note).toContain("December 1");
  });

  it("stays quiet for a receipt handed in late — the common case", () => {
    // November slips were filed in December. The
    // reading taken is already the nearer one, so there is nothing to say.
    expect(scannedDateWarning({ value: "2026-11-05", today: DEC_11 })).toBeNull();
    expect(scannedDateWarning({ value: "2026-11-28", today: DEC_11 })).toBeNull();
    expect(scannedDateWarning({ value: "2026-10-03", today: DEC_11 })).toBeNull();
  });

  it("says nothing about an ordinary date in the month we are in", () => {
    expect(scannedDateWarning({ value: "2026-12-09", today: DEC_11 })).toBeNull();
    expect(scannedDateWarning({ value: "2026-12-25", today: DEC_11 })).toBeNull();
  });

  it("speaks up when the reader itself could not decide", () => {
    const note = scannedDateWarning({ value: "2026-12-09", ambiguous: true, today: DEC_11 });
    expect(note).toContain("December 9");
    expect(note).toContain("September 12");
  });

  it("has nothing to say when the two readings are the same date", () => {
    expect(scannedDateWarning({ value: "2026-03-03", ambiguous: true, today: DEC_11 })).toBeNull();
  });

  it("has nothing to say when the day cannot be a month", () => {
    expect(scannedDateWarning({ value: "2026-11-28", ambiguous: true, today: DEC_11 })).toBeNull();
  });

  it("is quiet about a date it cannot read", () => {
    expect(scannedDateWarning({ value: "", today: DEC_11 })).toBeNull();
    expect(scannedDateWarning({ value: "not a date", today: DEC_11 })).toBeNull();
  });

  it("does not drift a day on a timezone boundary", () => {
    // `new Date("2026-12-01")` is UTC midnight; west of Greenwich that is 30
    // November, which would move the whole comparison by a day.
    expect(scannedDateWarning({ value: "2026-12-01", today: new Date(2026, 11, 1) })).toBeNull();
  });
});
