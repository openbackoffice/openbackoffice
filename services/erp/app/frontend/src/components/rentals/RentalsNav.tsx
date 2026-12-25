import type { ReactNode } from "react";
import ModuleNav from "@/components/ModuleNav";
import { PageHeader } from "@/components/ui";

// Sub-navigation shared by the rentals top-level pages. Unlike StaffNav there
// is NO company switcher here: the module is cross-tenant by design (scope-sync
// 2026-07-20) — every list shows both companies, tenant is just a badge.
// Templates are open to ALL users since the test round 2026-07-23 (#31).

export default function RentalsNav() {
  const links = [
    { to: "/rentals", label: "Properties", end: true },
    { to: "/rentals/calendar", label: "Booking calendar" },
    { to: "/rentals/templates", label: "Checklist templates" },
    { to: "/rentals/guest-templates", label: "Guest emails" },
    { to: "/rentals/booking-mails", label: "Booking mails" },
    { to: "/rentals/payments", label: "Payments" },
    { to: "/rentals/indemnities", label: "Indemnities" },
  ];

  return <ModuleNav ariaLabel="Rentals sections" links={links} />;
}

/** Shared scaffold of every rentals top-level page — same anti-jitter rules as
 *  StaffShell: the title is always there, the actions slot always reserves
 *  button height, the nav row has a fixed height. */
export function RentalsShell({
  actions,
  children,
}: {
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="space-y-4">
      <PageHeader
        title="Rentals"
        actions={actions}
        // The reservation that used to be a wrapper div here (MOB-1): two of
        // the eight rentals pages pass no actions, and without it the nav row
        // jumps as you move between them. The wrapper had to go because it made
        // a page's three buttons into one DOM child, which is what the header's
        // overflow counts — see `reserveActions` in `components/ui`.
        reserveActions
      />
      <RentalsNav />
      {children}
    </div>
  );
}
