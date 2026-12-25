import type { CalendarEntry, CalendarEntryType } from "@/lib/types";
import { CALENDAR_COLOR_STYLE, isCalendarColor } from "@/lib/calendarColors";

// Shared colour scheme for the aggregated calendar, used by both the Cockpit
// summary and the full Calendar page so the two never drift apart.
export const CALENDAR_TYPE_STYLE: Record<CalendarEntryType, { dot: string; text: string; pill: string; label: string }> = {
  birthday: { dot: "bg-pink-400", text: "text-pink-700", pill: "bg-pink-50 text-pink-700 border-pink-200", label: "Birthday" },
  // follow_up was removed in Session 10 — follow-ups are tasks now and render
  // through the task style.
  // GS-2: bookings now wear their unit's colour (lib/calendarColors.ts), and
  // the operator’s three are green, red and blue, so task and absence moved off sky
  // and rose ("einfach eine andere Farbe, egal welche"). Indigo was tried and
  // dropped after the screenshots: next to Google's violet it read as one
  // colour. Orange is also the AUTOMATIC colour of some units (id % 8 == 1);
  // a unit that should not look like a task gets a colour of its own.
  task: { dot: "bg-orange-400", text: "text-orange-700", pill: "bg-orange-50 text-orange-700 border-orange-200", label: "Task" },
  absence: { dot: "bg-slate-400", text: "text-slate-700", pill: "bg-slate-50 text-slate-700 border-slate-200", label: "Absent" },
  // Teal rather than a shade of the birthday pink: the two layers sit side by
  // side and answer different questions ("wish them well" vs "they have been
  // here five years"), so telling them apart at a glance is the point.
  work_anniversary: { dot: "bg-teal-400", text: "text-teal-700", pill: "bg-teal-50 text-teal-700 border-teal-200", label: "Anniversary" },
  // Neutral here: a booking entry takes its unit's colour (`entryStyle`); this
  // is only the legend and the fallback for an entry without a colour.
  // The legend dot is a RING, not a fill: a grey fill would read as absent.
  booking: { dot: "border border-gray-500", text: "text-gray-700", pill: "bg-gray-50 text-gray-700 border-gray-200", label: "Booking" },
  checklist: { dot: "bg-lime-500", text: "text-lime-700", pill: "bg-lime-50 text-lime-700 border-lime-300", label: "Checklist" },
  holiday: { dot: "bg-amber-400", text: "text-amber-700", pill: "bg-amber-50 text-amber-700 border-amber-200", label: "Holiday" },
  // Like a booking: the entry wears its own calendar's colour, this is the fallback.
  external: { dot: "bg-violet-400", text: "text-violet-700", pill: "bg-violet-50 text-violet-700 border-violet-200", label: "Calendar" },
};

/** The style of ONE entry: its layer's, except a booking, which wears the
 *  colour of its unit (GS-2), and an external entry, which wears its
 *  calendar's colour and name (CAL-MULTI). */
export function entryStyle(entry: CalendarEntry): { dot: string; pill: string; label: string } {
  const base = CALENDAR_TYPE_STYLE[entry.type];
  if ((entry.type === "booking" || entry.type === "external") && isCalendarColor(entry.color)) {
    const own = CALENDAR_COLOR_STYLE[entry.color];
    return { dot: own.dot, pill: own.pill, label: entry.calendar_name ?? base.label };
  }
  return base;
}

export function isExternalLink(link: string): boolean {
  return link.startsWith("http");
}

export function sortEntries(entries: CalendarEntry[]): CalendarEntry[] {
  return [...entries].sort((a, b) => {
    if (a.entry_date !== b.entry_date) return a.entry_date < b.entry_date ? -1 : 1;
    return (a.time ?? "00:00").localeCompare(b.time ?? "00:00");
  });
}
