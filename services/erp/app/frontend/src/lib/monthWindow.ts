/** The window a month grid shows, and how it moves (CAL-DENSE-1, 2026-12-09).
 *
 *  A month is 28 to 31 days and a week row is 7, so a month grid always shows
 *  whole weeks with a few days of the neighbours on the ends — 4 to 6 rows,
 *  depending on which weekday the 1st falls on. Both calendars used to render
 *  a FIXED count (react-big-calendar sizes 4–6 rows into one fixed height; the
 *  aggregated widget hardcoded six), so a month that needs five rows either
 *  wasted a row or squeezed every row into a height that fits six.
 *
 *  the operator (2026-12-08): the month view stays the default and has to get
 *  denser, and "echte Monatsansicht mit der Möglichkeit, um zwei Wochen
 *  vorzuspulen". So the window is:
 *
 *   - exactly the rows the anchor month needs, no padding row, and
 *   - shiftable by two weeks at a time, which turns it into a rolling window
 *     of the same height when you need to see across the month edge.
 *
 *  Since 2026-12-30 a calendar that was not asked for a month does not open on
 *  one. On the 30th the month is over, and today stood in its last row: "ab
 *  jetzt ist wichtiger als bis jetzt" (the operator). It opens on the weeks from today
 *  (`calendarWindow`), and the arrows lead to whole months from there.
 *
 *  Everything here is local-time and pure, so the pages, the data query and
 *  the tests all derive the same window from `?date=` and `?shift=`.
 */

/** Days in a week row. */
export const WEEK_DAYS = 7;

/** How many weeks a calendar opens on: this one and the four after it. */
export const AHEAD_WEEKS = 5;

/** One nudge of the window, in weeks (the operator, 2026-12-08). */
export const NUDGE_WEEKS = 2;

export function toISO(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** "2026-12-08" at LOCAL midnight. `new Date(iso)` is UTC midnight, which is
 *  02:00 here and paints a day too many — the 2026-07-19 find. */
export function fromISO(s: string): Date {
  const [y, m, d] = s.split("-").map(Number);
  return new Date(y, m - 1, d);
}

export function addDays(d: Date, n: number): Date {
  const r = new Date(d);
  r.setDate(r.getDate() + n);
  return r;
}

export function addMonths(d: Date, n: number): Date {
  return new Date(d.getFullYear(), d.getMonth() + n, 1);
}

/** Monday of `d`'s week. */
export function startOfWeek(d: Date): Date {
  return addDays(d, -((d.getDay() + 6) % 7));
}

/** Whole days from `a` to `b`. UTC on purpose: a local-time difference is 23
 *  or 25 hours across a DST change and rounds wrong. */
export function diffDays(a: Date, b: Date): number {
  const ua = Date.UTC(a.getFullYear(), a.getMonth(), a.getDate());
  const ub = Date.UTC(b.getFullYear(), b.getMonth(), b.getDate());
  return Math.round((ub - ua) / 86_400_000);
}

export interface MonthWindow {
  /** First day shown (a Monday). */
  start: Date;
  /** Last day shown (a Sunday). */
  end: Date;
  /** The days, as week rows of seven. */
  weeks: Date[][];
  /** The 1st of the month the window is anchored to. */
  monthStart: Date;
  /** The window does not sit on a month: it runs from today, or was nudged. */
  rolling: boolean;
}

/** How many week rows the month of `monthStart` needs: 4 (a February starting
 *  on a Monday) to 6. */
export function weekRows(monthStart: Date): number {
  const gridStart = startOfWeek(monthStart);
  const monthEnd = new Date(monthStart.getFullYear(), monthStart.getMonth() + 1, 0);
  return Math.ceil((diffDays(gridStart, monthEnd) + 1) / WEEK_DAYS);
}

/** The window for `anchor`'s month, nudged by `shiftWeeks` weeks.
 *
 *  The ROW COUNT comes from the unshifted month, so nudging pans the window
 *  without the grid changing height under the cursor. */
export function monthWindow(anchor: Date, shiftWeeks = 0): MonthWindow {
  const monthStart = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
  const rows = weekRows(monthStart);
  const start = addDays(startOfWeek(monthStart), shiftWeeks * WEEK_DAYS);
  return { ...span(start, rows), monthStart, rolling: shiftWeeks !== 0 };
}

function span(start: Date, rows: number) {
  const weeks = Array.from({ length: rows }, (_, w) =>
    Array.from({ length: WEEK_DAYS }, (_, i) => addDays(start, w * WEEK_DAYS + i)),
  );
  return { start, end: addDays(start, rows * WEEK_DAYS - 1), weeks };
}

/** What a calendar shows: the month of `date`, or without one the weeks from
 *  `today` on. */
export function calendarWindow(date: Date | null, shiftWeeks = 0, today = new Date()): MonthWindow {
  if (date) return monthWindow(date, shiftWeeks);
  const start = addDays(startOfWeek(today), shiftWeeks * WEEK_DAYS);
  return {
    ...span(start, AHEAD_WEEKS),
    monthStart: new Date(today.getFullYear(), today.getMonth(), 1),
    rolling: true,
  };
}

/** Where an arrow leads: the month before or after the one on screen. From a
 *  rolling window it is the first month that is not wholly in view yet. Counting
 *  from today instead, the arrow on 30 December led to January, which was
 *  already there. */
export function stepMonth(w: MonthWindow, direction: -1 | 1): Date {
  if (!w.rolling) return addMonths(w.monthStart, direction);
  return addMonths(addDays(direction === 1 ? w.end : w.start, direction), 0);
}

/** The number in a day's cell. Where the window crosses into another month the
 *  1st says which one, because the title only names both ends. Put together here:
 *  the locale's own short date is "01 Jan", which a phone's cell breaks in two. */
export function dayNumber(w: MonthWindow, day: Date, locale: string): string {
  if (!w.rolling || day.getDate() !== 1) return String(day.getDate());
  return `1\u00a0${day.toLocaleDateString(locale, { month: "short" })}`;
}

/** Is `day` part of the month the window is anchored to?
 *
 *  Only meaningful while the window sits on its month: once it is nudged it is
 *  a rolling window, every day in it is equally "the window", and dimming two
 *  of five rows would say otherwise. */
export function isNeighbourDay(w: MonthWindow, day: Date): boolean {
  return !w.rolling && day.getMonth() !== w.monthStart.getMonth();
}

/** What the toolbar shows: the month while the window sits on it, its date
 *  range once it has been nudged off. */
export function windowTitle(w: MonthWindow, locale: string): string {
  if (!w.rolling) {
    return w.monthStart.toLocaleDateString(locale, { month: "long", year: "numeric" });
  }
  const from = w.start.toLocaleDateString(locale, { day: "2-digit", month: "short" });
  const to = w.end.toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" });
  return `${from} to ${to}`;
}

/** The same window in the shortest honest form, for the phone's toolbar row
 *  (Session MOB-1, from the operator’s brief: "Titel gekürzt (»Dez 26« statt
 *  »December 2026«)").
 *
 *  A separate function rather than a CSS truncation, because truncating
 *  "December 2026" gives "Decem…" — which loses the YEAR, the one part of the
 *  label that is not obvious from the grid underneath it. The abbreviated month
 *  and a two-digit year keep both facts in 38px.
 *
 *  A nudged window names the months at both ends, "Dec–Jan". It kept its full
 *  range until MOB-MAIL (2026-12-29), and "14 Dec to 17 Jan 2027" in the 60px a
 *  phone has for it read "14 D…". The days stand in the grid right below. */
export function windowTitleShort(w: MonthWindow, locale: string): string {
  const month = (day: Date) => day.toLocaleDateString(locale, { month: "short" });
  if (!w.rolling) {
    return w.monthStart.toLocaleDateString(locale, { month: "short", year: "2-digit" });
  }
  const from = month(w.start);
  const to = month(w.end);
  return from === to ? from : `${from}–${to}`;
}
