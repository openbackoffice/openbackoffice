import { useMemo, useState, type CSSProperties } from "react";
import { HALF_DAYS_PER_WEEK, layoutSpans, type PlacedSpan, type SpanInput } from "@/lib/calendarSpans";
import { dayNumber, fromISO, isNeighbourDay, toISO, type MonthWindow } from "@/lib/monthWindow";
import Icon from "@/components/Icon";
import { Modal, cx } from "@/components/ui";
import { appLocale } from "@/lib/regional";

/** The dense month grid behind the booking and absence calendars
 *  (CAL-DENSE-1, the operator 2026-12-08: "Kalender ist bei 3 Buchungen gleichzeitig
 *  nicht mehr nutzbar").
 *
 *  What react-big-calendar's month view did wrong for this data is not a bug
 *  in the library, it is its model: a fixed overall height divided by however
 *  many week rows the month needs, each row then divided by the height of one
 *  event. At 640px that is three bars per row on a phone, and the fourth
 *  booking of a busy week became "+2 more". The chrome around the bars cost
 *  more than the bars: a full date-number line per cell, 20px per event.
 *
 *  Here the GRID follows the content instead: a row is as tall as its lanes,
 *  with a 44px floor, the date sits on one tight 12px line, and the cap is a
 *  number of lanes rather than a number of pixels. The overflow is a "+N"
 *  under the day that opens that day in full, not the library's popup, which
 *  on a phone was a 300px card over a 390px screen.
 *
 *  12px is the design system's type floor (§2), so the date numbers could not
 *  literally get smaller as the operator offered — the saving is their padding and
 *  line box, which were most of the 24px they used to take.
 *
 *  Lane packing is shared with the aggregated calendar: `layoutSpans` in
 *  lib/calendarSpans.ts, one unit (or one employee) per line wherever it fits.
 */

export interface MonthBar extends SpanInput {
  /** What the bar says when there is room. */
  label: string;
  /** What it says when it is only a day or two wide. Falls back to `label`. */
  shortLabel?: string;
  /** The whole truth, for the tooltip and the day sheet. Falls back to `label`. */
  detail?: string;
  /** A second line in the day sheet — what this bar does on the day you
   *  opened. "Leaves 10:00" under a stay and "Arrives 15:00" under the next
   *  one is what turns the pair that looked like a double booking back into
   *  the turnover it is (the operator’s 2026-12-09 screenshot). */
  note?: (day: string) => string | null;
  /** Fill, text and border colour — the page owns the palette. */
  style?: CSSProperties;
  onClick?: () => void;
}

/** A bar narrower than this many half-days gets its short label: below about
 *  two days a column is ~90px on a phone, which is a word and a half. */
const NARROW_HALF_DAYS = 5;

/** Lanes a week row shows before the rest become a "+N". Four bars plus the
 *  date line is ~100px — the height one row used to have for three. */
const DEFAULT_MAX_LANES = 4;

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const HALF_DAY_GRID = { gridTemplateColumns: `repeat(${HALF_DAYS_PER_WEEK}, minmax(0, 1fr))` };

/** Does the bar cover day `i` (0 = Monday) of its week row? */
function coversDay(span: PlacedSpan<MonthBar>, i: number): boolean {
  return span.start < 2 * i + 2 && span.end > 2 * i;
}

function BarBody({ span, narrow }: { span: PlacedSpan<MonthBar>; narrow: boolean }) {
  const bar = span.item;
  const text = narrow ? (bar.shortLabel ?? bar.label) : bar.label;
  return (
    <>
      {span.continuesLeft && <span aria-hidden className="mr-0.5"><Icon name="back" inline /></span>}
      {text}
      {span.continuesRight && <span aria-hidden className="ml-0.5"><Icon name="next" inline /></span>}
    </>
  );
}

function Bar({ span }: { span: PlacedSpan<MonthBar> }) {
  const bar = span.item;
  const narrow = span.end - span.start < NARROW_HALF_DAYS;
  // A square edge says "goes on in the next/previous row"; a rounded one is
  // the real arrival or departure, and the 2px inset at a real end is what
  // keeps a same-day turnover reading as two stays rather than one bar.
  const shape = cx(
    "block w-full truncate text-xs leading-4 px-1.5 text-left",
    span.continuesLeft ? "rounded-l-none" : "rounded-l-md ml-0.5",
    span.continuesRight ? "rounded-r-none" : "rounded-r-md mr-0.5",
  );
  return (
    <div
      className="min-w-0"
      style={{ gridColumn: `${span.start + 1} / ${span.end + 1}`, gridRow: span.lane + 1 }}
    >
      {bar.onClick ? (
        <button type="button" onClick={bar.onClick} title={bar.detail ?? bar.label} style={bar.style} className={cx(shape, "hover:brightness-110")}>
          <BarBody span={span} narrow={narrow} />
        </button>
      ) : (
        <div title={bar.detail ?? bar.label} style={bar.style} className={shape}>
          <BarBody span={span} narrow={narrow} />
        </div>
      )}
    </div>
  );
}

export function MonthGrid({
  window: win,
  bars,
  maxLanes = DEFAULT_MAX_LANES,
  dayTint,
  compact = false,
  emptyNote,
}: {
  window: MonthWindow;
  bars: MonthBar[];
  /** Lanes shown before the rest fold into "+N". */
  maxLanes?: number;
  /** A cell background for days that mean something themselves — a public
   *  holiday on the absence calendar. */
  dayTint?: (day: Date) => string | undefined;
  /** One-letter weekday headers, for a narrow viewport. */
  compact?: boolean;
  /** Shown under the grid while there is nothing in the window. */
  emptyNote?: string;
}) {
  const [sheetDay, setSheetDay] = useState<string | null>(null);
  const todayISO = toISO(new Date());

  const rows = useMemo(
    () => win.weeks.map((days) => ({ days, layout: layoutSpans(bars, toISO(days[0])) })),
    [win, bars],
  );

  const sheetBars = useMemo(() => {
    if (!sheetDay) return [];
    const row = rows.find((r) => r.days.some((d) => toISO(d) === sheetDay));
    if (!row) return [];
    const i = row.days.findIndex((d) => toISO(d) === sheetDay);
    return row.layout.spans.filter((s) => coversDay(s, i)).sort((a, b) => a.lane - b.lane);
  }, [sheetDay, rows]);

  const total = rows.reduce((n, r) => n + r.layout.spans.length, 0);

  return (
    <div data-dense className="border border-border rounded-xl bg-card">
      <div className="grid grid-cols-7 border-b border-border bg-card-raised rounded-t-xl">
        {WEEKDAYS.map((w) => (
          <div key={w} className="px-1 py-1 text-xs font-medium text-gray-500 text-center truncate">
            {compact ? w.slice(0, 1) : w}
          </div>
        ))}
      </div>

      {rows.map(({ days, layout }, w) => {
        const shown = layout.spans.filter((s) => s.lane < maxLanes);
        const hidden = layout.spans.filter((s) => s.lane >= maxLanes);
        const last = w === rows.length - 1;
        return (
          <div
            key={toISO(days[0])}
            // The row's height is its content with a 44px floor, not a share
            // of a fixed 640: a quiet week is a thin row and a busy one gets
            // the space, which is the whole point of this grid.
            className={cx("relative min-h-11", !last && "border-b border-border")}
          >
            <div className="absolute inset-0 grid grid-cols-7 pointer-events-none" aria-hidden>
              {days.map((day, i) => (
                <div
                  key={i}
                  className={cx(
                    i < 6 && "border-r border-border",
                    isNeighbourDay(win, day) && "bg-surface",
                    last && i === 0 && "rounded-bl-xl",
                    last && i === 6 && "rounded-br-xl",
                  )}
                  style={dayTint?.(day) ? { backgroundColor: dayTint(day) } : undefined}
                />
              ))}
            </div>

            <div className="relative">
              {/* The date line: one 12px row, no box of its own. */}
              <div className="grid grid-cols-7">
                {days.map((day) => {
                  const iso = toISO(day);
                  const isToday = iso === todayISO;
                  return (
                    <div key={iso} className="px-1 pt-0.5 text-xs leading-4 text-center min-w-0">
                      <span
                        className={cx(
                          "tabular-nums",
                          isToday && "inline-block px-1 rounded-full bg-accent-fill text-accent-fg font-semibold",
                          !isToday && (isNeighbourDay(win, day) ? "text-gray-400" : "text-gray-500"),
                        )}
                      >
                        {dayNumber(win, day, appLocale())}
                      </span>
                    </div>
                  );
                })}
              </div>

              {shown.length > 0 && (
                <div className="grid gap-y-0.5 pt-0.5" style={HALF_DAY_GRID}>
                  {shown.map((s) => <Bar key={s.item.id} span={s} />)}
                </div>
              )}

              {hidden.length > 0 && (
                <div className="grid grid-cols-7">
                  {days.map((day, i) => {
                    const n = hidden.filter((s) => coversDay(s, i)).length;
                    return (
                      <div key={toISO(day)} className="px-0.5 pt-0.5 min-w-0">
                        {n > 0 && (
                          <button
                            type="button"
                            onClick={() => setSheetDay(toISO(day))}
                            className="w-full truncate text-xs leading-4 text-accent-500 hover:underline"
                          >
                            +{n}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
              <div className="h-1" />
            </div>
          </div>
        );
      })}

      {total === 0 && emptyNote && (
        <p className="text-xs text-gray-400 text-center py-3">{emptyNote}</p>
      )}

      {sheetDay && (
        <Modal
          title={fromISO(sheetDay).toLocaleDateString(appLocale(), { weekday: "long", day: "2-digit", month: "long" })}
          onClose={() => setSheetDay(null)}
        >
          <ul className="space-y-1.5">
            {sheetBars.map((s) => {
              const note = s.item.note?.(sheetDay);
              return (
                <li key={s.item.id}>
                  <button
                    type="button"
                    onClick={() => { setSheetDay(null); s.item.onClick?.(); }}
                    disabled={!s.item.onClick}
                    className="w-full text-left rounded-lg px-2.5 py-2 text-sm flex items-start gap-2.5 bg-card-raised border border-border enabled:hover:border-border-strong"
                  >
                    <span
                      className="w-2.5 h-2.5 rounded-sm shrink-0 mt-1"
                      style={{ backgroundColor: s.item.style?.backgroundColor ?? s.item.style?.borderColor }}
                    />
                    <span className="min-w-0">
                      <span className="block break-words text-gray-900">{s.item.detail ?? s.item.label}</span>
                      {note && <span className="block text-xs text-gray-500">{note}</span>}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </Modal>
      )}
    </div>
  );
}
