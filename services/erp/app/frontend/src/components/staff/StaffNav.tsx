import type { ReactNode } from "react";
import ModuleNav from "@/components/ModuleNav";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InboxSummary } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { PageHeader } from "@/components/ui";
import { Link } from "react-router-dom";
import { NO_JURISDICTION_NOTICE, useActiveCompany } from "@/lib/jurisdiction";

// Sub-navigation shared by all staff top-level pages, plus the active-company
// switcher. Staff is strictly tenant-bound (class 4, no ?tenant= escape), so
// managing the other company's staff means switching the global active tenant —
// the documented 4a semantics. The switcher lives here because the sidebar one
// was removed (decision 2026-07-13).
//
// Approvals + kiosk inbox were consolidated onto ONE Inbox page (the operator’s
// feedback 2026-07-19); the red count badge is the app-style notification dot.

/** Pending items (approvals + new kiosk messages) of the ACTIVE company — the
 * nav badge stays tenant-scoped; the dashboard tile shows both companies. */
export function useInboxSummary() {
  return useQuery<InboxSummary>({
    queryKey: ["staff-inbox-summary"],
    queryFn: () => api.get("/staff/inbox/summary").then((r) => r.data),
    refetchInterval: 60_000,
  });
}

export default function StaffNav() {
  const { user } = useAuth();
  const { data: summary } = useInboxSummary();
  const active = summary?.tenants.find((t) => t.tenant_id === user?.default_tenant_id);
  const pending = active ? active.pending_approvals + active.new_kiosk_items : 0;

  const links = [
    { to: "/staff", label: "Employees", end: true },
    { to: "/staff/absences", label: "Absence calendar" },
    { to: "/staff/inbox", label: "Inbox", badge: pending },
    { to: "/staff/reminders", label: "Reminders" },
    { to: "/staff/thirteenth-cheque", label: "13th cheque" },
  ];

  // Every part of this row has a FIXED height (pills h-7 inside p-0.5, badge
  // 16px inside the pill's 28px, switcher dense h-7): the badge count loading
  // in used to grow the row by a few pixels, which read as the sub-menu
  // jumping between pages (the operator 2026-07-27).
  return (
    <div className="flex items-center justify-between flex-wrap gap-3">
      {/* Scrolls sideways rather than wrapping (14-D). Thirteen pills need
          806px at the 150% text scale and get 601 in a 1024 window. Wrapping
          would give the strip a second row and undo the fixed height above —
          the exact "sub-menu jumps between pages" bug 14-C measured away. A
          scroll strip keeps every page's nav 34px tall at every scale.
          The strip itself moved to `ModuleNav` in 23-B: it was the fourth
          identical copy, and only two of the four actually scrolled. */}
      <ModuleNav ariaLabel="Staff sections" links={links} />
      <ActiveCompanySwitcher />
    </div>
  );
}

/** The shared scaffold of every staff top-level page: one PageHeader that is
 *  always titled "Staff" and always in the same place, the sub-navigation
 *  directly under it, then the page's own content. The 13th-cheque page used
 *  to skip the header entirely, so the title vanished and everything shifted
 *  up when you clicked it (the operator 2026-07-27) — with the shell that class of
 *  drift cannot recur. Page-specific controls ride in `actions`. */
export function StaffShell({
  actions,
  children,
}: {
  actions?: ReactNode;
  children: ReactNode;
}) {
  // NI-0 N5 / NI-4: say which country's labour law this module applies, on
  // every staff page — and say it plainly when it applies none.
  const { loaded, jurisdiction } = useActiveCompany();
  const { user } = useAuth();
  return (
    <div className="space-y-4">
      {/* The actions container always reserves button height (min-h-9), even on
          pages without actions — otherwise the header row is 8px shorter there
          and the sub-navigation visibly jumps between pages. */}
      <PageHeader
        title="Staff"
        subtitle={loaded && jurisdiction ? jurisdiction.staff_notice : undefined}
        actions={actions}
        // Same reservation, same reason as Rentals (MOB-1).
        reserveActions
      />
      <StaffNav />
      {loaded && !jurisdiction && (
        <p className="text-sm text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2">
          {NO_JURISDICTION_NOTICE}{" "}
          {user?.role === "admin" ? (
            <Link to="/settings/company" className="underline">Set one in Company settings.</Link>
          ) : (
            "An admin can set one in Company settings."
          )}
        </p>
      )}
      {children}
    </div>
  );
}
