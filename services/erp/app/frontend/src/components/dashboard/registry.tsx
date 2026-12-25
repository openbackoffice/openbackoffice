import { shortCompanyName } from "@/lib/tenantFormat";
import { ComponentType } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import StatTilesWidget from "@/components/dashboard/StatTilesWidget";
import StaffInboxWidget from "@/components/dashboard/StaffInboxWidget";
import CashflowWidget from "@/components/dashboard/CashflowWidget";
import OutstandingWidget from "@/components/dashboard/OutstandingWidget";
import EmailWidget from "@/components/dashboard/EmailWidget";
import BookingsWidget from "@/components/dashboard/BookingsWidget";
import PosWidget from "@/components/dashboard/PosWidget";
import CollaborationWidget from "@/components/dashboard/CollaborationWidget";
import BoardWidget from "@/components/dashboard/BoardWidget";
import TasksPage from "@/pages/TasksPage";
import CalendarPage, { type View } from "@/pages/CalendarPage";
import { Select } from "@/components/ui";

/** Every widget receives its effective width and stored settings; components
 *  that don't care simply ignore them. */
export interface WidgetComponentProps {
  span: 1 | 2;
  settings: Record<string, unknown>;
}

export interface SettingsEditorProps {
  settings: Record<string, unknown>;
  onChange: (settings: Record<string, unknown>) => void;
}

export interface WidgetDef {
  key: string;
  /** Shown in the customize panel. */
  title: string;
  description: string;
  /** Default grid width on desktop (1 = half, 2 = full row) — the user can
   *  override per widget since the 2026-07-25 feedback round. */
  defaultSpan: 1 | 2;
  Component: ComponentType<WidgetComponentProps>;
  /** Optional widget-specific controls in the customize panel. Keys must be
   *  whitelisted in the backend (WIDGET_SETTING_VALIDATORS). */
  SettingsEditor?: ComponentType<SettingsEditorProps>;
}

function CalendarSettingsEditor({ settings, onChange }: SettingsEditorProps) {
  const view = typeof settings.view === "string" ? settings.view : "week";
  return (
    <label className="flex items-center gap-1.5 text-xs text-gray-500">
      View
      <Select
        dense
        value={view}
        onChange={(e) => onChange({ ...settings, view: e.target.value })}
      >
        <option value="week">Week</option>
        <option value="month">Month</option>
        <option value="list">List</option>
      </Select>
    </label>
  );
}

function CompaniesSettingsEditor({ settings, onChange }: SettingsEditorProps) {
  const { data: tenants = [] } = useQuery<{ id: number; display_name: string }[]>({
    queryKey: ["tenants-basic"],
    queryFn: () => api.get("/tenants/basic").then((r) => r.data),
    staleTime: 300_000,
  });
  const value = settings.companies == null || settings.companies === "all"
    ? "all"
    : String(settings.companies);
  return (
    <label className="flex items-center gap-1.5 text-xs text-gray-500">
      Companies
      <Select
        dense
        value={value}
        onChange={(e) => onChange({
          ...settings,
          companies: e.target.value === "all" ? "all" : Number(e.target.value),
        })}
      >
        <option value="all">Both</option>
        {tenants.map((t) => (
          <option key={t.id} value={t.id}>{shortCompanyName(t.display_name)}</option>
        ))}
      </Select>
    </label>
  );
}

// Frontend mirror of the backend registry (api/v1/dashboard.py). The backend
// list is authoritative for validation and defaults; unknown keys coming from
// the API are simply not rendered here.
export const WIDGET_REGISTRY: Record<string, WidgetDef> = {
  stat_tiles: {
    key: "stat_tiles",
    title: "Task counters",
    description: "Open / due-soon / overdue tiles that filter the task list.",
    defaultSpan: 2,
    Component: StatTilesWidget,
  },
  staff_inbox: {
    key: "staff_inbox",
    title: "Staff inbox",
    description: "Pending approvals and kiosk reports, both companies.",
    defaultSpan: 1,
    Component: StaffInboxWidget,
  },
  cashflow: {
    key: "cashflow",
    title: "Cashflow (7 days)",
    description: "Expected money in / out / net per company; hover lists the documents.",
    defaultSpan: 1,
    Component: CashflowWidget,
    SettingsEditor: CompaniesSettingsEditor,
  },
  outstanding: {
    key: "outstanding",
    title: "Outstanding invoices",
    description: "All open receivables and payables per company.",
    defaultSpan: 1,
    Component: OutstandingWidget,
    SettingsEditor: CompaniesSettingsEditor,
  },
  email: {
    key: "email",
    title: "Email",
    description: "Unread count and the latest messages from the shared inbox.",
    defaultSpan: 1,
    Component: EmailWidget,
  },
  bookings: {
    key: "bookings",
    title: "Upcoming bookings",
    description: "Next arrivals and current stays from the rentals module.",
    defaultSpan: 1,
    Component: BookingsWidget,
  },
  tasks: {
    key: "tasks",
    title: "Task manager",
    description: "The full task list with follow-ups, filters and editing.",
    defaultSpan: 2,
    Component: TasksPage,
  },
  calendar: {
    key: "calendar",
    title: "Calendar",
    description: "The aggregated calendar. Pick the default view below.",
    defaultSpan: 2,
    // settings defaults defensively: during an HMR half-state the board once
    // rendered widgets without props (caught by the route ErrorBoundary).
    Component: ({ span = 2, settings = {} }: WidgetComponentProps) => (
      <CalendarPage
        span={span}
        defaultView={(typeof settings.view === "string" ? settings.view : "week") as View}
      />
    ),
    SettingsEditor: CalendarSettingsEditor,
  },
  pos: {
    key: "pos",
    title: "Till",
    description:
      "Quick keys for your starred products, plus today's takings. A tap opens the till with the product in the basket.",
    defaultSpan: 1,
    Component: PosWidget,
  },
  board: {
    key: "board",
    title: "Board",
    description: "How many tasks stand in each lane. A click opens the board.",
    defaultSpan: 1,
    Component: BoardWidget,
  },
  // The key is `streams` for a reason (Session 22-B). This was the Streams
  // placeholder; the backend drops a stored key the registry no longer knows
  // and re-appends a new one at its DEFAULT, so renaming it would have switched
  // the card off for anyone who had turned the placeholder on. Everything the
  // user sees changed; the identifier deliberately did not.
  streams: {
    key: "streams",
    title: "Streams",
    description: "The latest posts across your channels. A click opens the channel.",
    defaultSpan: 1,
    Component: CollaborationWidget,
  },
};
