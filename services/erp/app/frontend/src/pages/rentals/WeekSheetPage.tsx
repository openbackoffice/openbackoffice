import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatMoney } from "@/lib/invoiceFormat";
import type { BedSetup } from "@/lib/types";
import { QrTile, StayWhen, WeekSheetFrame } from "@/components/rentals/weekSheet";

/** The Monday sheet (HK-1, the operator 2026-10-16): every stay that touches the
 *  week, with who, where, how long, how to reach the guest and what is still
 *  open — printed on Monday and pinned up.
 *
 *  Two QR codes per stay: the guest chat (WhatsApp from the number, otherwise
 *  the platform thread) for whoever has to call, and the housekeeping list,
 *  which can be ticked without a login.
 *
 *  Outside the app shell and in plain black on white, like the inventory sheet:
 *  the theme tokens are a screen palette that flips per user, paper does not.
 *  `?start=YYYY-MM-DD` picks the week (its Monday); none means this week. */

interface WeekStay {
  booking_id: number;
  property_id: number;
  property_name: string;
  guest_name: string | null;
  guests_count: number | null;
  guest_phone: string | null;
  guest_email: string | null;
  chat_url: string | null;
  channel: string | null;
  platform_ref: string | null;
  check_in: string;
  check_out: string;
  nights: number;
  arrival_time: string;
  arrival_time_set: boolean;
  departure_time: string;
  departure_time_set: boolean;
  open_amount: string | null;
  currency: string;
  notes: string | null;
  /** RENT-FIN-3: the unit's bed can be split; the guest's answer, if any. */
  bed_can_be_split: boolean;
  bed_setup: BedSetup | null;
  checklist_open: number;
  checklist_total: number;
  housekeeping_url: string;
  housekeeping_valid_until: string;
}

interface WeekData {
  start: string;
  end: string;
  stays: WeekStay[];
}

const CHANNEL_LABEL: Record<string, string> = {
  direct: "Direct",
  airbnb: "Airbnb",
  booking_com: "Booking.com",
  referral: "Referral",
};

function StayRow({ stay, week }: { stay: WeekStay; week: WeekData }) {
  const channel = stay.channel ? (CHANNEL_LABEL[stay.channel.toLowerCase()] ?? stay.channel) : null;
  const open: string[] = [];
  if (stay.open_amount) open.push(`Payment open: ${formatMoney(stay.open_amount, stay.currency)}`);
  if (stay.checklist_total > 0 && stay.checklist_open > 0)
    open.push(`Checklist: ${stay.checklist_open} of ${stay.checklist_total} open`);

  return (
    <section className="grid grid-cols-[11rem_minmax(0,1fr)_minmax(0,1.3fr)_auto] gap-4 py-3 border-t border-black/40 break-inside-avoid">
      <StayWhen
        stay={stay}
        arrival={{ time: stay.arrival_time, agreed: stay.arrival_time_set }}
        departure={{ time: stay.departure_time, agreed: stay.departure_time_set }}
        week={week}
      />

      <div className="min-w-0 text-sm">
        <p className="font-semibold">{stay.guest_name ?? "Guest (no name yet)"}</p>
        <p className="text-xs text-black/70">
          {[stay.guests_count ? `${stay.guests_count} guest${stay.guests_count === 1 ? "" : "s"}` : null, channel, stay.platform_ref]
            .filter(Boolean)
            .join(" · ")}
        </p>
        {stay.guest_phone && <p className="mt-1">{stay.guest_phone}</p>}
        {stay.guest_email && <p className="break-all text-xs">{stay.guest_email}</p>}
        {!stay.guest_phone && !stay.guest_email && <p className="mt-1 text-xs">No contact on file</p>}
      </div>

      <div className="min-w-0 text-sm">
        <p className="text-xs font-bold uppercase tracking-wide">Open</p>
        {open.length === 0 && !stay.notes ? (
          <p className="text-black/70">Nothing noted</p>
        ) : (
          <ul className="space-y-0.5">
            {open.map((o) => (
              <li key={o}>{o}</li>
            ))}
            {stay.notes && <li className="whitespace-pre-line text-xs">{stay.notes}</li>}
          </ul>
        )}
      </div>

      <div className="flex gap-3">
        {stay.chat_url && <QrTile value={stay.chat_url} label="Chat" />}
        <QrTile value={stay.housekeeping_url} label="Checklist" />
      </div>
    </section>
  );
}

export default function WeekSheetPage() {
  const [params, setParams] = useSearchParams();
  const start = params.get("start");

  const { data, isError } = useQuery<WeekData>({
    queryKey: ["rentals-week", start],
    queryFn: () => api.get("/bookings/week", { params: start ? { start } : {} }).then((r) => r.data),
  });

  return (
    <WeekSheetFrame
      backTo="/rentals/calendar"
      title="Rentals this week"
      week={data}
      count={data?.stays.length ?? 0}
      isError={isError}
      footer="Scan “Checklist” to tick the housekeeping list without logging in. Each link works until three days after check-out."
      onWeek={(monday) => setParams({ start: monday })}
    >
      {data?.stays.map((s) => <StayRow key={s.booking_id} stay={s} week={data} />)}
    </WeekSheetFrame>
  );
}
