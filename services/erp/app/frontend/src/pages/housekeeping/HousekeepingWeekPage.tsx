import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { HousekeepingPlan, HousekeepingStay } from "@/lib/types";
import { QrTile, StayWhen, WeekSheetFrame } from "@/components/rentals/weekSheet";

/** Housekeeping's Monday sheet (HK-2): the office sheet without contacts,
 *  channel and open amounts. The API behind it does not send them, so there is
 *  nothing here to hide.
 *
 *  Unlike the office sheet it is also read on a phone, so the columns stack on a
 *  narrow screen, and the checklist QR is a link: a phone cannot scan itself. */

function StayRow({ stay, week }: { stay: HousekeepingStay; week: HousekeepingPlan }) {
  return (
    <section
      className={
        "grid grid-cols-1 sm:grid-cols-[14rem_minmax(0,1fr)_auto] print:grid-cols-[14rem_minmax(0,1fr)_auto] " +
        "gap-3 sm:gap-4 print:gap-4 py-3 border-t border-black/40 break-inside-avoid"
      }
    >
      <StayWhen
        stay={stay}
        arrival={{ time: stay.arrival_time_effective, agreed: stay.arrival_time != null }}
        departure={{ time: stay.departure_time_effective, agreed: stay.departure_time != null }}
        week={week}
      />
      <div className="min-w-0 text-sm">
        <p className="font-semibold">
          {stay.guest_name ?? "Guest (no name yet)"}
          {stay.guests_count ? `, ${stay.guests_count} guest${stay.guests_count === 1 ? "" : "s"}` : ""}
        </p>
        {stay.notes && <p className="mt-1 whitespace-pre-line break-words">{stay.notes}</p>}
      </div>
      {stay.checklist_url && (
        <a
          href={stay.checklist_url}
          target="_blank"
          rel="noopener noreferrer"
          className="justify-self-start underline"
          aria-label={`Checklist for ${stay.property_name}`}
        >
          <QrTile value={stay.checklist_url} label="Checklist" />
        </a>
      )}
    </section>
  );
}

export default function HousekeepingWeekPage() {
  const [params, setParams] = useSearchParams();
  const start = params.get("start");

  // Without dates the server answers with this week, in the property's time
  // zone rather than the reader's.
  const { data, isError } = useQuery<HousekeepingPlan>({
    queryKey: ["housekeeping-week", start],
    queryFn: () => api.get("/housekeeping-plan", { params: start ? { start } : {} }).then((r) => r.data),
  });
  const stays = data?.stays.filter((s) => s.status !== "blocked") ?? [];

  return (
    <WeekSheetFrame
      backTo="/housekeeping"
      title="Housekeeping"
      week={data}
      count={stays.length}
      isError={isError}
      footer="Scan or tap “Checklist” to tick the list of a stay. Each link works until three days after check-out."
      onWeek={(monday) => setParams({ start: monday })}
    >
      {data && stays.map((s) => <StayRow key={s.id} stay={s} week={data} />)}
    </WeekSheetFrame>
  );
}
