import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { shortCompanyName } from "@/lib/tenantFormat";
import type { TenantBasic } from "@/lib/types";
import { instanceCurrency } from "@/lib/regional";

// CRM is cross-tenant (decision 2026-07-10): every contact carries a visible
// tenant badge instead of being filtered by the active tenant.

export function useTenants() {
  const { data: tenants = [] } = useQuery<TenantBasic[]>({
    queryKey: ["tenants-basic"],
    queryFn: () => api.get("/tenants/basic").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  return tenants;
}

/** NI-2 b2: a company's currency — its own, else the installation's. Returns
 *  a lookup so one call covers a list that spans companies. Before
 *  /tenants/basic has loaded (or for a company the viewer may not see) it
 *  answers with the installation's currency, which is right for every company
 *  without an override. */
export function useTenantCurrency(): (tenantId: number | null | undefined) => string {
  const tenants = useTenants();
  return (tenantId) => tenants.find((t) => t.id === tenantId)?.currency ?? instanceCurrency();
}

// The company's own colour (Session 14-A; per company since NI-2). This and
// MailboxBadge are the ONLY places where a company's colour is named directly —
// everywhere else the UI uses `accent-*`, which follows whichever company is
// active. So a mixed cross-tenant list stays readable at a glance without
// reading the label.
//
// How: the badge carries `data-tenant={slug}`, which makes the `tenant-*`
// ramp resolve to THIS company's colour (lib/tenantAccent.ts writes one block
// per company). Until NI-2 it was a map of two slugs to two named ramps, and a
// company created later came out grey.
export const TENANT_BADGE_STYLE = "text-tenant-700 bg-tenant-50 border-tenant-200";
export const NEUTRAL_BADGE_STYLE = "text-gray-600 bg-gray-50 border-gray-200";

export default function TenantBadge({
  tenantId,
  className = "",
  short = false,
  plain = false,
}: {
  /** Null since the 22-B feedback round: tasks and projects may belong to no
   *  single company (D138), and a row without one simply has no badge. Handled
   *  here rather than at ~20 call sites — the component already renders nothing
   *  for an unknown id, so "no company" is the same answer for the same reason.
   *  A screen that wants to SAY "no company" says it itself; see BoardPage. */
  tenantId: number | null;
  className?: string;
  /** Drop the legal form: "tenant A (Pty) Ltd" becomes "tenant A".
   *
   *  For a badge riding next to a name in a narrow card, the full registered
   *  name takes more room than the name it qualifies — in the finance card grid
   *  it pushed every recipient down to "Katja S…". The colour already says
   *  which company this is; the label only has to confirm it, and the full name
   *  stays one hover away. */
  short?: boolean;
  /** Only the short name in the company's colour, no box around it: for the
   *  second line of a `RowText`, where it stands between other words. */
  plain?: boolean;
}) {
  const tenants = useTenants();
  if (tenantId === null) return null;
  const tenant = tenants.find((t) => t.id === tenantId);
  if (!tenant) return null;
  // A company without a colour stays neutral rather than borrowing the
  // default blue: grey says "no colour chosen", blue would say "this one".
  const coloured = Boolean(tenant.accent_color);
  const style = coloured ? TENANT_BADGE_STYLE : NEUTRAL_BADGE_STYLE;
  const label = short || plain ? shortCompanyName(tenant.display_name) : tenant.display_name;
  if (plain) {
    return (
      <span
        data-tenant={coloured ? tenant.name : undefined}
        title={tenant.display_name}
        className={`whitespace-nowrap ${coloured ? "text-tenant-700" : "text-gray-600"} ${className}`}
      >
        {label}
      </span>
    );
  }
  return (
    <span
      data-tenant={coloured ? tenant.name : undefined}
      title={short ? tenant.display_name : undefined}
      className={`text-xs font-medium px-1.5 py-0.5 rounded border whitespace-nowrap ${style} ${className}`}
    >
      {label}
    </span>
  );
}
