import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Calendar, dateFnsLocalizer, View, Views } from "react-big-calendar";
import { format, parse, startOfWeek, getDay, addDays } from "date-fns";
import { enZA } from "date-fns/locale";
import { api } from "@/lib/api";
import type { AbsenceBlock, Employee, HolidayDay, LeaveType, Task } from "@/lib/types";
import { StaffShell } from "@/components/staff/StaffNav";
import { Card, EmptyState, FLAT_ON_PHONE, FilterSheet, Modal, Segmented, Select, cx } from "@/components/ui";
import { readableOn } from "@/lib/readableOn";
import { leaveTypeColor, formatDate } from "@/lib/staffFormat";
import { MonthGrid, type MonthBar } from "@/components/calendar/MonthGrid";
import { CalendarLegend, CalendarToolbar } from "@/components/calendar/CalendarToolbar";
import { NUDGE_WEEKS, calendarWindow, fromISO, stepMonth, toISO, windowTitle, windowTitleShort } from "@/lib/monthWindow";
import { useIsMobile } from "@/lib/useIsMobile";
import { appLocale } from "@/lib/regional";
import "react-big-calendar/lib/css/react-big-calendar.css";
import "@/styles/calendar-theme.css";

// CAL-DENSE-1 (2026-12-09): the month is the app's own grid — the same one
// the booking calendar uses — because this page has the same overflow the
// rentals one had: three people away in one week filled a react-big-calendar
// row and the fourth became "+1 more". Week and Agenda stay the library's.

const HOLIDAY_COLOR = "#d95926"; // orange slot — deliberately outside the leave-type palette
const HOLIDAY_CELL_TINT = "#2e1b0c"; // dark orange tint, matching HOLIDAY_COLOR

const localizer = dateFnsLocalizer({
  format,
  parse,
  startOfWeek: () => startOfWeek(new Date(), { weekStartsOn: 1 }),
  getDay,
  locales: { "en-ZA": enZA },
});

type PageView = "month" | "week" | "agenda";

const VIEWS: { value: PageView; label: string }[] = [
  { value: "month", label: "Month" },
  { value: "week", label: "Week" },
  { value: "agenda", label: "Agenda" },
];

/** Days the library's agenda lists per page. */
const AGENDA_DAYS = 30;

// One event type for both layers: absences carry `block`, public holidays
// carry `holiday` — the prop getters and the click handler key off which one
// is set.
interface CalendarEvent {
  title: string;
  start: Date;
  end: Date;
  allDay: boolean;
  block?: AbsenceBlock;
  holiday?: HolidayDay;
  // Staff reminders (2026-07-25, D50) — the recurring tasks created in the
  // Reminders tab. Third layer, alongside absences and public holidays, so a
  // payroll date is visible in the same place you check who is away.
  reminder?: Task;
}

/* Violet, because no leave type uses it — and read from the TOKEN rather than
 * written out, which is the bug MOB-1's light-theme sweep found.
 *
 * It was the literal `#a396f0`, "re-stepped for dark" as the old comment said,
 * and that is exactly what was wrong with it: a reminder chip draws this colour
 * as TEXT, so on the light theme it ran at 2.57:1 against a white card. The
 * ramp already holds a light answer (`#6657aa`, 5.4:1) and has since 14-D; the
 * chip simply never asked for it. Nothing about the dark theme changes —
 * `--c-violet-400` is `#a699f4` there, which is the same colour to the eye. */
const REMINDER_COLOR = "rgb(var(--c-violet-400))";

// "2026-08-09" parsed via new Date() is UTC midnight — 02:00 LOCAL time here
// (SAST/CEST), so a one-day event ran 02:00-to-02:00 and painted TWO calendar
// cells (three in a row with the observed Monday — the operator’s 2026-07-19 find).
// Parsing the parts pins the date to local midnight instead.
function localDate(iso: string): Date {
  return fromISO(iso);
}

// end_date is inclusive in the API; react-big-calendar treats allDay end as
// exclusive, so add one day for correct rendering.
function toEvent(b: AbsenceBlock): CalendarEvent {
  const end = localDate(b.end_date);
  end.setDate(end.getDate() + 1);
  return {
    title: `${b.employee_name}, ${b.leave_type_name}${b.half_day ? " (half day)" : ""}`,
    start: localDate(b.start_date),
    end,
    allDay: true,
    block: b,
  };
}

function toHolidayEvent(h: HolidayDay): CalendarEvent {
  const end = localDate(h.holiday_date);
  end.setDate(end.getDate() + 1);
  // The library already names observed days "… (observed)" — printed as-is,
  // that suffix is exactly the "Monday to give off" marker the operator asked for.
  return { title: h.name, start: localDate(h.holiday_date), end, allDay: true, holiday: h };
}

/** A staff reminder lands on its EFFECTIVE due date — the backend has already
 *  pulled payroll off a Saturday onto the Friday before. */
function reminderDate(t: Task): string | null {
  return (t.effective_due_date ?? t.due_date)?.slice(0, 10) ?? null;
}

function toReminderEvent(t: Task): CalendarEvent | null {
  const iso = reminderDate(t);
  if (!iso) return null;
  const end = localDate(iso);
  end.setDate(end.getDate() + 1);
  return { title: `⏰ ${t.title}`, start: localDate(iso), end, allDay: true, reminder: t };
}

/** The absence bar's colours: an approved leave is solid, a submitted one is
 *  the same colour as an outline — it is a request, not a fact. */
function absenceStyle(b: AbsenceBlock) {
  const color = leaveTypeColor(b.leave_type_code);
  const tentative = b.status === "submitted";
  return {
    backgroundColor: tentative ? "transparent" : color,
    // Derived, not a fixed white: white on the mid-tone slots of the
    // categorical palette lands at 3.0–3.9:1, under the AA floor.
    color: tentative ? color : readableOn(color),
    border: `1px ${tentative ? "dashed" : "solid"} ${color}`,
  };
}

/** A line of the agenda: the colour as a dot. The library paints the whole line in
 *  it, the date included, and the list's grey text on that was not readable. */
function AgendaLine({ event }: { event: CalendarEvent }) {
  const color = event.reminder
    ? REMINDER_COLOR
    : event.holiday
      ? HOLIDAY_COLOR
      : leaveTypeColor(event.block!.leave_type_code);
  const requested = event.block?.status === "submitted";
  return (
    <span className="flex items-baseline gap-2">
      <span
        className="h-2.5 w-2.5 flex-shrink-0 rounded-full"
        style={{ border: `1.5px solid ${color}`, backgroundColor: requested ? "transparent" : color }}
      />
      <span className="min-w-0">{event.title}</span>
    </span>
  );
}

export default function AbsencesPage() {
  const [params, setParams] = useSearchParams();
  const employeeFilter = params.get("employee") ? Number(params.get("employee")) : null;
  const typeFilter = params.get("type") ?? "";
  const view = (params.get("view") as PageView) ?? "month";
  const shift = Number(params.get("shift") ?? 0) || 0;
  const picked = params.get("date") ? localDate(params.get("date")!) : null;
  const anchor = picked ?? new Date();
  const [selected, setSelected] = useState<AbsenceBlock | null>(null);
  const isMobile = useIsMobile();

  function setParam(key: string, value: string | null) {
    setParams((p) => { if (value) p.set(key, value); else p.delete(key); return p; });
  }

  /** A month move puts the window on a month, "Today" back to the weeks ahead. */
  function goTo(date: Date | null) {
    setParams((p) => {
      p.delete("shift");
      if (date) p.set("date", toISO(date)); else p.delete("date");
      return p;
    });
  }

  function nudge(direction: -1 | 1) {
    const next = shift + direction * NUDGE_WEEKS;
    setParam("shift", next === 0 ? null : String(next));
  }

  const win = useMemo(() => calendarWindow(picked, shift), [picked, shift]);
  const weekStart = useMemo(() => startOfWeek(anchor, { weekStartsOn: 1 }), [anchor]);

  // The data window follows what is on screen. It used to be the anchor month
  // and nothing else, so the week view across a month edge, and now a nudged
  // month window, would have shown an empty half.
  const [from, to] = useMemo(() => {
    if (view === "week") return [addDays(weekStart, -1), addDays(weekStart, 7)];
    if (view === "agenda") return [addDays(anchor, -1), addDays(anchor, AGENDA_DAYS + 1)];
    return [addDays(win.start, -1), addDays(win.end, 1)];
  }, [view, win, weekStart, anchor]);
  const windowFrom = toISO(from);
  const windowTo = toISO(to);

  const { data: blocks = [], isLoading, isError } = useQuery<AbsenceBlock[]>({
    queryKey: ["absences", windowFrom, windowTo],
    queryFn: () =>
      api.get("/leave/absences", { params: { from: windowFrom, to: windowTo } }).then((r) => r.data),
  });

  const { data: employees = [] } = useQuery<Employee[]>({
    queryKey: ["employees", "", "", true],
    queryFn: () => api.get("/staff/employees", { params: { is_active: true } }).then((r) => r.data),
  });

  const { data: types = [] } = useQuery<LeaveType[]>({
    queryKey: ["leave-types"],
    queryFn: () => api.get("/leave/types").then((r) => r.data),
  });

  const { data: holidays = [] } = useQuery<HolidayDay[]>({
    queryKey: ["za-holidays", windowFrom, windowTo],
    queryFn: () =>
      api.get("/leave/holidays", { params: { from: windowFrom, to: windowTo } }).then((r) => r.data),
  });

  // Open staff reminders. There is at most one open instance per recurring
  // series (generate-on-complete), so this list stays tiny and the window
  // filter can happen here rather than as another query parameter.
  const { data: reminders = [] } = useQuery<Task[]>({
    queryKey: ["staff-reminders"],
    queryFn: () => api.get("/tasks", { params: { module: "staff" } }).then((r) => r.data),
  });

  // Holidays and reminders are their own layers: the employee/type filters
  // never remove them — "is that day a holiday" is exactly what this calendar
  // exists to answer.
  const shownBlocks = useMemo(
    () =>
      blocks
        .filter((b) => (employeeFilter ? b.employee_id === employeeFilter : true))
        .filter((b) => (typeFilter ? b.leave_type_code === typeFilter : true)),
    [blocks, employeeFilter, typeFilter],
  );

  const shownReminders = useMemo(
    () =>
      reminders.filter((t) => {
        const iso = reminderDate(t);
        return !!iso && iso >= windowFrom && iso <= windowTo;
      }),
    [reminders, windowFrom, windowTo],
  );

  const events = useMemo<CalendarEvent[]>(
    () => [
      ...holidays.map(toHolidayEvent),
      ...shownBlocks.map(toEvent),
      ...shownReminders.map(toReminderEvent).filter((e): e is CalendarEvent => e !== null),
    ],
    [holidays, shownBlocks, shownReminders],
  );

  const bars = useMemo<MonthBar[]>(() => {
    const absenceBars: MonthBar[] = shownBlocks.map((b) => ({
      id: `absence-${b.request_id}-${b.start_date}`,
      start: b.start_date,
      end: b.end_date,
      groupKey: `employee-${b.employee_id}`,
      rank: 0,
      sortKey: b.employee_name,
      label: `${b.employee_name}, ${b.leave_type_name}${b.half_day ? " (half day)" : ""}`,
      shortLabel: b.employee_name,
      detail: `${b.employee_name}, ${b.leave_type_name}${b.half_day ? " (half day)" : ""}`,
      note: () =>
        `${formatDate(b.start_date)} → ${formatDate(b.end_date)} · ${b.workdays_count} workdays · ${b.status}`,
      style: absenceStyle(b),
      onClick: () => setSelected(b),
    }));
    const holidayBars: MonthBar[] = holidays.map((h) => ({
      id: `holiday-${h.holiday_date}-${h.name}`,
      start: h.holiday_date,
      end: h.holiday_date,
      groupKey: "holiday",
      rank: 1,
      sortKey: h.name,
      label: h.name,
      shortLabel: h.name,
      note: () => "Public holiday — costs no leave quota",
      style: { backgroundColor: HOLIDAY_COLOR, color: readableOn(HOLIDAY_COLOR) },
    }));
    const reminderBars: MonthBar[] = shownReminders.flatMap((t) => {
      const iso = reminderDate(t);
      if (!iso) return [];
      return [{
        id: `reminder-${t.id}`,
        start: iso,
        end: iso,
        groupKey: "reminder",
        rank: 2,
        sortKey: t.title,
        label: `⏰ ${t.title}`,
        shortLabel: `⏰ ${t.title}`,
        note: () => "Staff reminder",
        style: { backgroundColor: "transparent", color: REMINDER_COLOR, border: `1px solid ${REMINDER_COLOR}` },
      }];
    });
    return [...absenceBars, ...holidayBars, ...reminderBars];
  }, [shownBlocks, holidays, shownReminders]);

  const absenceCount = shownBlocks.length;
  const holidayDates = useMemo(() => new Set(holidays.map((h) => h.holiday_date)), [holidays]);

  const legend = useMemo(
    () => [
      ...types.map((t) => ({ key: t.code, color: leaveTypeColor(t.code), label: t.name_display })),
      { key: "holiday", color: HOLIDAY_COLOR, label: "Public holiday" },
      { key: "reminder", color: REMINDER_COLOR, label: "Reminder" },
    ],
    [types],
  );

  const locale = appLocale();
  const title =
    view === "month"
      ? windowTitle(win, locale)
      : view === "week"
        ? `${weekStart.toLocaleDateString(locale, { day: "2-digit", month: "short" })} to ${addDays(weekStart, 6).toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" })}`
        : `${anchor.toLocaleDateString(locale, { day: "2-digit", month: "short" })} to ${addDays(anchor, AGENDA_DAYS - 1).toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" })}`;

  // The phone row's spelling of the same window, and what the closed sheet has
  // to admit to (MOB-1). The view is not counted: the toolbar's title already
  // says which one you are in.
  const titleShort = view === "month" ? windowTitleShort(win, locale) : title;
  const activeFilterCount = (employeeFilter ? 1 : 0) + (typeFilter ? 1 : 0);

  function step(direction: -1 | 1) {
    if (view === "month") return goTo(stepMonth(win, direction));
    const days = view === "week" ? 7 : AGENDA_DAYS;
    goTo(addDays(view === "week" ? weekStart : anchor, direction * days));
  }

  return (
    <StaffShell>
      {/* Filters (in URL) */}
      {/* `data-chrome`: the same row, and the same measurement gap, as the
          booking calendar's — see the long note there (MOB-1). */}
      <div data-chrome="filters" className="flex items-start gap-3 flex-wrap">
        {/* MOB-1: one pill below `md`, the row it always was above it — and the
            view switch comes in here from the toolbar, which has to stay a
            single row (see `viewSwitch` in `CalendarToolbar`). */}
        <FilterSheet title="View and filters" activeCount={activeFilterCount}>
          <Select
            dense
            value={employeeFilter ?? ""}
            onChange={(e) => setParam("employee", e.target.value || null)}
            aria-label="Filter by employee"
          >
            <option value="">All employees</option>
            {employees.map((e) => (
              <option key={e.id} value={e.id}>{e.first_name} {e.last_name}</option>
            ))}
          </Select>
          <Select
            dense
            value={typeFilter}
            onChange={(e) => setParam("type", e.target.value || null)}
            aria-label="Filter by leave type"
          >
            <option value="">All leave types</option>
            {types.map((t) => <option key={t.id} value={t.code}>{t.name_display}</option>)}
          </Select>
          {/* Phone only — above `md` the toolbar renders this same control, and
              two instances would be two switches with one state. */}
          <span className="md:hidden">
            <Segmented
              value={view}
              options={VIEWS}
              onChange={(v) => setParam("view", v === "month" ? null : v)}
              size="sm"
              ariaLabel="Calendar view"
            />
          </span>
          <div className="md:ml-auto">
            <CalendarLegend items={legend} />
          </div>
        </FilterSheet>
      </div>

      {isError ? (
        <EmptyState title="Could not load absences." hint="Check your connection and try reloading." />
      ) : (
        <Card className={cx("p-4 space-y-3", FLAT_ON_PHONE)}>
          <CalendarToolbar
            title={title}
            titleShort={titleShort}
            onPrev={() => step(-1)}
            onNext={() => step(1)}
            onToday={() => goTo(null)}
            onNudge={view === "month" ? nudge : undefined}
            viewSwitch={
              <Segmented
                value={view}
                options={VIEWS}
                onChange={(v) => setParam("view", v === "month" ? null : v)}
                size="sm"
                ariaLabel="Calendar view"
              />
            }
          />

          <div className={isLoading ? "opacity-50" : ""}>
            {view === "month" ? (
              <MonthGrid
                window={win}
                bars={bars}
                compact={isMobile}
                dayTint={(d) => (holidayDates.has(toISO(d)) ? HOLIDAY_CELL_TINT : undefined)}
                emptyNote="Nobody away in this window."
              />
            ) : (
              <div style={{ height: 640 }}>
                <Calendar
                  localizer={localizer}
                  events={events}
                  startAccessor="start"
                  endAccessor="end"
                  views={[Views.WEEK, Views.AGENDA]}
                  view={view === "week" ? Views.WEEK : Views.AGENDA}
                  date={anchor}
                  onView={(v: View) => setParam("view", v)}
                  onNavigate={(d) => setParam("date", format(d, "yyyy-MM-dd"))}
                  popup
                  // The 24-hour clock, as in the booking calendar.
                  formats={{ timeGutterFormat: "HH:mm", agendaDateFormat: "EEE d MMM" }}
                  components={{ toolbar: () => null, agenda: { event: AgendaLine } }}
                  onSelectEvent={(ev: CalendarEvent) => ev.block && setSelected(ev.block)}
                  dayPropGetter={(d: Date) =>
                    holidayDates.has(format(d, "yyyy-MM-dd"))
                      ? { style: { backgroundColor: HOLIDAY_CELL_TINT } }
                      : {}
                  }
                  // None of these styles carry a fontSize any more (14-D): a px
                  // literal is the one size the text scale cannot grow.
                  // `.rbc-event` owns it, in rem.
                  eventPropGetter={(ev: CalendarEvent) => {
                    if (view === "agenda") return {};
                    if (ev.reminder) {
                      return {
                        style: {
                          backgroundColor: "transparent",
                          color: REMINDER_COLOR,
                          border: `1px solid ${REMINDER_COLOR}`,
                        },
                      };
                    }
                    if (ev.holiday) {
                      return {
                        style: {
                          backgroundColor: HOLIDAY_COLOR,
                          color: readableOn(HOLIDAY_COLOR),
                          border: `1px solid ${HOLIDAY_COLOR}`,
                        },
                      };
                    }
                    return { style: absenceStyle(ev.block!) };
                  }}
                />
              </div>
            )}
          </div>
          <p className="text-xs text-gray-500">
            {absenceCount} absence{absenceCount !== 1 ? "s" : ""}. {view === "agenda" ? "A ring is requested, a dot is approved." : "Dashed is requested, solid is approved."} Public
            holidays cost no leave quota; "(observed)" marks the Monday off after a holiday falls on a Sunday (Public
            Holidays Act §2(1)).
          </p>
        </Card>
      )}

      {/* Detail popup */}
      {selected && (
        <Modal title={selected.employee_name} onClose={() => setSelected(null)}>
          <dl className="space-y-2 text-sm">
            <div className="flex justify-between"><dt className="text-gray-400">Type</dt>
              <dd className="text-gray-900 flex items-center gap-1.5">
                <span className="w-2 h-2 rounded-full inline-block" style={{ backgroundColor: leaveTypeColor(selected.leave_type_code) }} />
                {selected.leave_type_name}
              </dd>
            </div>
            <div className="flex justify-between"><dt className="text-gray-400">Dates</dt>
              <dd className="text-gray-900">
                {selected.half_day
                  ? <>{formatDate(selected.start_date)} (half day)</>
                  : <>{formatDate(selected.start_date)} → {formatDate(selected.end_date)}</>}
              </dd>
            </div>
            <div className="flex justify-between"><dt className="text-gray-400">Workdays</dt>
              <dd className="text-gray-900 tabular-nums">{selected.workdays_count}</dd>
            </div>
            <div className="flex justify-between"><dt className="text-gray-400">Status</dt>
              <dd className={`font-medium ${selected.status === "approved" ? "text-emerald-700" : "text-amber-700"}`}>
                {selected.status.charAt(0).toUpperCase() + selected.status.slice(1)}
              </dd>
            </div>
          </dl>
          <Link
            to={`/staff/${selected.employee_id}?tab=leave`}
            className="block text-center text-sm text-accent-500 hover:underline pt-3"
          >
            Open employee →
          </Link>
        </Modal>
      )}
    </StaffShell>
  );
}
