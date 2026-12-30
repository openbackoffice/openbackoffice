import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { formatDate } from "@/lib/datetime";
import { api } from "@/lib/api";
import type { Booking, Property } from "@/lib/types";
import Icon from "@/components/Icon";
import { Button, cx } from "@/components/ui";
import { appLocale } from "@/lib/regional";
import { shortName } from "@/lib/rentalsFormat";
import {
  WEEK_DAYS, addDays, diffDays, fromISO, monthWindow, startOfWeek, toISO,
} from "@/lib/monthWindow";

/** The month plan on paper (CAL-DENSE-1, the operator 2026-12-09: "lass uns auch
 *  direkt eine Monats-Druckansicht vorbereiten, statt nur week sheet").
 *
 *  One ROW PER UNIT and one column per day — the shape the screen calendar
 *  cannot have, because on screen a unit's row would be empty most of the
 *  time and the month would be as tall as the units are many. On A4 landscape
 *  it is the obvious plan: who is where, where the gaps are, which turnover
 *  days are tight. A stay sits in the afternoon of arrival and the morning of
 *  departure, like everywhere else in this module, so a turnover reads as two
 *  bars meeting and a free night as a real gap.
 *
 *  Black on white like the Monday sheet: the theme tokens are a screen
 *  palette that flips per user, and the office printer is monochrome. The
 *  unit's calendar colour is not used; the row label is the identity.
 *
 *  `?start=YYYY-MM-DD` (a Monday) and `?weeks=N` — what the calendar's own
 *  window is showing when the link is clicked. Without them: this month.
 */

const DEFAULT_WEEKS = 5;

interface Stay {
  booking: Booking;
  /** Half-day column, 0-based, clipped to the sheet. */
  from: number;
  to: number;
  cutLeft: boolean;
  cutRight: boolean;
  /** Which line of the unit's row the bar sits on. Two lines mean two stays
   *  overlapping on one unit — a double booking the sheet must not hide. */
  lane: number;
}

function dayLabel(d: Date, locale: string): string {
  return d.toLocaleDateString(locale, { weekday: "narrow" });
}

export default function MonthSheetPage() {
  const [params, setParams] = useSearchParams();
  const locale = appLocale();

  const startParam = params.get("start");
  const weeksParam = Number(params.get("weeks") ?? 0);
  const start = useMemo(() => {
    if (startParam) return startOfWeek(fromISO(startParam));
    return monthWindow(new Date()).start;
  }, [startParam]);
  const weeks = weeksParam >= 1 && weeksParam <= 8
    ? weeksParam
    : (startParam ? DEFAULT_WEEKS : monthWindow(new Date()).weeks.length);
  const days = useMemo(
    () => Array.from({ length: weeks * WEEK_DAYS }, (_, i) => addDays(start, i)),
    [start, weeks],
  );
  const end = days[days.length - 1];

  const { data: bookings = [], isLoading, isError } = useQuery<Booking[]>({
    queryKey: ["bookings-month-sheet", toISO(start), toISO(end)],
    queryFn: () =>
      api.get("/bookings", {
        params: { date_from: toISO(addDays(start, -1)), date_to: toISO(addDays(end, 1)) },
      }).then((r) => r.data),
  });

  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });

  // Half-day columns, exactly as on the screen grid: a stay runs from noon of
  // check-in to noon of check-out.
  const halfDays = days.length * 2;
  const rows = useMemo(() => {
    const byUnit = new Map<number, Omit<Stay, "lane">[]>();
    for (const b of bookings) {
      if (b.status === "cancelled") continue;
      const rawFrom = diffDays(start, fromISO(b.check_in)) * 2 + 1;
      const rawTo = diffDays(start, fromISO(b.check_out)) * 2 + 1;
      if (rawTo <= 0 || rawFrom >= halfDays) continue;
      const list = byUnit.get(b.property_id) ?? [];
      list.push({
        booking: b,
        from: Math.max(rawFrom, 0),
        to: Math.min(rawTo, halfDays),
        cutLeft: rawFrom < 0,
        cutRight: rawTo > halfDays,
      });
      byUnit.set(b.property_id, list);
    }
    // Units that are rented, in the order the module lists them; a unit with
    // nothing booked still gets its row — an empty row is the answer to "what
    // is free in March".
    // A unit is a property with no children (a building holds units).
    return properties
      .filter((p) => p.child_ids.length === 0)
      .map((p) => {
        const sorted = (byUnit.get(p.id) ?? []).sort((a, b) => a.from - b.from);
        const laneEnds: number[] = [];
        const stays: Stay[] = sorted.map((s) => {
          let lane = laneEnds.findIndex((end) => end <= s.from);
          if (lane === -1) lane = laneEnds.push(0) - 1;
          laneEnds[lane] = s.to;
          return { ...s, lane };
        });
        return { unit: p, stays };
      });
  }, [bookings, properties, start, halfDays]);

  const nightsIn = (stays: Stay[]) => stays.reduce((n, s) => n + (s.to - s.from) / 2, 0);

  const title = `${start.toLocaleDateString(locale, { day: "2-digit", month: "short" })} to ${end.toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" })}`;

  /** Page by whole windows, so the sheets of a year tile without a gap. */
  function move(direction: -1 | 1) {
    setParams({ start: toISO(addDays(start, direction * weeks * WEEK_DAYS)), weeks: String(weeks) });
  }

  return (
    <div className="min-h-screen bg-surface print:bg-white py-6 print:py-0">
      <style>{`
        @page { size: A4 landscape; margin: 8mm; }
        @media print { html, body { background: #fff !important; } }
      `}</style>

      <div className="print:hidden max-w-[297mm] mx-auto px-4 mb-4 flex items-center justify-between gap-3 flex-wrap">
        <Link to="/rentals/calendar" className="text-sm text-accent-600 hover:underline">
          <Icon name="back" inline /> Back to the calendar
        </Link>
        <div className="flex items-center gap-2">
          <Button onClick={() => move(-1)}>Earlier</Button>
          <Button onClick={() => move(1)}>Later</Button>
          <Button variant="primary" onClick={() => window.print()} disabled={isLoading}>Print</Button>
        </div>
      </div>

      <article
        className={
          "mx-auto bg-white text-black w-full max-w-[297mm] p-[8mm] border border-black/20 " +
          "print:max-w-none print:p-0 print:border-0"
        }
      >
        <header className="flex items-baseline justify-between gap-4 mb-2">
          <h1 className="text-xl font-semibold">Occupancy · {title}</h1>
          <span className="text-xs text-black/60">
            Printed {new Date().toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" })}
          </span>
        </header>

        {isLoading ? (
          <p className="text-sm">Loading…</p>
        ) : isError ? (
          <p className="text-sm">The month could not be loaded.</p>
        ) : (
          <>
            <div className="border border-black/40">
              {/* Day header: the number on top, the weekday under it. */}
              <div className="flex border-b border-black/40">
                <div className="w-[42mm] shrink-0 border-r border-black/40 px-1 py-0.5 text-xs font-semibold">
                  Unit
                </div>
                <div className="grid flex-1" style={{ gridTemplateColumns: `repeat(${days.length}, minmax(0, 1fr))` }}>
                  {days.map((d) => {
                    const weekend = d.getDay() === 0 || d.getDay() === 6;
                    return (
                      <div
                        key={toISO(d)}
                        className={cx(
                          "text-center text-xs leading-tight py-0.5 border-r border-black/20 last:border-r-0",
                          weekend && "bg-black/10",
                          d.getDate() === 1 && "border-l border-black/60",
                        )}
                      >
                        <div className="tabular-nums">{d.getDate()}</div>
                        <div className="text-black/60">{dayLabel(d, locale)}</div>
                      </div>
                    );
                  })}
                </div>
              </div>

              {rows.map(({ unit, stays }) => (
                <div key={unit.id} className="flex border-b border-black/20 last:border-b-0 break-inside-avoid">
                  {/* One line for the name, one for the count: the label
                      column drives the row height, and a wrapped "4 stays ·
                      17 nights" made every row three lines tall. */}
                  <div className="w-[42mm] shrink-0 border-r border-black/40 px-1 py-0.5 leading-tight">
                    <p className="text-xs font-semibold truncate" title={unit.name}>{unit.name}</p>
                    <p className="text-xs text-black/60 tabular-nums whitespace-nowrap">
                      {stays.length} stay{stays.length === 1 ? "" : "s"} · {nightsIn(stays)} n
                    </p>
                  </div>
                  <div className="relative flex-1 min-h-[8mm]">
                    {/* Day lines behind the bars, so a bar can cross them. */}
                    <div
                      className="absolute inset-0 grid"
                      style={{ gridTemplateColumns: `repeat(${days.length}, minmax(0, 1fr))` }}
                      aria-hidden
                    >
                      {days.map((d) => {
                        const weekend = d.getDay() === 0 || d.getDay() === 6;
                        return (
                          <div
                            key={toISO(d)}
                            className={cx(
                              "border-r border-black/20 last:border-r-0",
                              weekend && "bg-black/[0.06]",
                              d.getDate() === 1 && "border-l border-black/60",
                            )}
                          />
                        );
                      })}
                    </div>
                    <div
                      className="relative grid gap-y-0.5 py-0.5"
                      style={{ gridTemplateColumns: `repeat(${halfDays}, minmax(0, 1fr))` }}
                    >
                      {stays.map((s) => {
                        const b = s.booking;
                        const who = b.status === "blocked"
                          ? (b.ical_summary || "Blocked")
                          : (shortName(b.guest_name) || "Booked");
                        return (
                          <div
                            key={b.id}
                            className={cx(
                              "text-xs leading-4 px-1 truncate border border-black/70",
                              b.status === "blocked" ? "bg-black/20 italic" : "bg-black/[0.08]",
                              s.cutLeft ? "rounded-l-none border-l-0" : "rounded-l",
                              s.cutRight ? "rounded-r-none border-r-0" : "rounded-r",
                            )}
                            style={{ gridColumn: `${s.from + 1} / ${s.to + 1}`, gridRow: s.lane + 1 }}
                            title={`${b.guest_name ?? ""} ${formatDate(b.check_in)} to ${formatDate(b.check_out)}`}
                          >
                            {s.cutLeft ? <Icon name="back" inline /> : ""}{who}
                            {b.guests_count ? ` (${b.guests_count})` : ""}
                            {s.cutRight ? <Icon name="next" inline /> : ""}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                </div>
              ))}
            </div>

            <p className="text-xs text-black/60 mt-2">
              A bar starts at midday of check-in and ends at midday of check-out: two bars touching on one day are a
              turnover, a gap is a free night. Grey bars are owner or iCal blocks. Weekends are shaded; the bold line
              is the 1st of a month. Guest names are shortened to first name and initial — the booking has the
              full one.
            </p>
          </>
        )}
      </article>
    </div>
  );
}
