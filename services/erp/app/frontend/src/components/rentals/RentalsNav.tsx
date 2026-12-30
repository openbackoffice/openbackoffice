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

/** Shared scaffold of every rentals top-level page: the title, the sections, the
 *  page. */
export function RentalsShell({
  actions,
  children,
}: {
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="space-y-4">
      <PageHeader title="Rentals" actions={actions} />
      <RentalsNav />
      {children}
    </div>
  );
}
