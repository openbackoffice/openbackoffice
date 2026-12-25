import { useAuth } from "@/contexts/AuthContext";
import { useTenants } from "@/components/TenantBadge";
import { instanceCurrency } from "@/lib/regional";
import type { Jurisdiction } from "@/lib/types";

/** The ACTIVE company's labour-law package and currency (NI-4).
 *
 *  Staff is strictly bound to the active company, so this is the one question
 *  every Staff screen asks: which country's rules apply here, and what are the
 *  amounts in? `jurisdiction` is null for a company without one — then no
 *  SARS/UIF fields, no BCEA seed, no employment documents. The server refuses
 *  those routes on its own; hiding them here is only the courtesy.
 *
 *  `loaded` is false until /tenants/basic has answered. Screens show the
 *  South-African parts only once it is true, so a neutral company never sees
 *  them flash — and a South-African one waits a moment rather than guessing. */
export function useActiveCompany(): {
  loaded: boolean;
  jurisdiction: Jurisdiction | null;
  currency: string;
} {
  const { user } = useAuth();
  const tenants = useTenants();
  const active = tenants.find((t) => t.id === user?.default_tenant_id);
  return {
    loaded: active !== undefined,
    jurisdiction: active?.jurisdiction ?? null,
    currency: active?.currency ?? instanceCurrency(),
  };
}

/** Shown in Staff for a company without a jurisdiction. Same wording as the
 *  backend's `NO_JURISDICTION_NOTICE`. */
export const NO_JURISDICTION_NOTICE =
  "No jurisdiction is set for this company, so no country's labour rules are applied: " +
  "no public holidays in leave counting, no statutory leave types, no employment documents.";
