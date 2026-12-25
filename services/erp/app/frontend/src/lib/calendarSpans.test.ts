import { describe, expect, it } from "vitest";
import type { CalendarEntry } from "./types";
import { dayDiff, isSpan, layoutWeek, listDate } from "./calendarSpans";

const MON = "2026-10-12"; // a Monday

function stay(id: string, checkIn: string, checkOut: string, unit = "property-1"): CalendarEntry {
  return {
    id, type: "booking", entry_date: checkIn, end_date: checkOut, start_half: true, end_half: true,
    group_key: unit, time: null, title: id, subtitle: null, link: null, done: false,
  };
}
function leave(id: string, from: string, to: string): CalendarEntry {
  return {
    id, type: "absence", entry_date: from, end_date: to, group_key: `employee-${id}`,
    time: null, title: id, subtitle: null, link: null, done: false,
  };
}

describe("calendar spans", () => {
  it("counts days across a DST change without rounding a day away", () => {
    expect(dayDiff("2026-03-28", "2026-03-30")).toBe(2);
    expect(dayDiff("2026-10-12", "2026-10-11")).toBe(-1);
  });

  it("treats only entries that end on a later day as bars", () => {
    expect(isSpan(leave("a", MON, MON))).toBe(false);
    expect(isSpan({ ...leave("a", MON, MON), end_date: null })).toBe(false);
    expect(isSpan(leave("a", MON, "2026-10-13"))).toBe(true);
  });

  it("draws a stay from mid-day of arrival to mid-day of departure", () => {
    // Tue in, Fri out: Tue afternoon (col 3) to Fri morning (ends before col 9).
    const { spans } = layoutWeek([stay("s", "2026-10-13", "2026-10-16")], MON);
    expect(spans[0]).toMatchObject({ start: 3, end: 9, continuesLeft: false, continuesRight: false });
  });

  it("draws a leave over whole days, end day included", () => {
    const { spans } = layoutWeek([leave("l", "2026-10-13", "2026-10-14")], MON);
    expect(spans[0]).toMatchObject({ start: 2, end: 6 });
  });

  it("clips at the week edges and says so", () => {
    const { spans } = layoutWeek([stay("s", "2026-10-09", "2026-10-21")], MON);
    expect(spans[0]).toMatchObject({ start: 0, end: 14, continuesLeft: true, continuesRight: true });
  });

  it("keeps a departure on Monday morning, drops one on the Sunday before", () => {
    expect(layoutWeek([stay("s", "2026-10-10", MON)], MON).spans[0]).toMatchObject({ start: 0, end: 1 });
    expect(layoutWeek([stay("s", "2026-10-09", "2026-10-11")], MON).spans).toHaveLength(0);
    expect(layoutWeek([stay("s", "2026-10-18", "2026-10-20")], MON).spans[0]).toMatchObject({ start: 13, end: 14 });
    expect(layoutWeek([stay("s", "2026-10-19", "2026-10-20")], MON).spans).toHaveLength(0);
  });

  it("puts a same-day turnover of one unit on one line, touching", () => {
    const { spans, lanes } = layoutWeek(
      [stay("second", "2026-10-15", "2026-10-17"), stay("first", "2026-10-13", "2026-10-15")],
      MON,
    );
    expect(lanes).toBe(1);
    const first = spans.find((s) => s.entry.id === "first")!;
    const second = spans.find((s) => s.entry.id === "second")!;
    expect(first.end).toBe(second.start);
  });

  it("stacks overlapping stays of different units", () => {
    const { spans, lanes } = layoutWeek(
      [stay("a", "2026-10-12", "2026-10-15", "property-1"), stay("b", "2026-10-13", "2026-10-16", "property-2")],
      MON,
    );
    expect(lanes).toBe(2);
    expect(new Set(spans.map((s) => s.lane)).size).toBe(2);
  });

  it("keeps a unit on its own line even when an earlier lane frees up", () => {
    // Unit 1 holds lane 0 Mon to Wed; unit 2 overlaps (lane 1); unit 2's next
    // stay could fit in lane 0 after Wed, but its own line is lane 1.
    const { spans } = layoutWeek(
      [
        stay("u1", "2026-10-12", "2026-10-14", "property-1"),
        stay("u2a", "2026-10-13", "2026-10-15", "property-2"),
        stay("u2b", "2026-10-15", "2026-10-17", "property-2"),
      ],
      MON,
    );
    const lane = (id: string) => spans.find((s) => s.entry.id === id)!.lane;
    expect(lane("u2a")).toBe(lane("u2b"));
    expect(lane("u1")).not.toBe(lane("u2a"));
  });

  it("fills a gap before a bar that is already in the lane", () => {
    // The first browser check (19 to 25 Oct): unit 2 (Fri on) is placed first
    // by unit order, and unit 4's Tue to Thu stay fits before it on the same
    // line. Tracking only where a lane ENDS had opened a second one.
    const { lanes } = layoutWeek(
      [stay("later", "2026-10-16", "2026-10-20", "property-2"), stay("earlier", "2026-10-13", "2026-10-15", "property-4")],
      MON,
    );
    expect(lanes).toBe(1);
  });

  it("puts bookings above absences", () => {
    const { spans } = layoutWeek([leave("l", MON, "2026-10-13"), stay("s", "2026-10-15", "2026-10-17")], MON);
    expect(spans.find((s) => s.entry.type === "booking")!.lane).toBe(0);
  });

  it("lists a span under its first day on screen", () => {
    expect(listDate(stay("s", "2026-10-09", "2026-10-14"), MON)).toBe(MON);
    expect(listDate(stay("s", "2026-10-13", "2026-10-14"), MON)).toBe("2026-10-13");
  });
});
