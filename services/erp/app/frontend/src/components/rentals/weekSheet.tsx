import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { QRCodeSVG } from "qrcode.react";
import { appLocale } from "@/lib/regional";
import { bedsLine, stayTimeLabel } from "@/lib/rentalsFormat";
import type { BedSetup } from "@/lib/types";
import Icon from "@/components/Icon";
import { Button } from "@/components/ui";

/** What the two Monday sheets share (HK-2): the office's (`WeekSheetPage`, with
 *  contacts and open amounts) and housekeeping's (`HousekeepingWeekPage`,
 *  without). Only the paper and the "which unit, when" column live here. What a
 *  sheet says about the guest stays in the page, so nothing of the office's
 *  sheet can reach the other one through a shared component. */

export function sheetDay(iso: string, withWeekday = true): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString(appLocale(), {
    ...(withWeekday ? { weekday: "short" as const } : {}),
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
}

export function shiftDay(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

export function QrTile({ value, label }: { value: string; label: string }) {
  return (
    <div className="flex flex-col items-center gap-0.5">
      <QRCodeSVG value={value} size={72} level="M" marginSize={1} />
      <span className="text-xs">{label}</span>
    </div>
  );
}

interface StayDates {
  property_name: string;
  bed_can_be_split: boolean;
  bed_setup: BedSetup | null;
  check_in: string;
  check_out: string;
  nights: number;
}

/** First column: which unit, how the beds are made up, from when to when. */
export function StayWhen({
  stay, arrival, departure, week,
}: {
  stay: StayDates;
  arrival: { time: string; agreed: boolean };
  departure: { time: string; agreed: boolean };
  week: { start: string; end: string };
}) {
  return (
    <div className="min-w-0">
      <p className="text-base font-semibold leading-tight">{stay.property_name}</p>
      {stay.bed_can_be_split && (
        <p className="text-sm font-bold mt-0.5">{bedsLine(stay.bed_setup)}</p>
      )}
      <p className="text-sm mt-1">
        {sheetDay(stay.check_in)}, {stayTimeLabel(arrival.time, arrival.agreed)} to{" "}
        {sheetDay(stay.check_out)}, {stayTimeLabel(departure.time, departure.agreed)}
      </p>
      <p className="text-xs text-black/70">
        {stay.nights} night{stay.nights === 1 ? "" : "s"}
        {stay.check_in >= week.start ? " · arrives this week" : ""}
        {stay.check_out <= week.end ? " · leaves this week" : ""}
      </p>
    </div>
  );
}

/** The A4 page around the stays: screen-only controls, header, footer note. */
export function WeekSheetFrame({
  backTo, title, week, count, isError, footer, onWeek, children,
}: {
  backTo: string;
  title: string;
  /** undefined while loading. */
  week: { start: string; end: string } | undefined;
  count: number;
  isError: boolean;
  footer: string;
  onWeek: (monday: string) => void;
  children: ReactNode;
}) {
  return (
    <div className="min-h-screen bg-surface print:bg-white py-6 print:py-0">
      <style>{`
        @page { size: A4 landscape; margin: 10mm; }
        @media print { html, body { background: #fff !important; } }
      `}</style>

      <div className="print:hidden max-w-[297mm] mx-auto px-4 mb-4 flex items-center justify-between gap-3 flex-wrap">
        <Link to={backTo} className="text-sm text-accent-600 hover:underline">
          <Icon name="back" inline /> Back to the calendar
        </Link>
        <div className="flex items-center gap-2">
          {week && (
            <>
              <Button onClick={() => onWeek(shiftDay(week.start, -7))}>Previous week</Button>
              <Button onClick={() => onWeek(shiftDay(week.start, 7))}>Next week</Button>
            </>
          )}
          <Button variant="primary" onClick={() => window.print()} disabled={!week}>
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
        {isError ? (
          <p className="text-sm">The week could not be loaded.</p>
        ) : !week ? (
          <p className="text-sm">Loading…</p>
        ) : (
          <>
            <header className="flex items-baseline justify-between gap-4 mb-2">
              <h1 className="text-xl font-semibold">
                {title} · {sheetDay(week.start, false)} to {sheetDay(week.end, false)}
              </h1>
              <span className="text-xs text-black/60">
                {count} stay{count === 1 ? "" : "s"}
              </span>
            </header>
            {count === 0 ? <p className="text-sm py-6">No stays this week.</p> : children}
            <p className="text-xs text-black/60 mt-3 border-t border-black/40 pt-2">{footer}</p>
          </>
        )}
      </article>
    </div>
  );
}
