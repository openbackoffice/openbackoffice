import { useMemo, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Calendar, dateFnsLocalizer, View, Views, type EventWrapperProps } from "react-big-calendar";
import {
  format, parse, startOfWeek, getDay, addDays, differenceInCalendarDays,
} from "date-fns";
import { enZA } from "date-fns/locale";
import { api } from "@/lib/api";
import type { Booking, Property } from "@/lib/types";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import { Card, EmptyState, FilterSheet, Modal, Segmented, Select, buttonClass } from "@/components/ui";
import { readableOn } from "@/lib/readableOn";
import { BookingStatusBadge } from "@/components/rentals/BookingsTab";
import { formatDate } from "@/lib/staffFormat";
import { BED_SETUP_LABELS, BOOKING_SOURCE_LABELS, bedsLine, hhmm, shortName, unitShort } from "@/lib/rentalsFormat";
import { unitHex } from "@/lib/calendarColors";
import { makeStaysAgenda, type StayEvent } from "@/components/rentals/StaysAgenda";
import { calendarEnd, stayInsets } from "@/lib/stayGeometry";
import { MonthGrid, type MonthBar } from "@/components/calendar/MonthGrid";
import { CalendarLegend, CalendarToolbar } from "@/components/calendar/CalendarToolbar";
import {
  NUDGE_WEEKS, calendarWindow, fromISO, stepMonth, toISO, windowTitle, windowTitleShort,
} from "@/lib/monthWindow";
import { useAppliedTheme } from "@/lib/useAppearance";
import { useIsMobile } from "@/lib/useIsMobile";
import { THEMES, hexToRgb, rgbToHex } from "@/lib/themeMath";
import { appLocale } from "@/lib/regional";
import "react-big-calendar/lib/css/react-big-calendar.css";
import "@/styles/calendar-theme.css";

// Occupancy across BOTH companies (the module is cross-tenant by design).
// Colour discriminates the property; blocked entries are grey.
//
// CAL-DENSE-1 (2026-12-09): the MONTH is our own grid now (components/
// calendar/MonthGrid) — react-big-calendar sizes 4 to 6 week rows into one
// fixed height, which on three simultaneous bookings left "+2 more" and, in
// the popup behind it, a turnover that read as a double booking. Week and
// Agenda are still the library's; both wear the app's toolbar instead of
// `rbc-toolbar`, so all three views navigate the same way.

const BLOCKED_COLOR = "#6b7078"; // neutral slate — deliberately outside the property palette

const localizer = dateFnsLocalizer({
  format,
  parse,
  startOfWeek: () => startOfWeek(new Date(), { weekStartsOn: 1 }),
  getDay,
  locales: { "en-ZA": enZA },
});

type PageView = "month" | "week" | "agenda";

const VIEWS: { value: PageView; label: string }[] = [
  { value: "month", label: "Month" },
  { value: "week", label: "Week" },
  { value: "agenda", label: "Agenda" },
];

/** Days the agenda lists — `makeStaysAgenda`'s own page length. */
const AGENDA_DAYS = 30;

interface CalendarEvent extends StayEvent {
  title: string;
  allDay: boolean;
}

// "2026-08-09" via new Date() is UTC midnight — 02:00 local (SAST), which
// painted an extra day (the operator’s 2026-07-19 find on the absence calendar).
// Parsing the parts pins the date to local midnight.
function localDate(iso: string): Date {
  return fromISO(iso);
}

function guestOf(b: Booking): string {
  if (b.status === "blocked") return b.ical_summary || "Blocked";
  // RENT-FIN-3: the bed answer rides on the bar once the guest gave one.
  const beds = b.bed_can_be_split && b.bed_setup ? ` (${BED_SETUP_LABELS[b.bed_setup]})` : "";
  return `${b.guest_name || "booked"}${beds}`;
}

/** The same stay in the width a one-night bar has: "SSS · Iain H.". */
function shortTitle(b: Booking): string {
  const who = b.status === "blocked" ? (b.ical_summary || "Blocked") : shortName(b.guest_name) || "booked";
  return `${unitShort(b.property_name)} · ${who}`;
}

/** What this stay does on the day the sheet was opened.
 *
 *  the operator, 2026-12-09: two Sea Side bookings sat under Monday 21 Dec and read
 *  as a double booking. They were a turnover — one guest leaving in the
 *  morning, the next arriving in the afternoon — and the list said nothing
 *  about it, because the library's popup draws whole-day entries and drops
 *  the half-day ends the bars have. Spelling it out is the fix. */
function dayNote(b: Booking, dayISO: string): string {
  const parts: string[] = [];
  if (b.check_in === dayISO) {
    parts.push(b.status === "blocked" ? "Blocked from today" : `Arrives ${hhmm(b.arrival_time_effective)}`);
  }
  if (b.check_out === dayISO) {
    parts.push(b.status === "blocked" ? "Block ends today" : `Leaves ${hhmm(b.departure_time_effective)}`);
  }
  if (parts.length === 0) {
    parts.push(`${formatDate(b.check_in)} → ${formatDate(b.check_out)} · ${b.nights} night${b.nights === 1 ? "" : "s"}`);
  }
  return parts.join(" · ");
}

// check_out is EXCLUSIVE (departure day), so the library gets the NIGHTS and
// two stays back to back on one unit do not overlap for its row packer. The
// half days are drawn by StayBar below; calendarEnd only adds the Monday a
// checkout morning would otherwise have no row for.
function toEvent(b: Booking): CalendarEvent {
  return {
    kind: "stay",
    title: `${b.property_name ?? "?"}, ${guestOf(b)}`,
    start: localDate(b.check_in),
    end: calendarEnd(localDate(b.check_out)),
    allDay: true,
    booking: b,
  };
}

/** The gap left between a bar's half-day edge and the next stay's, so two
 *  stays of the same unit (same colour) still read as two on turnover day. */
const TURNOVER_GAP_PX = 2;

/** Props react-big-calendar passes an event wrapper in a day row. The typings
 *  only describe the time grid's; EventCell adds these three. */
type StayBarProps = EventWrapperProps<CalendarEvent> & {
  type?: "date" | "time";
  slotStart?: Date;
  slotEnd?: Date;
  children?: ReactNode;
};

/** Pulls a stay's bar to noon of check-in and noon of check-out (the operator,
 *  2026-11-11). Only in a full week row: the week grid's timed blocks are
 *  left alone. */
function StayBar({ event, type, slotStart, slotEnd, children }: StayBarProps) {
  if (type !== "date" || event.kind !== "stay" || !slotStart || !slotEnd
      || differenceInCalendarDays(slotEnd, slotStart) < 6) {
    return <>{children}</>;
  }
  const insets = stayInsets(
    localDate(event.booking.check_in), localDate(event.booking.check_out), event.end, slotStart,
  );
  if (!insets) return <>{children}</>;
  const gapLeft = insets.startsInside ? TURNOVER_GAP_PX : 0;
  const gapRight = insets.endsInside ? TURNOVER_GAP_PX : 0;
  return (
    <div style={{
      marginLeft: `calc(${insets.left}% + ${gapLeft}px)`,
      marginRight: `calc(${insets.right}% + ${gapRight}px)`,
    }}>
      {children}
    </div>
  );
}

/** "15:00:00" on a calendar day → a Date at that local time. */
function at(day: Date, hhmmss: string): Date {
  const [h, m] = hhmmss.split(":").map(Number);
  return new Date(day.getFullYear(), day.getMonth(), day.getDate(), h, m);
}

/** HK-1b: the check-in and check-out moments as timed one-hour blocks for the
 *  week grid. Only for stays — an owner block has no arrival. */
function toTimedEvents(b: Booking): CalendarEvent[] {
  if (b.status === "blocked") return [];
  const arrive = at(localDate(b.check_in), b.arrival_time_effective);
  const leave = at(localDate(b.check_out), b.departure_time_effective);
  const name = `${b.property_name ?? "?"}, ${guestOf(b)}`;
  return [
    { kind: "in", title: `In ${hhmm(b.arrival_time_effective)} · ${name}`, start: arrive,
      end: new Date(arrive.getTime() + 3_600_000), allDay: false, booking: b },
    { kind: "out", title: `Out ${hhmm(b.departure_time_effective)} · ${name}`, start: leave,
      end: new Date(leave.getTime() + 3_600_000), allDay: false, booking: b },
  ];
}

/** The week grid's window (the operator: "beginnt bei 8am und hört bei 5pm auf"),
 *  stretched only when an agreed time lies outside it, so a 07:00 departure
 *  is never cut off. */
function gridWindow(events: CalendarEvent[]): { min: Date; max: Date } {
  let first = 8;
  let last = 17;
  for (const e of events) {
    if (e.allDay) continue;
    first = Math.min(first, e.start.getHours());
    last = Math.max(last, e.end.getHours() + (e.end.getMinutes() ? 1 : 0));
  }
  const max = last >= 24 ? new Date(1970, 0, 1, 23, 59) : new Date(1970, 0, 1, last, 0);
  return { min: new Date(1970, 0, 1, first, 0), max };
}

export default function BookingCalendarPage() {
  const [params, setParams] = useSearchParams();
  const propertyFilter = params.get("property") ? Number(params.get("property")) : null;
  const statusFilter = params.get("status") ?? "";
  const view = (params.get("view") as PageView) ?? "month";
  const shift = Number(params.get("shift") ?? 0) || 0;
  const picked = params.get("date") ? localDate(params.get("date")!) : null;
  const anchor = picked ?? new Date();
  const [selected, setSelected] = useState<Booking | null>(null);
  const isMobile = useIsMobile();

  function setParam(key: string, value: string | null) {
    setParams((p) => { if (value) p.set(key, value); else p.delete(key); return p; });
  }

  /** A month move puts the window on a month, "Today" back to the weeks ahead. */
  function goTo(date: Date | null) {
    setParams((p) => {
      p.delete("shift");
      if (date) p.set("date", toISO(date)); else p.delete("date");
      return p;
    });
  }

  const win = useMemo(() => calendarWindow(picked, shift), [picked, shift]);
  const weekStart = useMemo(() => startOfWeek(anchor, { weekStartsOn: 1 }), [anchor]);

  // The data window follows what is on screen — including a nudged month,
  // which the old fixed "anchor month ± 7 days" did not cover.
  const [windowFrom, windowTo] = useMemo(() => {
    if (view === "week") return [addDays(weekStart, -1), addDays(weekStart, 7)];
    if (view === "agenda") return [addDays(anchor, -1), addDays(anchor, AGENDA_DAYS + 1)];
    return [addDays(win.start, -1), addDays(win.end, 1)];
  }, [view, win, weekStart, anchor]);

  const { data: bookings = [], isLoading, isError } = useQuery<Booking[]>({
    queryKey: ["bookings-calendar", toISO(windowFrom), toISO(windowTo)],
    queryFn: () =>
      api.get("/bookings", {
        params: { date_from: toISO(windowFrom), date_to: toISO(windowTo) },
      }).then((r) => r.data),
  });

  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });
  // GS-2: each unit's colour comes from its master data (own → building →
  // automatic, decided by the backend), like the keys the guests get.
  const colorOf = useMemo(
    () => new Map(properties.map((p) => [p.id, unitHex(p.calendar_color_effective, p.id)])),
    [properties],
  );

  const shown = useMemo(
    () =>
      bookings
        .filter((b) => b.status !== "cancelled")
        .filter((b) => (propertyFilter ? b.property_id === propertyFilter : true))
        .filter((b) => (statusFilter ? b.status === statusFilter : true)),
    [bookings, propertyFilter, statusFilter],
  );

  const fillOf = useMemo(
    () => (b: Booking) =>
      b.status === "blocked" ? BLOCKED_COLOR : (colorOf.get(b.property_id) ?? unitHex(null, b.property_id)),
    [colorOf],
  );

  // A stay that is over is paler. The FILL is, with its label chosen for the paler
  // one: lowered opacity took both, and the guest's name was 2.3 to 3.6 : 1 on all
  // eight colours (2027-01-02).
  const { card } = THEMES[useAppliedTheme()].surfaces;
  const barOf = useMemo(
    () => (b: Booking) => {
      const fill = fillOf(b);
      if (b.status !== "completed") return fill;
      const under = hexToRgb(card);
      return rgbToHex(hexToRgb(fill).map((v, i) => v * 0.65 + under[i] * 0.35));
    },
    [fillOf, card],
  );

  // The timed check-in/out blocks belong to the week grid only; in the month
  // they would double every stay.
  const events = useMemo<CalendarEvent[]>(
    () => (view === "week" ? [...shown.map(toEvent), ...shown.flatMap(toTimedEvents)] : shown.map(toEvent)),
    [shown, view],
  );

  // The month grid's bars: half a day in at check-in, half a day out at
  // check-out, one lane per unit wherever the lane is free.
  const bars = useMemo<MonthBar[]>(
    () =>
      shown.map((b) => {
        const color = barOf(b);
        return {
          id: String(b.id),
          start: b.check_in,
          end: b.check_out,
          startHalf: true,
          endHalf: true,
          groupKey: `property-${b.property_id}`,
          rank: b.status === "blocked" ? 1 : 0,
          sortKey: b.property_name ?? "",
          label: `${b.property_name ?? "?"}, ${guestOf(b)}`,
          shortLabel: shortTitle(b),
          detail: `${b.property_name ?? "?"}, ${guestOf(b)}`,
          note: (day: string) => dayNote(b, day),
          style: {
            backgroundColor: color,
            // Derived from the fill — see readableOn. A fixed white failed AA
            // on most slots of the property palette.
            color: readableOn(color),
          },
          onClick: () => setSelected(b),
        };
      }),
    [shown, barOf],
  );

  const { min, max } = useMemo(() => gridWindow(events), [events]);
  // A new component type per colour lookup, not per render: a fresh type on
  // every render would remount the list whenever a filter changes.
  const StaysAgenda = useMemo(() => makeStaysAgenda(fillOf), [fillOf]);

  const legend = useMemo(
    () => [
      ...properties.map((p) => ({
        key: String(p.id),
        color: unitHex(p.calendar_color_effective, p.id),
        label: p.name,
      })),
      { key: "blocked", color: BLOCKED_COLOR, label: "Blocked" },
    ],
    [properties],
  );

  const locale = appLocale();
  const title =
    view === "month"
      ? windowTitle(win, locale)
      : view === "week"
        ? `${weekStart.toLocaleDateString(locale, { day: "2-digit", month: "short" })} to ${addDays(weekStart, 6).toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" })}`
        : `${anchor.toLocaleDateString(locale, { day: "2-digit", month: "short" })} to ${addDays(anchor, AGENDA_DAYS - 1).toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" })}`;
  // The phone row's spelling of the same window (MOB-1). Only the month view
  // has a shorter honest form; a week or an agenda window is two dates either
  // way, and dropping one would leave a label that does not say what it shows.
  const titleShort = view === "month" ? windowTitleShort(win, locale) : title;

  // What the closed sheet has to admit to (MOB-1). The VIEW is deliberately not
  // counted: the toolbar's window title already says which view you are in, and
  // a badge that reads "2" for "month, all properties, all statuses" would make
  // the default state look filtered.
  const activeFilterCount = (propertyFilter ? 1 : 0) + (statusFilter ? 1 : 0);

  /** Pan the month window by two weeks; back on the month, the param goes. */
  function nudge(direction: -1 | 1) {
    const next = shift + direction * NUDGE_WEEKS;
    setParam("shift", next === 0 ? null : String(next));
  }

  function step(direction: -1 | 1) {
    if (view === "month") return goTo(stepMonth(win, direction));
    const days = view === "week" ? 7 : AGENDA_DAYS;
    goTo(addDays(view === "week" ? weekStart : anchor, direction * days));
  }

  return (
    <RentalsShell
      actions={
        <>
          {/* HK-1: the Monday sheet, with a QR per stay. CAL-DENSE-1: the
              month plan, one row per unit, for the wall. */}
          <Link to="/print/rentals-week" className={buttonClass("secondary")}>Week sheet</Link>
          <Link
            to={`/print/rentals-month?start=${toISO(win.start)}&weeks=${win.weeks.length}`}
            className={buttonClass("secondary")}
          >
            Month sheet
          </Link>
        </>
      }
    >
      {/* Filters (in URL) */}
      {/* `data-chrome` so the audit's chrome-share check counts this row as
          controls rather than as content (23-C). It is marked HERE rather than
          sniffed from the class names in the script: what counts as chrome is a
          fact about this row, and a measurement that guesses from styling goes
          stale the first time the styling changes.

          ⚠️ It was missing until MOB-1, and the number it produced was the
          flattering one: the legend disclosure inside this row has text of its
          own, so it qualified as "the first content box" and `/rentals/calendar`
          reported a chrome share of 0.23 while 191px of this screen was still
          chrome below it. */}
      <div data-chrome="filters" className="flex items-start gap-3 flex-wrap">
        {/* MOB-1: below `md` the two selects, the view switch and the legend all
            live behind one "View and filters" pill. The sheet is named for what
            is in it — the view switch is not a filter, and it is in here
            because the calendar toolbar is the one row that must stay a row
            (see `viewSwitch` in `CalendarToolbar`). Above `md` the row is
            byte-identical to what it was. */}
        <FilterSheet title="View and filters" activeCount={activeFilterCount}>
          <Select
            dense
            value={propertyFilter ?? ""}
            onChange={(e) => setParam("property", e.target.value || null)}
            aria-label="Filter by property"
          >
            <option value="">All properties</option>
            {properties.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </Select>
          <Select
            dense
            value={statusFilter}
            onChange={(e) => setParam("status", e.target.value || null)}
            aria-label="Filter by status"
          >
            <option value="">All statuses</option>
            <option value="confirmed">Confirmed</option>
            <option value="blocked">Blocked</option>
            <option value="completed">Completed</option>
          </Select>
          {/* Phone only: above `md` the toolbar renders the same control in its
              own row, and mounting it twice would give the screen two switches
              with one state. */}
          <span className="md:hidden">
            <Segmented
              value={view}
              options={VIEWS}
              onChange={(v) => setParam("view", v === "month" ? null : v)}
              size="sm"
              ariaLabel="Calendar view"
            />
          </span>
          <div className="md:ml-auto">
            <CalendarLegend items={legend} />
          </div>
        </FilterSheet>
      </div>

      {!isMobile && (
        <p className="text-xs text-gray-400">
          Both companies, one calendar. A bar starts in the afternoon of check-in and ends in the morning of
          check-out, so a turnover shows as two bars meeting on the same day and a free night as a gap.
          Overlapping bars on one property mean a double booking to resolve.
        </p>
      )}

      {isError ? (
        <EmptyState title="Could not load bookings." hint="Check your connection and try reloading." />
      ) : (
        <Card className="p-4 space-y-3">
          <CalendarToolbar
            title={title}
            titleShort={titleShort}
            onPrev={() => step(-1)}
            onNext={() => step(1)}
            onToday={() => goTo(null)}
            onNudge={view === "month" ? nudge : undefined}
            viewSwitch={
              <Segmented
                value={view}
                options={VIEWS}
                onChange={(v) => setParam("view", v === "month" ? null : v)}
                size="sm"
                ariaLabel="Calendar view"
              />
            }
          />

          <div className={isLoading ? "opacity-50" : ""}>
            {view === "month" ? (
              <MonthGrid
                window={win}
                bars={bars}
                compact={isMobile}
                emptyNote="No stays in this window."
              />
            ) : (
              <div style={{ height: 640 }}>
                <Calendar
                  localizer={localizer}
                  events={events}
                  startAccessor="start"
                  endAccessor="end"
                  views={{ week: true, agenda: StaysAgenda }}
                  min={min}
                  max={max}
                  // 24-hour clock like every time on the booking ("15:00"), and no
                  // "3:00 PM – 4:00 PM" before a block whose title already says
                  // "In 15:00" — the hour block is a marker, not a duration.
                  formats={{
                    timeGutterFormat: "HH:mm",
                    eventTimeRangeFormat: () => "",
                  }}
                  view={view === "week" ? Views.WEEK : ("agenda" as View)}
                  date={anchor}
                  onView={(v) => setParam("view", v)}
                  onNavigate={(d) => setParam("date", format(d, "yyyy-MM-dd"))}
                  popup
                  // The app's own toolbar drives every view (CAL-DENSE-1), so
                  // the library's would be a second set of the same controls.
                  components={{ eventWrapper: StayBar, toolbar: () => null }}
                  onSelectEvent={(ev: CalendarEvent) => setSelected(ev.booking)}
                  eventPropGetter={(ev: CalendarEvent) => {
                    const color = barOf(ev.booking);
                    // HK-1b: a check-in/out at the house rule is an OUTLINE (it is
                    // the default, not an agreement); an agreed time is solid.
                    // Outline rather than lowered opacity, which would drop the
                    // label below AA.
                    const agreed = ev.kind === "in"
                      ? ev.booking.arrival_time != null
                      : ev.booking.departure_time != null;
                    if (ev.kind !== "stay" && !agreed) {
                      return {
                        style: {
                          backgroundColor: "var(--card-raised)",
                          color: "var(--fg)",
                          border: `2px dashed ${color}`,
                        },
                      };
                    }
                    return {
                      style: {
                        backgroundColor: color,
                        color: readableOn(color),
                        border: `1px solid ${color}`,
                        // No fontSize here. It used to say "12px", which is a
                        // literal and therefore the one thing the 14-D text scale
                        // cannot grow. The size belongs to `.rbc-event` in
                        // calendar-theme.css, in rem.
                      },
                    };
                  }}
                />
              </div>
            )}
          </div>
        </Card>
      )}

      {/* Detail popup */}
      {selected && (
        <Modal title={selected.property_name} onClose={() => setSelected(null)}>
          <dl className="space-y-2 text-sm">
            {selected.status !== "blocked" && (
              <div className="flex justify-between"><dt className="text-gray-400">Guest</dt>
                <dd className="text-gray-900">{selected.guest_name ?? "Unknown"}</dd>
              </div>
            )}
            <div className="flex justify-between"><dt className="text-gray-400">Dates</dt>
              <dd className="text-gray-900">{formatDate(selected.check_in)} → {formatDate(selected.check_out)}</dd>
            </div>
            <div className="flex justify-between"><dt className="text-gray-400">Nights</dt>
              <dd className="text-gray-900 tabular-nums">{selected.nights}</dd>
            </div>
            {selected.status !== "blocked" && selected.bed_can_be_split && (
              <div className="flex justify-between"><dt className="text-gray-400">Beds</dt>
                <dd className="text-gray-900">{bedsLine(selected.bed_setup).replace("Beds: ", "")}</dd>
              </div>
            )}
            <div className="flex justify-between"><dt className="text-gray-400">Source</dt>
              <dd className="text-gray-900">{BOOKING_SOURCE_LABELS[selected.source]}</dd>
            </div>
            <div className="flex justify-between"><dt className="text-gray-400">Status</dt>
              <dd><BookingStatusBadge status={selected.status} /></dd>
            </div>
          </dl>
          <Link
            to={`/rentals/bookings/${selected.id}`}
            className="block text-center text-sm text-accent-500 hover:underline pt-3"
          >
            Open booking →
          </Link>
        </Modal>
      )}
    </RentalsShell>
  );
}
