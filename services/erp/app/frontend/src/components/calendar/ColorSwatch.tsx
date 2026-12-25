import { CALENDAR_COLOR_STYLE, isCalendarColor } from "@/lib/calendarColors";

/** The little square that shows a calendar colour token. */
export default function ColorSwatch({ token }: { token: string | null | undefined }) {
  if (!isCalendarColor(token)) return null;
  return (
    <span
      aria-hidden="true"
      className="w-3 h-3 rounded-sm inline-block shrink-0"
      style={{ backgroundColor: CALENDAR_COLOR_STYLE[token].hex }}
    />
  );
}
