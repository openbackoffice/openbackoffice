import type { ReactNode } from "react";
import ModuleNav from "@/components/ModuleNav";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";
import { PageHeader } from "@/components/ui";

// Sub-navigation for the POS, built on the StaffShell pattern rather than a new
// one. POS is tenant-BOUND (D83): a price list and a till belong to one company,
// so selling for the other means switching the active company here — the same
// semantics Staff has, and the reason the switcher sits in the module rather
// than in the sidebar (decision 2026-07-13).
//
// The fixed heights are not decoration: every element in the row is h-7 inside
// p-0.5, because a row that grows when something loads reads as the sub-menu
// jumping between pages (measured away in 14-C, the operator 2026-07-27).

const POS_LINKS = [
  { to: "/pos", label: "Sell", end: true },
  { to: "/pos/products", label: "Products" },
  { to: "/pos/journal", label: "Day end" },
];

export default function PosNav() {
  return (
    <div className="flex items-center justify-between flex-wrap gap-3">
      <ModuleNav ariaLabel="POS sections" links={POS_LINKS} />
      <ActiveCompanySwitcher />
    </div>
  );
}

/** The shared scaffold of every POS page: one header, always titled the same,
 *  always in the same place, then the sub-navigation, then the page. The
 *  actions container reserves button height even where there are no actions —
 *  without it the header row is shorter on those pages and the nav below it
 *  visibly shifts when you switch tabs. */
export function PosShell({
  actions,
  compact = false,
  children,
}: {
  actions?: ReactNode;
  /** The till's layout (the operator 2026-10-16, on the Bitcoinize): the
   *  sub-navigation and the page's own controls share the header, so the
   *  products start right under its rule instead of three rows further down.
   *  The company switcher is left out here — the till always sells for tenant B
   *  — and stays on Products and Day end, where switching is still possible. */
  compact?: boolean;
  children: ReactNode;
}) {
  if (compact) {
    return (
      <div className="space-y-4">
        <PageHeader
          title="Point of sale"
          actions={
            <div className="w-full flex items-center gap-2 flex-wrap md:justify-end">
              <ModuleNav ariaLabel="POS sections" links={POS_LINKS} />
              {actions}
            </div>
          }
        />
        {children}
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <PageHeader
        title="Point of sale"
        actions={actions}
        // Same reservation, same reason as Rentals (MOB-1).
        reserveActions
      />
      <PosNav />
      {children}
    </div>
  );
}
