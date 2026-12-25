import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { QRCodeSVG } from "qrcode.react";
import { api } from "@/lib/api";
import { appLocale } from "@/lib/regional";
import { formatMoney } from "@/lib/invoiceFormat";
import { bedsLine, stayTimeLabel } from "@/lib/rentalsFormat";
import type { BedSetup } from "@/lib/types";
import { Button } from "@/components/ui";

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

function day(iso: string, withWeekday = true): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString(appLocale(), {
    ...(withWeekday ? { weekday: "short" as const } : {}),
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
}

function shift(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

const CHANNEL_LABEL: Record<string, string> = {
  direct: "Direct",
  airbnb: "Airbnb",
  booking_com: "Booking.com",
  referral: "Referral",
};

function QrTile({ value, label }: { value: string; label: string }) {
  return (
    <div className="flex flex-col items-center gap-0.5">
      <QRCodeSVG value={value} size={72} level="M" marginSize={1} />
      <span className="text-xs">{label}</span>
    </div>
  );
}

function StayRow({ stay, week }: { stay: WeekStay; week: WeekData }) {
  const arrives = stay.check_in >= week.start;
  const departs = stay.check_out <= week.end;
  const channel = stay.channel ? (CHANNEL_LABEL[stay.channel.toLowerCase()] ?? stay.channel) : null;
  const open: string[] = [];
  if (stay.open_amount) open.push(`Payment open: ${formatMoney(stay.open_amount, stay.currency)}`);
  if (stay.checklist_total > 0 && stay.checklist_open > 0)
    open.push(`Checklist: ${stay.checklist_open} of ${stay.checklist_total} open`);

  return (
    <section className="grid grid-cols-[11rem_minmax(0,1fr)_minmax(0,1.3fr)_auto] gap-4 py-3 border-t border-black/40 break-inside-avoid">
      <div className="min-w-0">
        <p className="text-base font-semibold leading-tight">{stay.property_name}</p>
        {stay.bed_can_be_split && (
          <p className="text-sm font-bold mt-0.5">{bedsLine(stay.bed_setup)}</p>
        )}
        <p className="text-sm mt-1">
          {day(stay.check_in)}, {stayTimeLabel(stay.arrival_time, stay.arrival_time_set)} to{" "}
          {day(stay.check_out)}, {stayTimeLabel(stay.departure_time, stay.departure_time_set)}
        </p>
        <p className="text-xs text-black/70">
          {stay.nights} night{stay.nights === 1 ? "" : "s"}
          {arrives ? " · arrives this week" : ""}
          {departs ? " · leaves this week" : ""}
        </p>
      </div>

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

  const { data, isLoading, isError } = useQuery<WeekData>({
    queryKey: ["rentals-week", start],
    queryFn: () => api.get("/bookings/week", { params: start ? { start } : {} }).then((r) => r.data),
  });

  return (
    <div className="min-h-screen bg-surface print:bg-white py-6 print:py-0">
      <style>{`
        @page { size: A4 landscape; margin: 10mm; }
        @media print { html, body { background: #fff !important; } }
      `}</style>

      <div className="print:hidden max-w-[297mm] mx-auto px-4 mb-4 flex items-center justify-between gap-3 flex-wrap">
        <Link to="/rentals/calendar" className="text-sm text-accent-600 hover:underline">
          ← Back to the calendar
        </Link>
        <div className="flex items-center gap-2">
          {data && (
            <>
              <Button onClick={() => setParams({ start: shift(data.start, -7) })}>Previous week</Button>
              <Button onClick={() => setParams({ start: shift(data.start, 7) })}>Next week</Button>
            </>
          )}
          <Button variant="primary" onClick={() => window.print()} disabled={!data}>
            Print
          </Button>
        </div>
      </div>

      <article
        className={
          "mx-auto bg-white text-black w-full max-w-[297mm] p-[10mm] border border-black/20 " +
          "print:max-w-none print:p-0 print:border-0"
        }
      >
        {isLoading ? (
          <p className="text-sm">Loading…</p>
        ) : isError || !data ? (
          <p className="text-sm">The week could not be loaded.</p>
        ) : (
          <>
            <header className="flex items-baseline justify-between gap-4 mb-2">
              <h1 className="text-xl font-semibold">
                Rentals this week · {day(data.start, false)} to {day(data.end, false)}
              </h1>
              <span className="text-xs text-black/60">
                {data.stays.length} stay{data.stays.length === 1 ? "" : "s"}
              </span>
            </header>
            {data.stays.length === 0 ? (
              <p className="text-sm py-6">No stays this week.</p>
            ) : (
              data.stays.map((s) => <StayRow key={s.booking_id} stay={s} week={data} />)
            )}
            <p className="text-xs text-black/60 mt-3 border-t border-black/40 pt-2">
              Scan “Checklist” to tick the housekeeping list without logging in. Each link works until three days
              after check-out.
            </p>
          </>
        )}
      </article>
    </div>
  );
}
