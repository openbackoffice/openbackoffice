import { useEffect, useMemo } from "react";
import { useAuth } from "@/contexts/AuthContext";
import { useTenants } from "@/components/TenantBadge";
import { tenantAccentCss } from "@/lib/tenantAccent";

const STYLE_ID = "tenant-accents";

/**
 * Paints the app in the active company's accent — and gives every company its
 * colour for the badges.
 *
 * Everything accent-coloured resolves through the `--accent*` CSS variables,
 * and `[data-tenant="<slug>"]` redefines those. So the entire switch is one
 * attribute on <html> — no component needs to know which company is active,
 * and nothing re-renders to change colour.
 *
 * Since NI-2 the `[data-tenant]` blocks are not in tokens.css any more: they are
 * written here, from each company's `accent_color`, into one <style> element
 * (lib/tenantAccent.ts). A company created in Settings is coloured the moment
 * the tenant list reloads.
 *
 * Deliberately keyed on the tenant NAME (the slug), not its id: ids differ
 * between the dev database and the staging copy, and the finance pages scope
 * their subtree with the same attribute.
 *
 * Note this colours the chrome by ACTIVE company only. Cross-tenant modules
 * (CRM, Tasks, Dashboard) still show rows from several companies, and those
 * carry their own TenantBadge — see docs/design-system.md.
 */
export function useTenantTheme(): void {
  const { user } = useAuth();
  const tenants = useTenants();
  const activeName = tenants.find((t) => t.id === user?.default_tenant_id)?.name;
  const css = useMemo(() => tenantAccentCss(tenants), [tenants]);

  useEffect(() => {
    let el = document.getElementById(STYLE_ID) as HTMLStyleElement | null;
    if (!el) {
      el = document.createElement("style");
      el.id = STYLE_ID;
      document.head.appendChild(el);
    }
    el.textContent = css;
  }, [css]);

  useEffect(() => {
    const root = document.documentElement;
    if (activeName) root.dataset.tenant = activeName;
    else delete root.dataset.tenant;
  }, [activeName]);
}
