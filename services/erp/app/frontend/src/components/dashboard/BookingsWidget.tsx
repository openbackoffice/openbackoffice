import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { formatDate } from "@/lib/staffFormat";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { Badge } from "@/components/ui";
import type { Booking } from "@/lib/types";

type BadgeTone = "success" | "accent" | "neutral";

function stayBadge(b: Booking, todayIso: string): { label: string; tone: BadgeTone } | null {
  if (b.check_in <= todayIso && b.check_out > todayIso) {
    return { label: "In house", tone: "success" };
  }
  if (b.check_in === todayIso) {
    return { label: "Today", tone: "accent" };
  }
  const days = Math.round((new Date(b.check_in).getTime() - new Date(todayIso).getTime()) / 86_400_000);
  if (days > 0 && days <= 7) {
    return { label: `In ${days}d`, tone: "neutral" };
  }
  return null;
}

/** Guests and nights as glyph + count (the operator 2026-07-27: "ideal in
 *  icon-form"). Same 24-box and stroke weight as the sidebar set, so the two
 *  read as siblings of the app's other glyphs. */
function GuestsGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8}
      strokeLinecap="round" strokeLinejoin="round" className="w-3.5 h-3.5 flex-shrink-0" aria-hidden="true">
      <circle cx="12" cy="8" r="3.5" />
      <path d="M5 20c.9-3.4 3.6-5.2 7-5.2s6.1 1.8 7 5.2" />
    </svg>
  );
}

function NightsGlyph() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8}
      strokeLinecap="round" strokeLinejoin="round" className="w-3.5 h-3.5 flex-shrink-0" aria-hidden="true">
      <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z" />
    </svg>
  );
}

// Upcoming stays from the rentals module (real data — sessions 5/6 shipped
// before this widget, so no placeholder needed). Confirmed bookings only:
// blocked rows are owner blocks, not guests.
//
// 14-C: each row is two columns (the operator 2026-07-27 — "Rechte Seite des Widgets
// ist leer, dort infos platzieren"). Left is who and when, right is WHERE the
// stay is (the rental name) with guests and nights as glyph + count. The
// rental name is the right side's headline: with three properties it is the
// fastest way to scan the week.
export default function BookingsWidget() {
  const todayIso = new Date().toISOString().slice(0, 10);
  const { data } = useQuery<Booking[]>({
    queryKey: ["dashboard-bookings"],
    queryFn: () => api.get("/bookings", {
      params: { date_from: todayIso, status: "confirmed" },
    }).then((r) => r.data),
    refetchInterval: 60_000,
  });

  // The list endpoint sorts newest-first for the rentals pages; the widget
  // wants soonest-first.
  const upcoming = (data ?? [])
    .slice()
    .sort((a, b) => a.check_in.localeCompare(b.check_in))
    .slice(0, 5);

  return (
    <WidgetCard title="Upcoming bookings" linkTo="/rentals/calendar" linkLabel="Calendar" scroll>
      {!data ? (
        <WidgetNote>Loading…</WidgetNote>
      ) : upcoming.length === 0 ? (
        <WidgetNote>No upcoming bookings.</WidgetNote>
      ) : (
        <div className="divide-y divide-border">
          {upcoming.map((b) => {
            const badge = stayBadge(b, todayIso);
            return (
              <Link
                key={b.id}
                to={`/rentals/bookings/${b.id}`}
                className="flex items-start gap-3 px-1 py-1.5 rounded hover:bg-gray-100"
              >
                {/* Who and when. */}
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="min-w-0 truncate text-sm text-gray-900">
                      {b.guest_name || b.ical_summary || "(no guest name)"}
                    </span>
                    {b.automation_mode !== "off" && (
                      <span
                        className="text-xs flex-shrink-0"
                        title="Guest emails automated"
                        aria-label="Guest emails automated"
                      >
                        ✉
                      </span>
                    )}
                    {badge && (
                      <Badge tone={badge.tone} className="flex-shrink-0">
                        {badge.label}
                      </Badge>
                    )}
                  </div>
                  {/* No `whitespace-nowrap`: "06 Aug 2026 → 11 Sept 2026" wants
                      215px and gets 173 on a 375px screen, and a date range is
                      the one thing here that reads fine broken after the
                      arrow. Truncating it instead would hide the check-out. */}
                  <div className="text-xs text-gray-500 tabular-nums mt-0.5">
                    {formatDate(b.check_in)} → {formatDate(b.check_out)}
                  </div>
                  {(b.guest_email || b.guest_phone) && (
                    <div className="flex items-center gap-3 mt-0.5 min-w-0">
                      {b.guest_email && (
                        <span className="text-xs text-gray-400 truncate">{b.guest_email}</span>
                      )}
                      {b.guest_phone && (
                        <span className="text-xs text-gray-400 whitespace-nowrap">{b.guest_phone}</span>
                      )}
                    </div>
                  )}
                </div>

                {/* Where, and how big the stay is. */}
                <div className="flex-shrink-0 text-right max-w-[45%]">
                  <div className="text-sm font-medium text-gray-800 truncate">
                    {b.property_name ?? "—"}
                  </div>
                  <div className="flex items-center justify-end gap-3 mt-0.5 text-xs text-gray-500">
                    {b.guests_count != null && (
                      <span
                        className="flex items-center gap-1 tabular-nums"
                        title={`${b.guests_count} guest${b.guests_count === 1 ? "" : "s"}`}
                        aria-label={`${b.guests_count} guest${b.guests_count === 1 ? "" : "s"}`}
                      >
                        <GuestsGlyph />
                        {b.guests_count}
                      </span>
                    )}
                    <span
                      className="flex items-center gap-1 tabular-nums"
                      title={`${b.nights} night${b.nights === 1 ? "" : "s"}`}
                      aria-label={`${b.nights} night${b.nights === 1 ? "" : "s"}`}
                    >
                      <NightsGlyph />
                      {b.nights}
                    </span>
                  </div>
                </div>
              </Link>
            );
          })}
        </div>
      )}
    </WidgetCard>
  );
}
