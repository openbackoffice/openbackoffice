import type { CalendarEntry, CalendarEntryType } from "@/lib/types";

// CAL-BARS-1: a multi-day entry (a stay, a leave, a Google trip) is ONE entry
// with an `end_date`, and the widget draws it as a bar across the days instead
// of a chip on each of them. This module is the arithmetic only — where a bar
// starts and ends inside one week row, and which line ("lane") it sits on —
// so it can be tested without rendering anything.
//
// A week row is measured in HALF days: 14 columns, two per day. A booking
// starts on the afternoon of arrival and ends on the morning of departure
// (NightsBridge), so a same-day turnover is two bars that touch in the middle
// of a day, never overlap.
//
// CAL-DENSE-1 (2026-12-09) split it in two: `layoutSpans` is the arithmetic on
// a plain `SpanInput` and belongs to nobody, `layoutWeek` is the aggregated
// calendar's `CalendarEntry` on top of it. The booking and absence month grids
// use the first one with their own records, so all three grids pack their
// lanes the same way instead of each inventing a packer.

export const HALF_DAYS_PER_WEEK = 14;

/** What the packer needs to know about one bar. */
export interface SpanInput {
  id: string;
  /** First day, ISO. */
  start: string;
  /** Last day, ISO — INCLUSIVE (a leave's last day, a stay's departure). */
  end: string;
  /** Starts at noon of its first day (a stay's arrival). */
  startHalf?: boolean;
  /** Ends at noon of its last day (a stay's departure). */
  endHalf?: boolean;
  /** Bars of the same key try to keep one lane — one unit, one line. */
  groupKey?: string | null;
  /** Lower sorts first: the layer order of the page. */
  rank?: number;
  /** Tie-break inside a rank; the group key otherwise. */
  sortKey?: string;
}

export interface PlacedSpan<T extends SpanInput> {
  item: T;
  /** First half-day column, 0..13. */
  start: number;
  /** Half-day column after the last one, 1..14 (exclusive). */
  end: number;
  lane: number;
  /** The bar began before this week / goes on after it. */
  continuesLeft: boolean;
  continuesRight: boolean;
}

export interface SpanLayout<T extends SpanInput> {
  spans: PlacedSpan<T>[];
  lanes: number;
}

export interface WeekSpan {
  entry: CalendarEntry;
  start: number;
  end: number;
  lane: number;
  continuesLeft: boolean;
  continuesRight: boolean;
}

export interface WeekLayout {
  spans: WeekSpan[];
  lanes: number;
}

export function isSpan(entry: CalendarEntry): boolean {
  return !!entry.end_date && entry.end_date > entry.entry_date;
}

/** Whole days from `a` to `b` (ISO dates). UTC on purpose: a local-time
 *  difference is 23 or 25 hours across a DST change and rounds wrong. */
export function dayDiff(a: string, b: string): number {
  const [ay, am, ad] = a.split("-").map(Number);
  const [by, bm, bd] = b.split("-").map(Number);
  return Math.round((Date.UTC(by, bm - 1, bd) - Date.UTC(ay, am - 1, ad)) / 86_400_000);
}

// Bookings on top (the reason the bars exist), then who is away, then the rest.
const TYPE_RANK: Partial<Record<CalendarEntryType, number>> = { booking: 0, absence: 1, external: 2 };

/** Lay out the bars that touch the week starting `weekStart`.
 *
 *  Lanes are filled first-fit, but in group order rather than strictly by
 *  start date, and a bar first tries the lane its group already holds this
 *  week. That keeps consecutive stays of one unit on one line, which is what
 *  makes the grid read like an occupancy plan, at the price of an occasional
 *  extra lane that a pure start-date order would have saved. */
export function layoutSpans<T extends SpanInput>(items: T[], weekStart: string): SpanLayout<T> {
  const placed: Omit<PlacedSpan<T>, "lane">[] = [];
  for (const item of items) {
    const rawStart = dayDiff(weekStart, item.start) * 2 + (item.startHalf ? 1 : 0);
    const rawEnd = dayDiff(weekStart, item.end) * 2 + (item.endHalf ? 1 : 2);
    if (rawEnd <= 0 || rawStart >= HALF_DAYS_PER_WEEK) continue;
    placed.push({
      item,
      start: Math.max(rawStart, 0),
      end: Math.min(rawEnd, HALF_DAYS_PER_WEEK),
      continuesLeft: rawStart < 0,
      continuesRight: rawEnd > HALF_DAYS_PER_WEEK,
    });
  }

  const key = (p: Omit<PlacedSpan<T>, "lane">) => p.item.sortKey ?? p.item.groupKey ?? p.item.id;
  placed.sort((a, b) =>
    (a.item.rank ?? 9) - (b.item.rank ?? 9)
    || key(a).localeCompare(key(b))
    || a.start - b.start
    || a.item.id.localeCompare(b.item.id),
  );

  // Each lane keeps its occupied intervals, not just where it last ended:
  // since the order is by group and not by date, a later group's stay can
  // belong in a gap BEFORE a bar that is already in the lane. Touching is
  // free (a turnover), overlapping is not.
  const lanes: [number, number][][] = [];
  const fits = (lane: number, s: number, e: number) => lanes[lane].every(([a, b]) => e <= a || s >= b);
  const laneOfGroup = new Map<string, number>();
  const spans: PlacedSpan<T>[] = placed.map((p) => {
    const group = p.item.groupKey;
    const preferred = group ? laneOfGroup.get(group) : undefined;
    let lane =
      preferred !== undefined && fits(preferred, p.start, p.end)
        ? preferred
        : lanes.findIndex((_, i) => fits(i, p.start, p.end));
    if (lane === -1) lane = lanes.push([]) - 1;
    lanes[lane].push([p.start, p.end]);
    if (group && !laneOfGroup.has(group)) laneOfGroup.set(group, lane);
    return { ...p, lane };
  });

  return { spans, lanes: lanes.length };
}

/** The aggregated calendar's entries, laid out for one week row. */
export function layoutWeek(entries: CalendarEntry[], weekStart: string): WeekLayout {
  const inputs = entries.filter(isSpan).map((entry) => ({
    id: entry.id,
    start: entry.entry_date,
    end: entry.end_date!,
    startHalf: !!entry.start_half,
    endHalf: !!entry.end_half,
    groupKey: entry.group_key,
    rank: TYPE_RANK[entry.type] ?? 9,
    sortKey: entry.group_key ?? entry.title,
    entry,
  }));
  const { spans, lanes } = layoutSpans(inputs, weekStart);
  return {
    spans: spans.map(({ item, ...rest }) => ({ ...rest, entry: item.entry })),
    lanes,
  };
}

/** The day a multi-day entry is listed under in the list view: its own start,
 *  or the first day on screen when it began earlier. */
export function listDate(entry: CalendarEntry, rangeStart: string): string {
  return entry.entry_date < rangeStart ? rangeStart : entry.entry_date;
}
