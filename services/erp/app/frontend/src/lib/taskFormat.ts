import axios from "axios";
import { apiToBusinessLocal, businessLocalToApi, formatDayShort, formatTime } from "@/lib/datetime";
import type { RecurrenceUnit, Task } from "@/lib/types";

export type ContactRef = { id: number; type: "person" | "company"; label: string } | null;

export type TaskFormState = {
  title: string;
  description: string;
  due_date: string; // datetime-local value
  visibility: "private" | "company";
  tenant_id: number | null;
  owner_user_id: number | null;
  recurrence: RecurrenceUnit | "";
  recurrence_interval: number;
  links: string[];
  contact: ContactRef;
  /** The board grouping (Session 22-B). It lives on the TASK, not on the
   *  board, so it is editable wherever a task is edited. */
  project_id: number | null;
};

/* Nobody plans a task for "now o'clock", so a freshly picked due date gets 09:00
 * (the operator 2026-07-15, Optimierungsrunde Cockpit).
 *
 * This used to be one `datetime-local` input and a snap that ran on the
 * empty→filled transition, and it leaked (FB10 Teil 2b). MEASURED on production
 * rather than guessed: of the tasks carrying a due date, ten sit at exactly
 * 09:00 — the snap works — but three carry odd minutes, and each of those
 * matches its own `created_at` to the minute (task 47: due 10:04, created
 * 10:04:14). The native control pre-fills the current time, a pick emits more
 * than one change event, and the second one lands with `prev` already set, so
 * the snap declines to touch it and "now" wins.
 *
 * The repair is to stop racing events: date and time are two inputs, and a
 * `date` input can hold a date with no time at all. The default is applied when
 * a date first appears — a decision about state, not about event order. The
 * 09:00 belongs to the CLIENT and its local day: as a server default it would
 * be 09:00 UTC, which is 11:00 in the town.
 */
export const DEFAULT_DUE_TIME = "09:00";

/** Split "YYYY-MM-DDTHH:mm" into its two halves; "" for a missing due date. */
export function splitDue(due: string): { date: string; time: string } {
  if (!due) return { date: "", time: "" };
  const [date, time] = due.split("T");
  return { date: date || "", time: (time || "").slice(0, 5) };
}

/** The form value after the DATE field changed. Clearing the date clears the
 *  whole due date — a time without a day is not a deadline. */
export function withDueDate(prev: string, date: string): string {
  if (!date) return "";
  const { time } = splitDue(prev);
  return `${date}T${time || DEFAULT_DUE_TIME}`;
}

/** The form value after the TIME field changed. Clearing the time falls back to
 *  the default rather than to an empty string: the column is a timestamp, so
 *  "no time" would silently become midnight, and midnight local is 22:00 UTC
 *  the day before (the trap `lib/datetime.ts` documents). */
export function withDueTime(prev: string, time: string): string {
  const { date } = splitDue(prev);
  if (!date) return "";
  return `${date}T${time || DEFAULT_DUE_TIME}`;
}

export const RECURRENCE_OPTIONS: { value: RecurrenceUnit | ""; label: string }[] = [
  { value: "", label: "One-off (no repeat)" },
  { value: "monthly", label: "Monthly" },
  { value: "quarterly", label: "Quarterly" },
  { value: "yearly", label: "Yearly" },
  { value: "custom", label: "Custom (every N days)" },
];

export function emptyTaskForm(
  defaultTenantId: number | null,
  contact: ContactRef = null,
  ownerUserId: number | null = null,
): TaskFormState {
  return {
    title: "",
    description: "",
    due_date: "",
    visibility: "company",
    tenant_id: defaultTenantId,
    owner_user_id: ownerUserId,
    recurrence: "",
    recurrence_interval: 1,
    links: [],
    contact,
    project_id: null,
  };
}

/** The stored due time as the clock on the wall here.
 *
 *  Until MOB-MAIL it was the stored string cut off after the minutes. That is
 *  UTC, and saving read the field as local time, so opening a task and saving it
 *  unchanged moved its due time by the offset, every time. A date without a time
 *  (midnight UTC) opens with the default. */
function dueToForm(due: string | null): string {
  if (!due) return "";
  return /T00:00/.test(due) ? `${due.slice(0, 10)}T${DEFAULT_DUE_TIME}` : apiToBusinessLocal(due);
}

export function taskToForm(t: Task): TaskFormState {
  return {
    title: t.title,
    description: t.description ?? "",
    due_date: dueToForm(t.due_date),
    visibility: t.visibility,
    tenant_id: t.tenant_id,
    owner_user_id: t.owner_user_id,
    recurrence: t.recurrence ?? "",
    recurrence_interval: t.recurrence_interval || 1,
    links: t.links ?? [],
    contact: t.contact_id && t.contact_type
      ? { id: t.contact_id, type: t.contact_type, label: t.contact_name ?? `#${t.contact_id}` }
      : null,
    project_id: t.project_id,
  };
}

export function taskFormToPayload(f: TaskFormState) {
  return {
    title: f.title.trim(),
    description: f.description.trim() || null,
    due_date: businessLocalToApi(f.due_date) || null,
    visibility: f.visibility,
    // Always SENT, including as null. The backend distinguishes "the client
    // said null" (no company, D138) from "the client said nothing" (default to
    // the active company) via `model_fields_set`, so omitting the key here
    // would make "no company" unsayable from this form.
    tenant_id: f.tenant_id,
    owner_user_id: f.owner_user_id,
    recurrence: f.recurrence || null,
    recurrence_interval: f.recurrence_interval,
    links: f.links.map((l) => l.trim()).filter(Boolean),
    contact_id: f.contact?.id ?? null,
    contact_type: f.contact?.type ?? null,
    project_id: f.project_id,
  };
}

export function describeRecurrence(recurrence: RecurrenceUnit | null, interval: number): string | null {
  switch (recurrence) {
    case "monthly": return "Every month";
    case "quarterly": return "Every quarter";
    case "yearly": return "Every year";
    case "custom": return `Every ${Math.max(1, interval)} days`;
    default: return null;
  }
}

/** "24 Dec", with the time only where somebody chose one: 09:00 is what the
 *  form fills in by itself (and the server, in UTC), and midnight UTC is a date
 *  without a time. */
export function formatDue(iso: string | null): string | null {
  if (!iso) return null;
  const time = formatTime(iso);
  const chosen = time !== DEFAULT_DUE_TIME && !/T0[09]:00/.test(iso);
  return chosen ? `${formatDayShort(iso)}, ${time}` : formatDayShort(iso);
}

/** A follow-up's day, which carries no time. */
export function formatDay(dateOnly: string | null): string | null {
  return dateOnly && formatDayShort(dateOnly);
}

export function contactHref(type: "person" | "company", id: number): string {
  return `/contacts/${type === "person" ? "persons" : "companies"}/${id}`;
}

/** Is this link a route in THIS app, or a document somewhere else?
 *
 * A leading slash is the whole test, and it is the same one the backend uses
 * (`services/task_links.py`). It decides which element renders the link, and
 * getting it wrong is visible either way round: an internal path in an
 * `<a href>` reloads the entire SPA to reach a page it already had, and an
 * absolute OneDrive URL handed to the router resolves to a route that does not
 * exist.
 */
export function isInternalLink(url: string): boolean {
  return url.startsWith("/");
}

/** What a link chip should SAY.
 *
 * FB8: an internal path used to fall through to the raw string, so the one
 * chip that mattered most read "🔗 /finance/invoices/42". It now names the
 * destination. (The `new URL()` below throws on a relative path — that is why
 * internal links are handled before it, not inside its catch.)
 */
export function linkLabel(url: string): string {
  if (isInternalLink(url)) {
    if (/^\/finance\/invoices\//.test(url)) return "Open invoice";
    if (/^\/finance\/incoming\//.test(url)) return "Open document";
    if (/^\/contacts\//.test(url)) return "Open contact";
    if (/^\/rentals\/bookings\//.test(url)) return "Open booking";
    return "Open in app";
  }
  try {
    const u = new URL(url);
    return u.hostname.replace(/^www\./, "") + (u.pathname !== "/" ? u.pathname : "");
  } catch {
    return url;
  }
}

export function taskErrorMessage(err: unknown, permissionMessage: string): string {
  if (axios.isAxiosError(err) && err.response?.status === 403) return permissionMessage;
  if (axios.isAxiosError(err) && err.response?.status === 404) return "This task no longer exists.";
  if (axios.isAxiosError(err) && err.response?.status === 422) return "Please check the task fields and try again.";
  if (axios.isAxiosError(err) && !err.response) return "No connection, so nothing was changed.";
  return "Something went wrong. Please try again.";
}
