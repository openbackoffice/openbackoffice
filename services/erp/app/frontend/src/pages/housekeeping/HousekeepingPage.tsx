import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { HousekeepingPlan, HousekeepingStay } from "@/lib/types";
import {
  Card, EmptyState, FilterSheet, Modal, PageHeader, Segmented, Select, buttonClass,
} from "@/components/ui";
import { MonthGrid, type MonthBar } from "@/components/calendar/MonthGrid";
import { CalendarLegend, CalendarToolbar } from "@/components/calendar/CalendarToolbar";
import { sheetDay } from "@/components/rentals/weekSheet";
import { readableOn } from "@/lib/readableOn";
import { unitHex } from "@/lib/calendarColors";
import { bedsLine, hhmm, shortName, stayTimeLabel, unitShort } from "@/lib/rentalsFormat";
import {
  addDays, calendarWindow, fromISO, stepMonth, toISO, windowTitle, windowTitleShort,
} from "@/lib/monthWindow";
import { appLocale } from "@/lib/regional";
import { useIsMobile } from "@/lib/useIsMobile";

/** The plan for whoever cleans (HK-2, the operator 2026-12-25): the booking calendar
 *  with the notes, and nothing to click that changes, bills or mails anything.
 *
 *  A page of its own rather than the rentals calendar with parts switched off:
 *  that one is fed by `/bookings`, whose rows carry amounts and contacts. This
 *  one only ever receives what `/housekeeping-plan` sends. */

type PageView = "month" | "list";

const VIEWS: { value: PageView; label: string }[] = [
  { value: "month", label: "Month" },
  { value: "list", label: "List" },
];

const LIST_DAYS = 30;
const BLOCKED_COLOR = "#6b7078"; // the rentals calendar's neutral slate

function guestOf(s: HousekeepingStay): string {
  return s.status === "blocked" ? "Blocked" : (s.guest_name ?? "Guest (no name yet)");
}

/** What a stay does on one day, as in the rentals calendar's day sheet. */
function dayNote(s: HousekeepingStay, day: string): string | null {
  const blocked = s.status === "blocked";
  const parts: string[] = [];
  if (s.check_in === day) parts.push(blocked ? "Blocked from today" : `Arrives ${hhmm(s.arrival_time_effective)}`);
  if (s.check_out === day) parts.push(blocked ? "Block ends today" : `Leaves ${hhmm(s.departure_time_effective)}`);
  return parts.length > 0 ? parts.join(" · ") : `${sheetDay(s.check_in)} to ${sheetDay(s.check_out)}`;
}

function StayDetail({ stay, onClose }: { stay: HousekeepingStay; onClose: () => void }) {
  const blocked = stay.status === "blocked";
  const rows: [string, string][] = blocked
    ? [["From", sheetDay(stay.check_in)], ["To", sheetDay(stay.check_out)]]
    : [
        ["Guest", guestOf(stay)],
        ...(stay.guests_count ? [["Guests", String(stay.guests_count)] as [string, string]] : []),
        ["Arrives", `${sheetDay(stay.check_in)}, ${stayTimeLabel(stay.arrival_time_effective, stay.arrival_time != null)}`],
        ["Leaves", `${sheetDay(stay.check_out)}, ${stayTimeLabel(stay.departure_time_effective, stay.departure_time != null)}`],
        ["Nights", String(stay.nights)],
        ...(stay.bed_can_be_split
          ? [["Beds", bedsLine(stay.bed_setup).replace("Beds: ", "")] as [string, string]]
          : []),
      ];
  return (
    <Modal title={blocked ? `${stay.property_name}, blocked` : stay.property_name} onClose={onClose}>
      <dl className="space-y-2 text-sm">
        {rows.map(([label, value]) => (
          <div key={label} className="flex justify-between gap-4">
            <dt className="text-gray-400">{label}</dt>
            <dd className="text-gray-900 text-right">{value}</dd>
          </div>
        ))}
        {stay.notes && (
          <div className="pt-2 border-t border-border">
            <dt className="text-gray-400">Notes</dt>
            <dd className="text-gray-900 whitespace-pre-line break-words mt-1">{stay.notes}</dd>
          </div>
        )}
      </dl>
      {/* New tab: the checklist is the QR page and has no way back in here. */}
      {stay.checklist_url && (
        <a
          href={stay.checklist_url}
          target="_blank"
          rel="noopener noreferrer"
          className={`${buttonClass("primary")} w-full justify-center mt-4`}
        >
          Open checklist
        </a>
      )}
    </Modal>
  );
}

function StayList({
  stays, from, colorOf, onSelect,
}: {
  stays: HousekeepingStay[];
  from: string;
  colorOf: (s: HousekeepingStay) => string;
  onSelect: (s: HousekeepingStay) => void;
}) {
  const groups: { label: string; items: HousekeepingStay[] }[] = [];
  for (const stay of stays) {
    const label = stay.check_in < from ? `Already in on ${sheetDay(from)}` : `Arriving ${sheetDay(stay.check_in)}`;
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.items.push(stay);
    else groups.push({ label, items: [stay] });
  }
  if (groups.length === 0) {
    return <p className="text-sm text-gray-400 py-8 text-center">No stays in these {LIST_DAYS} days.</p>;
  }
  return (
    <div className="space-y-4">
      {groups.map((group) => (
        <section key={group.label}>
          <h2 className="text-xs font-semibold uppercase tracking-wide text-gray-500 mb-1.5">{group.label}</h2>
          <ul className="space-y-1.5">
            {group.items.map((s) => (
              <li key={s.id}>
                <button
                  type="button"
                  onClick={() => onSelect(s)}
                  className="w-full text-left rounded-lg border border-border bg-card-raised hover:border-border-strong px-3 py-2 border-l-4 space-y-0.5"
                  style={{ borderLeftColor: colorOf(s) }}
                >
                  <span className="flex flex-wrap items-baseline gap-x-4 gap-y-0.5 text-sm">
                    <span className="font-medium text-gray-900 min-w-[10rem]">{s.property_name}</span>
                    <span className="text-gray-700 flex-1 min-w-[8rem]">
                      {guestOf(s)}
                      {s.guests_count ? `, ${s.guests_count} guest${s.guests_count === 1 ? "" : "s"}` : ""}
                    </span>
                    <span className="text-gray-500 tabular-nums">
                      {sheetDay(s.check_in)}
                      {s.arrival_time && `, ${hhmm(s.arrival_time)}`} → {sheetDay(s.check_out)}
                      {s.departure_time && `, ${hhmm(s.departure_time)}`}
                    </span>
                  </span>
                  {s.bed_can_be_split && s.status !== "blocked" && (
                    <span className="block text-xs text-gray-700">{bedsLine(s.bed_setup)}</span>
                  )}
                  {s.notes && (
                    <span className="block text-xs text-gray-700 whitespace-pre-line break-words">{s.notes}</span>
                  )}
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

export default function HousekeepingPage() {
  const [params, setParams] = useSearchParams();
  const view: PageView = params.get("view") === "list" ? "list" : "month";
  const unit = params.get("unit") ? Number(params.get("unit")) : null;
  const dateParam = params.get("date");
  const anchor = useMemo(() => (dateParam ? fromISO(dateParam) : new Date()), [dateParam]);
  const [selected, setSelected] = useState<HousekeepingStay | null>(null);
  const isMobile = useIsMobile();
  const locale = appLocale();

  function setParam(key: string, value: string | null) {
    setParams((p) => { if (value) p.set(key, value); else p.delete(key); return p; });
  }

  function goTo(date: Date | null) {
    setParams((p) => {
      if (date) p.set("date", toISO(date)); else p.delete("date");
      return p;
    });
  }

  function step(direction: -1 | 1) {
    goTo(view === "month" ? stepMonth(win, direction) : addDays(anchor, direction * LIST_DAYS));
  }

  const win = useMemo(() => calendarWindow(dateParam ? anchor : null), [anchor, dateParam]);
  const from = toISO(view === "month" ? win.start : anchor);
  const to = toISO(view === "month" ? win.end : addDays(anchor, LIST_DAYS - 1));

  const { data, isLoading, isError } = useQuery<HousekeepingPlan>({
    queryKey: ["housekeeping-plan", from, to],
    queryFn: () => api.get("/housekeeping-plan", { params: { start: from, end: to } }).then((r) => r.data),
  });

  const colors = useMemo(
    () => new Map((data?.units ?? []).map((u) => [u.id, unitHex(u.calendar_color, u.id)])),
    [data],
  );
  const colorOf = useMemo(
    () => (s: HousekeepingStay) =>
      s.status === "blocked" ? BLOCKED_COLOR : (colors.get(s.property_id) ?? unitHex(null, s.property_id)),
    [colors],
  );
  const stays = useMemo(
    () => (data?.stays ?? []).filter((s) => unit === null || s.property_id === unit),
    [data, unit],
  );

  const bars = useMemo<MonthBar[]>(
    () => stays.map((s) => {
      const color = colorOf(s);
      return {
        id: String(s.id),
        start: s.check_in,
        end: s.check_out,
        startHalf: true,
        endHalf: true,
        groupKey: `property-${s.property_id}`,
        rank: s.status === "blocked" ? 1 : 0,
        sortKey: s.property_name,
        label: `${s.property_name}, ${guestOf(s)}`,
        shortLabel: `${unitShort(s.property_name)} · ${s.status === "blocked" ? "Blocked" : shortName(s.guest_name) || "booked"}`,
        note: (day: string) => dayNote(s, day),
        style: {
          backgroundColor: color,
          color: readableOn(color),
          opacity: s.status === "completed" ? 0.65 : 1,
        },
        onClick: () => setSelected(s),
      };
    }),
    [stays, colorOf],
  );

  const title = view === "month"
    ? windowTitle(win, locale)
    : `${sheetDay(from, false)} to ${sheetDay(to, false)}`;
  const viewSwitch = (
    <Segmented
      value={view}
      options={VIEWS}
      onChange={(v) => setParam("view", v === "month" ? null : v)}
      size="sm"
      ariaLabel="Calendar view"
    />
  );

  return (
    <div className="space-y-4">
      <PageHeader
        title="Housekeeping"
        actions={<Link to="/print/housekeeping-week" className={buttonClass("secondary")}>Week sheet</Link>}
      />

      <div data-chrome="filters" className="flex items-start gap-3 flex-wrap">
        <FilterSheet title="View and filters" activeCount={unit === null ? 0 : 1}>
          <Select
            dense
            value={unit ?? ""}
            onChange={(e) => setParam("unit", e.target.value || null)}
            aria-label="Filter by unit"
          >
            <option value="">All units</option>
            {(data?.units ?? []).map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
          </Select>
          <span className="md:hidden">{viewSwitch}</span>
          <div className="md:ml-auto">
            <CalendarLegend
              items={[
                ...(data?.units ?? []).map((u) => ({
                  key: String(u.id), color: unitHex(u.calendar_color, u.id), label: u.name,
                })),
                { key: "blocked", color: BLOCKED_COLOR, label: "Blocked" },
              ]}
            />
          </div>
        </FilterSheet>
      </div>

      {isError ? (
        <EmptyState title="Could not load the plan." hint="Check your connection and try reloading." />
      ) : (
        <Card className="p-4 space-y-3">
          {/* No two-week nudge here: on a phone its two buttons left "De…" of
              the month's name, and planning across a month end is the office's. */}
          <CalendarToolbar
            title={title}
            titleShort={view === "month" ? windowTitleShort(win, locale) : title}
            onPrev={() => step(-1)}
            onNext={() => step(1)}
            onToday={() => goTo(null)}
            viewSwitch={viewSwitch}
          />
          <div className={isLoading ? "opacity-50" : ""}>
            {view === "month" ? (
              <MonthGrid window={win} bars={bars} compact={isMobile} emptyNote="No stays in this window." />
            ) : (
              <StayList stays={stays} from={from} colorOf={colorOf} onSelect={setSelected} />
            )}
          </div>
        </Card>
      )}

      {selected && <StayDetail stay={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}
