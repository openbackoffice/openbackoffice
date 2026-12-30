import { useMemo } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { CalendarEntry, CalendarEntryType, CalendarOut } from "@/lib/types";
import { CALENDAR_TYPE_STYLE, entryStyle, isExternalLink, sortEntries } from "@/lib/calendarStyle";
import { CALENDAR_COLOR_STYLE, isCalendarColor } from "@/lib/calendarColors";
import { HALF_DAYS_PER_WEEK, isSpan, layoutWeek, listDate, type WeekSpan } from "@/lib/calendarSpans";
import {
  NUDGE_WEEKS, addDays, calendarWindow, dayNumber, fromISO, isNeighbourDay, startOfWeek, stepMonth, toISO,
  windowTitle, windowTitleShort, type MonthWindow,
} from "@/lib/monthWindow";
import Icon from "@/components/Icon";
import { CalendarToolbar } from "@/components/calendar/CalendarToolbar";
import { useAuth } from "@/contexts/AuthContext";
import { useIsMobile } from "@/lib/useIsMobile";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { QuietSelect, ScrollArea, Segmented, TOUCH_TARGET, cx } from "@/components/ui";
import { appLocale } from "@/lib/regional";

export type View = "month" | "week" | "list";

// Date helpers (local time, ISO keys) live in lib/monthWindow — the same
// arithmetic the booking and absence grids use (CAL-DENSE-1).

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
/** Asked for on every render: an app on the home screen stays open for days, and
 *  a constant from the day it was started would mark that day. */
const todayISO = () => toISO(new Date());

// ── Entry pill with hover card ────────────────────────────────────────────────

function EntryLink({ entry, className, children }: { entry: CalendarEntry; className: string; children: React.ReactNode }) {
  if (!entry.link) return <div className={className}>{children}</div>;
  return isExternalLink(entry.link) ? (
    <a href={entry.link} target="_blank" rel="noopener noreferrer" className={className}>{children}</a>
  ) : (
    <Link to={entry.link} className={className}>{children}</Link>
  );
}

// "13 Oct to 16 Oct" for a bar. A stay reads arrival to departure (its
// end_date IS the departure day), a leave first to last day; both are what
// the bar's two ends show.
function spanLabel(entry: CalendarEntry, opts: Intl.DateTimeFormatOptions): string {
  const fmt = (iso: string) => fromISO(iso).toLocaleDateString(appLocale(), opts);
  return `${fmt(entry.entry_date)} to ${fmt(entry.end_date!)}`;
}

function HoverCard({ entry }: { entry: CalendarEntry }) {
  const style = entryStyle(entry);
  const dateStr = isSpan(entry)
    ? spanLabel(entry, { weekday: "short", day: "2-digit", month: "short" })
    : fromISO(entry.entry_date).toLocaleDateString(appLocale(), { weekday: "long", day: "2-digit", month: "long" });
  return (
    <div className="hidden group-hover:block absolute left-0 top-full mt-1 z-40 w-60 bg-card border border-border rounded-lg shadow-overlay p-3 text-left cursor-default">
      <span className={`inline-block text-xs font-medium px-1.5 py-0.5 rounded border ${style.pill} mb-1.5`}>{style.label}</span>
      <p className="text-sm font-medium text-gray-900 break-words">{entry.title}</p>
      {entry.subtitle && <p className="text-xs text-gray-500 mt-0.5 break-words">{entry.subtitle}</p>}
      <p className="text-xs text-gray-400 mt-1">{dateStr}{entry.time ? `, ${entry.time}` : ""}</p>
      {entry.link && (
        <EntryLink entry={entry} className="inline-block mt-2 text-xs text-accent-600 hover:underline">
          {isExternalLink(entry.link) ? <>Open <Icon name="external" inline /></> : "View"}
        </EntryLink>
      )}
    </div>
  );
}

// `compact` drops the time prefix: in a half-width tile the day column is about
// 60px wide, and a leading "09:00" left no room for the title itself.
function EntryPill({ entry, compact }: { entry: CalendarEntry; compact?: boolean }) {
  const style = entryStyle(entry);
  return (
    <div className="relative group">
      <EntryLink
        entry={entry}
        // The 44px floor only where there is room for it (23-D). In the stacked
        // week rows a phone gets — one day per row, entries in a full-width
        // column — a 22px pill is a hard tap and the height is free. In a
        // `compact` MONTH cell it is not: seven columns times six rows, three
        // entries in a day, and a 44px floor would make one month 900px tall to
        // fix a view nobody taps in anyway. The overview stays an overview.
        className={cx(
          `block truncate text-xs px-1.5 py-0.5 rounded border ${style.pill} hover:brightness-95`,
          !compact && `${TOUCH_TARGET} flex items-center`,
        )}
      >
        {entry.time && !compact && <span className="tabular-nums mr-1">{entry.time}</span>}
        {entry.title}
      </EntryLink>
      <HoverCard entry={entry} />
    </div>
  );
}

// ── Views ─────────────────────────────────────────────────────────────────────

// CAL-BARS-1: a stay, a leave or a Google trip is one bar across its days
// (NightsBridge), not a chip repeated on each of them. Bars sit in lanes at the
// top of a week row on a grid of HALF days, so a stay can start on the
// afternoon of arrival and end on the morning of departure; the single-day
// chips stay in their day cells below. The arithmetic is lib/calendarSpans.ts.
const HALF_DAY_GRID = { gridTemplateColumns: `repeat(${HALF_DAYS_PER_WEEK}, minmax(0, 1fr))` };

// `tall` gives the bar the 44px phone floor (23-D) in the week band, where it
// is the thing you tap. Height only: a min-width would push a half-day bar
// into its neighbour's afternoon. A compact month cell keeps the 22px bar,
// for the same reason as its chips.
function SpanBar({ span, tall }: { span: WeekSpan; tall?: boolean }) {
  const style = entryStyle(span.entry);
  return (
    <div
      className={cx("relative group min-w-0", !span.continuesLeft && "pl-0.5", !span.continuesRight && "pr-0.5")}
      style={{ gridColumn: `${span.start + 1} / ${span.end + 1}`, gridRow: span.lane + 1 }}
    >
      <EntryLink
        entry={span.entry}
        // A square edge says "goes on in the next/previous row"; a rounded
        // one is the real arrival or departure. The 2px inset on the real
        // ends is what keeps a same-day turnover reading as two stays.
        className={cx(
          `block truncate text-xs px-1.5 py-0.5 border ${style.pill} hover:brightness-95`,
          span.continuesLeft ? "rounded-l-none border-l-0" : "rounded-l-md",
          span.continuesRight ? "rounded-r-none border-r-0" : "rounded-r-md",
          tall && "min-h-[44px] md:min-h-0 flex items-center",
        )}
      >
        {span.continuesLeft && <span aria-hidden className="mr-1"><Icon name="back" inline /></span>}
        {span.entry.title}
      </EntryLink>
      <HoverCard entry={span.entry} />
    </div>
  );
}

function SpanLanes({ spans, tall }: { spans: WeekSpan[]; tall?: boolean }) {
  if (spans.length === 0) return null;
  return (
    <div className="grid gap-y-1 py-1" style={HALF_DAY_GRID}>
      {spans.map((s) => <SpanBar key={s.entry.id} span={s} tall={tall} />)}
    </div>
  );
}

/** Is any bar on day `i` (0 = Monday) of this week? */
function dayHasSpan(spans: WeekSpan[], i: number): boolean {
  return spans.some((s) => s.start < 2 * i + 2 && s.end > 2 * i);
}

interface GridData {
  singles: Map<string, CalendarEntry[]>;
  spanEntries: CalendarEntry[];
}

// One week as a row: day columns painted behind, then the day headers, the
// bar lanes and the chips on top. Month stacks six of these, the desktop week
// shows one. The column lines live in the BACKGROUND layer so a bar can cross
// them; a card per day (the old week view) had nothing a bar could run across.
function WeekRow({
  days, data, compact, header, dimmed, className, roundBottom,
}: {
  days: Date[];
  data: GridData;
  compact: boolean;
  header: (day: Date) => React.ReactNode;
  dimmed?: (day: Date) => boolean;
  className?: string;
  roundBottom?: boolean;
}) {
  const { spans } = useMemo(() => layoutWeek(data.spanEntries, toISO(days[0])), [data.spanEntries, days]);
  return (
    <div className={cx("relative", className)}>
      <div className="absolute inset-0 grid grid-cols-7 pointer-events-none" aria-hidden>
        {days.map((day, i) => (
          <div
            key={i}
            className={cx(
              i < 6 && "border-r border-border",
              dimmed?.(day) && "bg-surface",
              roundBottom && i === 0 && "rounded-bl-xl",
              roundBottom && i === 6 && "rounded-br-xl",
            )}
          />
        ))}
      </div>
      <div className="relative">
        <div className="grid grid-cols-7">
          {days.map((day) => <div key={toISO(day)} className="min-w-0">{header(day)}</div>)}
        </div>
        <SpanLanes spans={spans} />
        <div className="grid grid-cols-7">
          {days.map((day) => (
            <div key={toISO(day)} className="p-1 space-y-1 min-w-0">
              {sortEntries(data.singles.get(toISO(day)) ?? []).map((e) => (
                <EntryPill key={e.id} entry={e} compact={compact} />
              ))}
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}

// CAL-DENSE-1 (2026-12-09): the rows come from `monthWindow`, so a month gets
// exactly the weeks it needs. This view hardcoded SIX, which on a December
// that needs five painted an empty row and took a sixth of the height from
// the five that hold something. The date line lost its box for the same
// reason — 12px is the type floor (design system §2), its padding is not.
function MonthView({ win, data, compact }: { win: MonthWindow; data: GridData; compact: boolean }) {
  return (
    <div className="border border-border rounded-xl bg-card">
      <div className="grid grid-cols-7 border-b border-border bg-card-raised rounded-t-xl">
        {WEEKDAYS.map((w) => (
          <div key={w} className="px-1 py-1 text-xs font-medium text-gray-500 text-center truncate">
            {compact ? w.slice(0, 1) : w}
          </div>
        ))}
      </div>
      {win.weeks.map((days, w) => (
        <WeekRow
          key={toISO(days[0])}
          days={days}
          data={data}
          compact={compact}
          dimmed={(day) => isNeighbourDay(win, day)}
          roundBottom={w === win.weeks.length - 1}
          className={cx(w < win.weeks.length - 1 && "border-b border-border", compact ? "min-h-11" : "min-h-20")}
          header={(day) => {
            const isToday = toISO(day) === todayISO();
            return (
              <div className={cx(
                "text-xs leading-4 px-1.5 pt-0.5",
                isToday ? "text-accent-600" : isNeighbourDay(win, day) ? "text-gray-400" : "text-gray-500",
              )}>
                <span className={cx("tabular-nums", isToday && "inline-block px-1 rounded-full bg-accent-fill text-accent-fg font-semibold")}>
                  {dayNumber(win, day, appLocale())}
                </span>
              </div>
            );
          }}
        />
      ))}
    </div>
  );
}

// Seven columns need roughly 100px each to stay readable. Below that the week
// stacks into day rows instead of shrinking every column into uselessness, and
// the bars get a band of their own above them (the operator, CAL-BARS-1): a stay of
// three nights is about 140px wide even on a phone, enough for a name, while a
// chip in a 45px column is not.
function WeekView({ anchor, data, compact }: { anchor: Date; data: GridData; compact: boolean }) {
  const weekStartISO = toISO(startOfWeek(anchor));
  const days = useMemo(() => {
    const weekStart = fromISO(weekStartISO);
    return Array.from({ length: 7 }, (_, i) => addDays(weekStart, i));
  }, [weekStartISO]);
  const { spans } = useMemo(() => layoutWeek(data.spanEntries, weekStartISO), [data.spanEntries, weekStartISO]);

  if (compact) {
    return (
      <div className="border border-border rounded-xl bg-card divide-y divide-border">
        {spans.length > 0 && (
          <div className="relative px-1 pb-1">
            <div className="absolute inset-x-1 inset-y-0 grid grid-cols-7 pointer-events-none" aria-hidden>
              {days.map((_, i) => <div key={i} className={cx(i < 6 && "border-r border-border")} />)}
            </div>
            <div className="relative">
              <div className="grid grid-cols-7">
                {days.map((day) => {
                  const isToday = toISO(day) === todayISO();
                  return (
                    <div key={toISO(day)} className={cx("text-xs text-center pt-1.5", isToday ? "font-bold text-accent-600" : "text-gray-500")}>
                      {day.toLocaleDateString(appLocale(), { weekday: "narrow" })} {day.getDate()}
                    </div>
                  );
                })}
              </div>
              <SpanLanes spans={spans} tall />
            </div>
          </div>
        )}
        {days.map((day, i) => {
          const iso = toISO(day);
          const isToday = iso === todayISO();
          const entries = sortEntries(data.singles.get(iso) ?? []);
          return (
            <div key={iso} className="flex gap-3 p-2">
              <div className={cx("w-12 flex-shrink-0 text-xs", isToday ? "font-bold text-accent-600" : "text-gray-500")}>
                <div>{day.toLocaleDateString(appLocale(), { weekday: "short" })}</div>
                <div className="text-sm text-gray-700">{day.getDate()}</div>
              </div>
              <div className="min-w-0 flex-1 space-y-1">
                {entries.length === 0 ? (
                  // "Nothing scheduled" under a stay that sits on the band
                  // above would contradict the screen.
                  <p className="text-xs text-gray-400">{dayHasSpan(spans, i) ? "Nothing else scheduled." : "Nothing scheduled."}</p>
                ) : (
                  entries.map((e) => <EntryPill key={e.id} entry={e} />)
                )}
              </div>
            </div>
          );
        })}
      </div>
    );
  }

  return (
    <div className="border border-border rounded-xl bg-card">
      <WeekRow
        days={days}
        data={data}
        compact={false}
        className="min-h-40"
        roundBottom
        header={(day) => {
          const isToday = toISO(day) === todayISO();
          return (
            <div className={cx("text-xs pt-2 pb-1 text-center", isToday ? "font-bold text-accent-600" : "text-gray-500")}>
              <div>{day.toLocaleDateString(appLocale(), { weekday: "short" })}</div>
              <div className={cx("text-lg", !isToday && "text-gray-700")}>{day.getDate()}</div>
            </div>
          );
        }}
      />
    </div>
  );
}

function ListView({ byDate }: { byDate: Map<string, CalendarEntry[]> }) {
  const dates = [...byDate.keys()].filter((iso) => (byDate.get(iso) ?? []).length > 0).sort();
  if (dates.length === 0) {
    return <WidgetNote>Nothing scheduled in this range.</WidgetNote>;
  }
  return (
    <ScrollArea max="xl" className="bg-card border border-border rounded-xl divide-y divide-border">
      {dates.map((iso) => {
        const d = fromISO(iso);
        const isToday = iso === todayISO();
        return (
          <div key={iso} className="p-3">
            <p className={cx("text-xs font-semibold mb-1.5", isToday ? "text-accent-600" : "text-gray-400")}>
              {d.toLocaleDateString(appLocale(), { weekday: "long", day: "2-digit", month: "short" })}
              {isToday && " · Today"}
            </p>
            <div className="space-y-1">
              {sortEntries(byDate.get(iso) ?? []).map((e) => {
                const style = entryStyle(e);
                // Listed ONCE, with its range where a timed entry shows its
                // time (CAL-BARS-1).
                const aside = isSpan(e) ? spanLabel(e, { day: "numeric", month: "short" }) : e.time;
                return (
                  <EntryLink key={e.id} entry={e} className="flex items-start gap-2.5 py-1 hover:bg-gray-100 rounded-lg px-1">
                    <span className={`w-2 h-2 rounded-full mt-1.5 flex-shrink-0 ${style.dot}`} title={style.label} />
                    <div className="min-w-0 flex-1">
                      <p className="text-sm text-gray-800 break-words">{e.title}</p>
                      {e.subtitle && <p className="text-xs text-gray-400 break-words">{e.subtitle}</p>}
                    </div>
                    {aside && <span className="text-xs text-gray-400 shrink-0 tabular-nums">{aside}</span>}
                  </EntryLink>
                );
              })}
            </div>
          </div>
        );
      })}
    </ScrollArea>
  );
}

// ── Widget ────────────────────────────────────────────────────────────────────

const VIEWS: { value: View; label: string }[] = [
  { value: "month", label: "Month" },
  { value: "week", label: "Week" },
  { value: "list", label: "List" },
];

// The aggregated calendar. Like the task manager this is a dashboard widget and
// not a route; 14-B dropped its page title and moved the view switch into the
// card header, where every widget keeps its controls.
//
// defaultView: the calendar-widget setting (dashboard customize) — the URL
// param still wins so in-session view switches stick while navigating.
export default function CalendarPage({ defaultView = "month", span = 2 }: { defaultView?: View; span?: 1 | 2 }) {
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const view = (params.get("view") as View) ?? defaultView;
  const picked = params.get("date") ? fromISO(params.get("date")!) : null;
  const anchor = picked ?? new Date();
  const shift = Number(params.get("shift") ?? 0) || 0;
  // §7b's rule is "seven columns need roughly 100px each"; this used to encode
  // it as `span === 1`, which was a fine PROXY on a desktop — a half-width tile
  // was about 500px and a full one about 1000. On a phone the proxy breaks: a
  // full-width widget is 335px, so the week rendered seven 31px columns in
  // which even the word "Mon" (31px) did not fit its 11px cell. Ask the
  // viewport as well, since 7 x 100 plus gaps lands just about at `md`.
  const isMobile = useIsMobile();
  const compact = span === 1 || isMobile;

  const win = useMemo(() => calendarWindow(picked, shift), [picked, shift]);

  const [rangeStart, rangeEnd] = useMemo(() => {
    if (view === "week") {
      const ws = startOfWeek(anchor);
      return [ws, addDays(ws, 6)];
    }
    // Month and list both follow the window on screen — including a nudged
    // one, which the old fixed six-week range would have cut in half.
    return [win.start, win.end];
  }, [view, anchor, win]);

  const { data, isLoading, error } = useQuery<CalendarOut>({
    queryKey: ["calendar", "range", toISO(rangeStart), toISO(rangeEnd)],
    queryFn: () => api.get("/calendar", { params: { start: toISO(rangeStart), end: toISO(rangeEnd) } }).then((r) => r.data),
  });

  // Session 12: the backend gates each calendar LAYER on its own module, so a
  // user without Staff never receives an absence. Advertising it in the legend
  // anyway would describe a colour they can never see.
  const legendTypes = useMemo(
    () =>
      (Object.keys(CALENDAR_TYPE_STYLE) as CalendarEntryType[]).filter((t) => {
        if (t === "absence" || t === "work_anniversary") return can("staff");
        if (t === "booking" || t === "checklist") return can("rentals");
        if (t === "birthday") return can("contacts");
        if (t === "external") return false; // each calendar has its own entry
        return true; // task, holiday — the dashboard's own layers
      }),
    [can]
  );

  // Grid views: single-day entries by day, multi-day ones as bars (laid out
  // per week row). List view: everything by day, a bar under its first day on
  // screen, so it is listed once.
  const rangeStartISO = toISO(rangeStart);
  const { grid, listByDate } = useMemo(() => {
    const singles = new Map<string, CalendarEntry[]>();
    const spanEntries: CalendarEntry[] = [];
    const listByDate = new Map<string, CalendarEntry[]>();
    const push = (map: Map<string, CalendarEntry[]>, key: string, e: CalendarEntry) => {
      const list = map.get(key) ?? [];
      list.push(e);
      map.set(key, list);
    };
    for (const e of data?.entries ?? []) {
      if (isSpan(e)) {
        spanEntries.push(e);
        push(listByDate, listDate(e, rangeStartISO), e);
      } else {
        push(singles, e.entry_date, e);
        push(listByDate, e.entry_date, e);
      }
    }
    return { grid: { singles, spanEntries }, listByDate };
  }, [data, rangeStartISO]);

  function setView(v: View) {
    setParams((p) => { p.set("view", v); return p; });
  }
  // A month step puts the window on a month, "Today" back to the weeks ahead.
  function navigate(dir: -1 | 0 | 1) {
    setParams((p) => {
      p.delete("shift");
      if (dir === 0) { p.delete("date"); return p; }
      const next = view === "week" ? addDays(anchor, dir * 7) : stepMonth(win, dir);
      p.set("date", toISO(next));
      return p;
    });
  }
  /** Pan the month window by two weeks, for a look across the month edge. */
  function nudge(dir: -1 | 1) {
    setParams((p) => {
      const next = shift + dir * NUDGE_WEEKS;
      if (next === 0) p.delete("shift"); else p.set("shift", String(next));
      return p;
    });
  }

  const title = view === "week"
    ? `${startOfWeek(anchor).toLocaleDateString(appLocale(), { day: "2-digit", month: "short" })} to ${addDays(startOfWeek(anchor), 6).toLocaleDateString(appLocale(), { day: "2-digit", month: "short", year: "numeric" })}`
    : windowTitle(win, appLocale());
  // MOB-1: "Dec 26" on the phone row. This widget's view switch already sits in
  // the card header rather than in the toolbar, so there is nothing to move out
  // of the row here — only the title to shorten.
  const titleShort = view === "week" ? title : windowTitleShort(win, appLocale());

  return (
    <WidgetCard
      title="Calendar"
      actions={
        compact ? (
          <QuietSelect value={view} options={VIEWS} onChange={(v) => setView(v as View)} ariaLabel="Calendar view" />
        ) : (
          <Segmented value={view} options={VIEWS} onChange={setView} size="sm" ariaLabel="Calendar view" />
        )
      }
    >
      <div className="space-y-3">
        <CalendarToolbar
          title={title}
          titleShort={titleShort}
          onPrev={() => navigate(-1)}
          onNext={() => navigate(1)}
          onToday={() => navigate(0)}
          onNudge={view === "month" ? nudge : undefined}
        />
        <div className="flex items-center gap-x-3 gap-y-1 text-xs text-gray-400 flex-wrap">
          {legendTypes.map((t) => (
            <span key={t} className="inline-flex items-center gap-1 whitespace-nowrap">
              <span className={`w-1.5 h-1.5 rounded-full ${CALENDAR_TYPE_STYLE[t].dot}`} />
              {t === "booking" ? "Booking (unit colour)" : CALENDAR_TYPE_STYLE[t].label}
            </span>
          ))}
          {data?.calendars.map((c) => (
            <span key={`calendar-${c.id}`} className="inline-flex items-center gap-1 min-w-0">
              <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${isCalendarColor(c.color) ? CALENDAR_COLOR_STYLE[c.color].dot : CALENDAR_TYPE_STYLE.external.dot}`} />
              <span className="truncate max-w-48">{c.name}</span>
              {c.failing && <span className="text-amber-700 whitespace-nowrap">(not readable)</span>}
            </span>
          ))}
          {data?.calendars.length === 0 && (
            <Link to="/settings/profile" className="text-gray-400 hover:text-accent-600 hover:underline whitespace-nowrap">
              Add a calendar
            </Link>
          )}
        </div>

        {isLoading && <WidgetNote>Loading…</WidgetNote>}
        {error && <p className="text-sm text-red-500 py-12 text-center">Failed to load calendar.</p>}

        {!isLoading && !error && (
          <>
            {view === "month" && <MonthView win={win} data={grid} compact={compact} />}
            {view === "week" && <WeekView anchor={anchor} data={grid} compact={compact} />}
            {view === "list" && <ListView byDate={listByDate} />}
          </>
        )}
      </div>
    </WidgetCard>
  );
}
