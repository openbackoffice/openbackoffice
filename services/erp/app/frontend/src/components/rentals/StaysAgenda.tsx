import { addDays, format } from "date-fns";
import { Navigate, type NavigateAction } from "react-big-calendar";
import type { Booking } from "@/lib/types";
import { hhmm } from "@/lib/rentalsFormat";

/** The calendar's "Agenda", one row per STAY (HK-1b, the operator 2026-10-16).
 *
 *  The library's agenda repeats a stay once per day and paints the date cell in
 *  the colour of the day's FIRST event, so on 26 Dec Mats (blue) read as part
 *  of Helene (green). Here a stay is one line, grouped by arrival day, the
 *  date stays neutral and the unit colour is a stripe on the row only.
 *
 *  A custom react-big-calendar view: `range`, `navigate` and `title` below let
 *  the library's own toolbar (Today / Back / Next and the view switch) drive
 *  it, so it behaves like the views next to it. 30 days per page, like the
 *  library agenda it replaces. */

const SPAN_DAYS = 30;

export interface StayEvent {
  kind: "stay" | "in" | "out";
  booking: Booking;
  start: Date;
  end: Date;
}

function localDate(iso: string): Date {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}

function dayLabel(d: Date): string {
  return format(d, "EEE d MMM");
}

interface Props {
  date: Date;
  events: StayEvent[];
  onSelectEvent?: (event: StayEvent) => void;
  colorOf: (booking: Booking) => string;
}

function StaysAgendaView({ date, events, onSelectEvent, colorOf }: Props) {
  const from = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const to = addDays(from, SPAN_DAYS);
  const stays = events
    // The booking's own check-out, not e.end: the month view gives a stay that
    // leaves on a Monday one extra day (stayGeometry.calendarEnd), and that
    // day is not a night the guest is in.
    .filter((e) => e.kind === "stay" && localDate(e.booking.check_out) > from && e.start < to)
    .sort((a, b) => a.start.getTime() - b.start.getTime() || (a.booking.property_name ?? "").localeCompare(b.booking.property_name ?? ""));

  // Grouped by arrival day; a stay that began before the window sits under
  // the window's first day as "already there".
  const groups: { label: string; items: StayEvent[] }[] = [];
  for (const stay of stays) {
    const label = stay.start < from ? `Already in on ${dayLabel(from)}` : dayLabel(stay.start);
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.items.push(stay);
    else groups.push({ label, items: [stay] });
  }

  if (groups.length === 0) {
    return <p className="text-sm text-gray-400 py-8 text-center">No stays in these 30 days.</p>;
  }

  return (
    <div className="h-full overflow-y-auto pr-1 space-y-4">
      {groups.map((group) => (
        <section key={group.label}>
          <h3 className="text-xs font-semibold uppercase tracking-wide text-gray-500 mb-1.5">{group.label}</h3>
          <ul className="space-y-1.5">
            {group.items.map((stay) => {
              const b = stay.booking;
              const blocked = b.status === "blocked";
              return (
                <li key={b.id}>
                  <button
                    type="button"
                    onClick={() => onSelectEvent?.(stay)}
                    className="w-full text-left rounded-lg border border-border bg-card-raised hover:border-border-strong pl-3 pr-3 py-2 flex flex-wrap items-baseline gap-x-4 gap-y-0.5 border-l-4"
                    style={{ borderLeftColor: colorOf(b) }}
                  >
                    <span className="text-sm font-medium text-gray-900 min-w-[10rem]">{b.property_name}</span>
                    <span className="text-sm text-gray-700 flex-1 min-w-[8rem]">
                      {blocked ? (b.ical_summary || "Blocked") : (b.guest_name || "Guest (no name yet)")}
                      {!blocked && b.guests_count ? `, ${b.guests_count} guest${b.guests_count === 1 ? "" : "s"}` : ""}
                    </span>
                    <span className="text-sm text-gray-500 tabular-nums">
                      {/* Only an AGREED time is spelled out here: the house
                          rule on every row read as noise (the week grid shows
                          it, faded). */}
                      {dayLabel(localDate(b.check_in))}
                      {!blocked && b.arrival_time != null && `, ${hhmm(b.arrival_time)}`}
                      {" → "}
                      {dayLabel(localDate(b.check_out))}
                      {!blocked && b.departure_time != null && `, ${hhmm(b.departure_time)}`}
                      {` · ${b.nights} night${b.nights === 1 ? "" : "s"}`}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** Bound to the page's colour lookup, then handed to the Calendar as a view. */
export function makeStaysAgenda(colorOf: (booking: Booking) => string) {
  function StaysAgenda(props: Omit<Props, "colorOf">) {
    return <StaysAgendaView {...props} colorOf={colorOf} />;
  }
  StaysAgenda.range = (date: Date) => ({ start: date, end: addDays(date, SPAN_DAYS) });
  StaysAgenda.navigate = (date: Date, action: NavigateAction) => {
    if (action === Navigate.PREVIOUS) return addDays(date, -SPAN_DAYS);
    if (action === Navigate.NEXT) return addDays(date, SPAN_DAYS);
    return date;
  };
  StaysAgenda.title = (date: Date) => `${format(date, "d MMM yyyy")} to ${format(addDays(date, SPAN_DAYS - 1), "d MMM yyyy")}`;
  return StaysAgenda;
}
