import type { ReactNode } from "react";
import ModuleNav from "@/components/ModuleNav";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";
import { PageHeader } from "@/components/ui";
import { useIsMobile } from "@/lib/useIsMobile";

// Sub-navigation for the POS, built on the StaffShell pattern rather than a new
// one. POS is tenant-BOUND (D83): a price list and a till belong to one company,
// so selling for the other means switching the active company here — the same
// semantics Staff has, and the reason the switcher sits in the module rather
// than in the sidebar (decision 2026-07-13).
//
const POS_LINKS = [
  { to: "/pos", label: "Sell", end: true },
  { to: "/pos/products", label: "Products" },
  { to: "/pos/journal", label: "Day end" },
];

export default function PosNav() {
  return <ModuleNav ariaLabel="POS sections" links={POS_LINKS} />;
}

/** The shared scaffold of every POS page: one header, always titled the same,
 *  always in the same place, then the sub-navigation, then the page. */
export function PosShell({
  actions,
  compact = false,
  children,
}: {
  actions?: ReactNode;
  /** The till's layout (the operator 2026-10-16, on the Bitcoinize): the
   *  sub-navigation and the page's own controls share ONE row, on a desktop the
   *  header's, so the products start right under it.
   *  The company switcher is left out here — the till always sells for tenant B
   *  — and stays on Products and Day end, where switching is still possible. */
  compact?: boolean;
  children: ReactNode;
}) {
  const isMobile = useIsMobile();
  if (compact) {
    return isMobile ? (
      <div className="space-y-2">
        <PageHeader title="Point of sale" />
        <div className="-mr-2 flex items-center">
          <div className="min-w-0 flex-1">
            <PosNav />
          </div>
          {actions}
        </div>
        {children}
      </div>
    ) : (
      <div className="space-y-4">
        <PageHeader
          title="Point of sale"
          actions={
            <>
              <PosNav />
              {actions}
            </>
          }
        />
        {children}
      </div>
    );
  }
  return (
    <div className="space-y-4">
      <PageHeader title="Point of sale" actions={actions} scope={<ActiveCompanySwitcher />} />
      <PosNav />
      {children}
    </div>
  );
}
