import { describe, expect, it } from "vitest";
import {
  calendarWindow, dayNumber, isNeighbourDay, monthWindow, NUDGE_WEEKS, stepMonth, toISO, weekRows, windowTitle,
  windowTitleShort,
} from "./monthWindow";

const d = (iso: string) => {
  const [y, m, dd] = iso.split("-").map(Number);
  return new Date(y, m - 1, dd);
};

describe("month window", () => {
  it("gives a month exactly the rows it needs, never a padding row", () => {
    // Dec 2026 starts on a Tuesday and ends on a Thursday: Mon 30 Nov to
    // Sun 3 Jan, five rows. The screenshot that started this (the operator,
    // 2026-12-08) was this month in a grid sized for six.
    expect(weekRows(d("2026-12-01"))).toBe(5);
    // Feb 2027 starts on a Monday and has 28 days: four rows, nothing else.
    expect(weekRows(d("2027-02-01"))).toBe(4);
    // Aug 2026 starts on a Saturday: six.
    expect(weekRows(d("2026-08-01"))).toBe(6);
  });

  it("starts on the Monday of the week the 1st falls in", () => {
    const w = monthWindow(d("2026-12-08"));
    expect(toISO(w.start)).toBe("2026-11-30");
    expect(toISO(w.end)).toBe("2027-01-03");
    expect(w.weeks).toHaveLength(5);
    expect(w.weeks[0]).toHaveLength(7);
    expect(toISO(w.weeks[4][6])).toBe("2027-01-03");
  });

  it("nudges by whole weeks and keeps the row count", () => {
    const base = monthWindow(d("2026-12-08"));
    const ahead = monthWindow(d("2026-12-08"), NUDGE_WEEKS);
    expect(toISO(ahead.start)).toBe("2026-12-14");
    expect(ahead.weeks).toHaveLength(base.weeks.length);
    const back = monthWindow(d("2026-12-08"), -NUDGE_WEEKS);
    expect(toISO(back.start)).toBe("2026-11-16");
    expect(back.weeks).toHaveLength(base.weeks.length);
  });

  it("dims the neighbouring month's days only while the window sits on its month", () => {
    const w = monthWindow(d("2026-12-08"));
    expect(isNeighbourDay(w, d("2026-11-30"))).toBe(true);
    expect(isNeighbourDay(w, d("2026-12-01"))).toBe(false);
    // Nudged, the window is a rolling one: nothing in it is a neighbour.
    const moved = monthWindow(d("2026-12-08"), NUDGE_WEEKS);
    expect(isNeighbourDay(moved, d("2027-01-10"))).toBe(false);
  });

  it("titles the month while anchored and the range once nudged", () => {
    expect(windowTitle(monthWindow(d("2026-12-08")), "en-ZA")).toBe("December 2026");
    expect(windowTitle(monthWindow(d("2026-12-08"), NUDGE_WEEKS), "en-ZA"))
      .toBe("14 Dec to 17 Jan 2027");
  });

  it("fits the phone's toolbar either way: month and year, or the months at both ends", () => {
    expect(windowTitleShort(monthWindow(d("2026-12-08")), "en-ZA")).toBe("Dec 26");
    // The full range read "14 D…" in the 60px there are (MOB-MAIL).
    expect(windowTitleShort(monthWindow(d("2026-12-08"), NUDGE_WEEKS), "en-ZA")).toBe("Dec–Jan");
  });

  it("opens on the weeks from today, not on a month that is over", () => {
    const today = d("2026-12-30");
    const w = calendarWindow(null, 0, today);
    expect(w.weeks[0].map(toISO)).toContain("2026-12-30");
    expect(toISO(w.start)).toBe("2026-12-28");
    expect(toISO(w.end)).toBe("2027-01-31");
    expect(isNeighbourDay(w, d("2027-01-10"))).toBe(false);
    expect(windowTitleShort(w, "en-ZA")).toBe("Dec–Jan");
    expect(toISO(calendarWindow(null, -NUDGE_WEEKS, today).start)).toBe("2026-12-14");
    // A month that was asked for is shown as a month.
    expect(calendarWindow(d("2026-12-30"), 0, today)).toEqual(monthWindow(d("2026-12-01")));
  });

  it("leads the arrows to the next month that is not on screen yet", () => {
    const from = (iso: string) => calendarWindow(null, 0, d(iso));
    expect(toISO(stepMonth(from("2026-12-30"), 1))).toBe("2027-02-01");
    expect(toISO(stepMonth(from("2026-12-30"), -1))).toBe("2026-12-01");
    expect(toISO(stepMonth(from("2026-12-15"), 1))).toBe("2027-01-01");
    expect(toISO(stepMonth(from("2026-12-01"), -1))).toBe("2026-11-01");
    expect(toISO(stepMonth(monthWindow(d("2026-12-08")), 1))).toBe("2027-01-01");
  });

  it("names the month on its first day while the window runs across two", () => {
    const w = calendarWindow(null, 0, d("2026-12-30"));
    expect(dayNumber(w, d("2027-01-01"), "en-ZA")).toBe("1\u00a0Jan");
    expect(dayNumber(w, d("2027-01-02"), "en-ZA")).toBe("2");
    expect(dayNumber(monthWindow(d("2026-12-08")), d("2026-12-01"), "en-ZA")).toBe("1");
  });

  it("counts days across a DST change without losing one", () => {
    // South Africa has no DST, but the browser's clock is the user's; a
    // European week in March must still be seven rows of seven days.
    const w = monthWindow(d("2027-03-15"));
    expect(w.weeks.flat()).toHaveLength(w.weeks.length * 7);
    expect(toISO(w.weeks[1][0])).toBe("2027-03-08");
  });
});
