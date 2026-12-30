import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { formatDayShort } from "@/lib/datetime";
import WidgetCard, { WidgetNote } from "@/components/dashboard/WidgetCard";
import { Badge, ROW, RowList, RowText } from "@/components/ui";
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

// Upcoming stays from the rentals module (real data — sessions 5/6 shipped
// before this widget, so no placeholder needed). Confirmed bookings only:
// blocked rows are owner blocks, not guests.
//
// Who and where on the first line, when on the second (MOB-MAIL). The guest's
// e-mail address and phone number stood here too; they are on the booking, one
// tap away, and nobody planned a week by them.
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
        <RowList>
          {upcoming.map((b) => {
            const badge = stayBadge(b, todayIso);
            return (
              <li key={b.id}>
                <Link to={`/rentals/bookings/${b.id}`} className={ROW}>
                  <RowText
                    title={b.guest_name || b.ical_summary || "(no guest name)"}
                    aside={b.property_name ?? undefined}
                    sub={[
                      `${formatDayShort(b.check_in)} to ${formatDayShort(b.check_out)}`,
                      `${b.nights} night${b.nights === 1 ? "" : "s"}`,
                      b.guests_count != null && `${b.guests_count} guest${b.guests_count === 1 ? "" : "s"}`,
                    ].filter(Boolean).join(" · ")}
                    subAside={badge && <Badge tone={badge.tone}>{badge.label}</Badge>}
                  />
                </Link>
              </li>
            );
          })}
        </RowList>
      )}
    </WidgetCard>
  );
}
