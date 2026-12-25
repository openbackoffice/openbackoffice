/**
 * The colour tokens a unit carries in the calendars (GS-2, 2026-10-09).
 *
 * the operator: "Wir haben die Schlüssel für die Kunden in drei Farben, dieselben
 * hätte ich gerne im Kalender: Cottage grün, Mountain Side rot, Sea Side blau."
 * The colour is DATA on the unit (`properties.calendar_color`, NI-1), chosen
 * from these eight; the backend decides which one applies (own → building →
 * automatic, `property_tree.calendar_color`) and sends the token.
 *
 * Two renderings per token:
 *  - `hex` fills the booking calendar's bars. These are the validated
 *    categorical set in its fixed order (docs/design-system.md → Data colour);
 *    labels on them come from `readableOn()`.
 *  - `dot` / `pill` are chip classes for the aggregated calendar, on ramps that
 *    are rewritten per theme (tailwind.config.ts), so the label clears AA in
 *    both. `violet` takes the purple ramp because violet was the Google layer;
 *    `aqua` takes cyan because teal is the work anniversary.
 *
 * Class strings are written out in full: Tailwind only ships what it can read.
 * Keys mirror `backend/app/services/property_tree.CALENDAR_COLORS`, same order.
 */
export const CALENDAR_COLORS = ["blue", "orange", "aqua", "yellow", "magenta", "green", "violet", "red"] as const;
export type CalendarColor = (typeof CALENDAR_COLORS)[number];

export const CALENDAR_COLOR_STYLE: Record<CalendarColor, { label: string; hex: string; dot: string; pill: string }> = {
  blue: { label: "Blue", hex: "#3987e5", dot: "bg-blue-400", pill: "bg-blue-50 text-blue-700 border-blue-200" },
  orange: { label: "Orange", hex: "#d95926", dot: "bg-orange-400", pill: "bg-orange-50 text-orange-700 border-orange-200" },
  aqua: { label: "Aqua", hex: "#199e70", dot: "bg-cyan-400", pill: "bg-cyan-50 text-cyan-700 border-cyan-200" },
  yellow: { label: "Yellow", hex: "#c98500", dot: "bg-yellow-400", pill: "bg-yellow-50 text-yellow-700 border-yellow-200" },
  magenta: { label: "Magenta", hex: "#d55181", dot: "bg-fuchsia-400", pill: "bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200" },
  green: { label: "Green", hex: "#008300", dot: "bg-green-400", pill: "bg-green-50 text-green-700 border-green-200" },
  violet: { label: "Violet", hex: "#9085e9", dot: "bg-purple-400", pill: "bg-purple-50 text-purple-700 border-purple-200" },
  red: { label: "Red", hex: "#e66767", dot: "bg-red-400", pill: "bg-red-50 text-red-700 border-red-200" },
};

export function isCalendarColor(value: string | null | undefined): value is CalendarColor {
  return (CALENDAR_COLORS as readonly string[]).includes(value ?? "");
}

/** The bar colour of a unit. Falls back to the id rule the backend also uses,
 *  for the moment between an old cached list and a fresh one. */
export function unitHex(token: string | null | undefined, propertyId: number): string {
  const key = isCalendarColor(token) ? token : CALENDAR_COLORS[propertyId % CALENDAR_COLORS.length];
  return CALENDAR_COLOR_STYLE[key].hex;
}
