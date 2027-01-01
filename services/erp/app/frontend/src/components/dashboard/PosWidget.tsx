import { shortCompanyName } from "@/lib/tenantFormat";
import { useNavigate } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatMoney } from "@/lib/invoiceFormat";
import { formatWithSign } from "@/lib/regional";
import WidgetCard from "@/components/dashboard/WidgetCard";
import TenantBadge, { useTenantCurrency } from "@/components/TenantBadge";
import { useAuth } from "@/contexts/AuthContext";
import { Button, EmptyState } from "@/components/ui";
import type { PosProduct, PosToday } from "@/lib/types";

// The till, on the dashboard (the operator 2026-07-31: "Ich würde das widget eher als
// POS brauchen. Dass man sich eine auswahl (favoriten) von produkten da anzeigen
// lassen kann").
//
// D126: a tap puts the product in the basket and opens the till. It deliberately
// does NOT complete a sale here. A sale has a receipt number, a payment method,
// a VAT split and a QR handover, and building a second place where all of that
// can happen would mean two implementations of the one flow this business is
// audited on. The widget is the quick start; /pos/sell stays the till.
//
// Today's takings stay as a footer line. They were the whole widget until now,
// and they are still the number you glance at — just not the reason to open the
// dashboard. Deliberately NOT folded into Cashflow or Outstanding: those two are
// about money still expected, this is money already in the drawer (D85).
//
// The quick keys are CROSS-COMPANY, the sale is not (D145, the operator 2026-07-31:
// "favorisierte produkte sollen immer angezeigt werden im dashboard widget -
// egal, welcher tenant in einem modul mal angewählt wurde").
//
// They used to follow the active company, which read as a bug from the outside:
// switching to tenant A inside Staff emptied the till widget on a dashboard that is
// otherwise company-independent, and the products looked deleted. The fix cannot
// simply be to show them all, because `create_sale` refuses a product outside the
// active company (D83) — a till belongs to one company at a time, and it has to,
// or tenant A's VAT would be applied to a tenant B sale.
//
// So a tap on a foreign product SWITCHES the active company and then opens the
// till there. That is what the seller means by tapping it, and the badge on each
// tile says which company they are about to sell in before they touch it.
//
// Today's takings stay tied to the active company, because that number IS a
// company's drawer and summing two would answer a question nobody asked.


export default function PosWidget() {
  const navigate = useNavigate();
  const { user, switchTenant } = useAuth();
  const currencyOf = useTenantCurrency();

  const { data: today } = useQuery<PosToday>({
    queryKey: ["dashboard-pos-today"],
    queryFn: () => api.get("/dashboard/pos-today").then((r) => r.data),
    // A sale rung up on the till should show here without a reload; the same
    // staleness caught the operator out on the day-end screen in Session 16.
    refetchInterval: 60_000,
    staleTime: 0,
  });

  const { data: favourites = [], isLoading } = useQuery<PosProduct[]>({
    queryKey: ["pos-favourites"],
    queryFn: () =>
      api
        // `tenant: "all"` is what makes this independent of whatever company a
        // module was last switched to. `tenant_scope` on the backend still
        // limits it to companies this user may hold, so "all" means "all of
        // mine", never "all that exist".
        .get("/pos/products", { params: { favourites: true, active: true, tenant: "all" } })
        .then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  /** Hand the basket over in router state rather than the URL. The till already
   *  documents why the basket is not a query param: a half-rung-up sale that
   *  survives a browser back button is worse than one that does not, because the
   *  seller cannot tell which of the two states the screen is in. */
  async function startSale(product: PosProduct) {
    // Switch FIRST, then navigate. The other order lands on a till that is
    // still showing the previous company while a request is in flight, and the
    // sale would be rung up against whichever one won the race.
    if (product.tenant_id !== user?.default_tenant_id) {
      await switchTenant(product.tenant_id);
    }
    // The till is `/pos` itself, not `/pos/sell` — it is the module's index
    // route (App.tsx), with products and day end hanging off it.
    navigate("/pos", { state: { prefill: { [product.id]: 1 } } });
  }

  return (
    <WidgetCard title="Till" linkTo="/pos" linkLabel="Open till">
      <div className="space-y-3">
        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : favourites.length === 0 ? (
          <EmptyState
            title="No quick keys yet"
            hint="Star a product in the price list and it appears here."
            action={
              <Button size="sm" onClick={() => navigate("/pos/products")}>
                Open price list
              </Button>
            }
          />
        ) : (
          // Column COUNT from a rem measure, not a px breakpoint (the 14-D rule):
          // a media query cannot see the text scale, and at 150% a fixed
          // three-across grid squeezes the price off the tile.
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(7rem,100%),1fr))] gap-2">
            {favourites.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => startSale(p)}
                title={
                  p.tenant_id === user?.default_tenant_id
                    ? `Start a sale with ${p.name}`
                    : `Switch company and start a sale with ${p.name}`
                }
                className="text-left rounded-xl border border-border bg-card p-2.5 hover:bg-card-raised hover:border-border-strong transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 min-w-0"
              >
                <span className="block text-sm font-medium text-gray-900 leading-snug truncate">
                  {p.name}
                </span>
                <span className="flex flex-wrap items-baseline justify-between gap-x-1.5 mt-0.5 min-w-0">
                  <span className="text-sm text-gray-500 tabular-nums">
                    {formatMoney(p.price, currencyOf(p.tenant_id))}
                  </span>
                  {/* Which drawer this rings into. Shown on every tile rather
                      than only on foreign ones: a badge that appears and
                      disappears as the active company changes is exactly the
                      instability this fix is removing. */}
                  <TenantBadge tenantId={p.tenant_id} short className="shrink-0" />
                </span>
              </button>
            ))}
          </div>
        )}

        <div className="flex items-baseline justify-between gap-2 pt-2 border-t border-border">
          <span className="text-xs text-gray-500">
            Today
            {today && (
              <span className="text-gray-400">
                {" · "}
                {today.sale_count} {today.sale_count === 1 ? "sale" : "sales"}
                {" · "}
                {shortCompanyName(today.tenant_name)}
              </span>
            )}
          </span>
          <span className="text-lg font-semibold text-gray-900 tabular-nums">
            {today ? formatWithSign(today.total, today.currency) : "—"}
          </span>
        </div>

        {/* Voids are shown, not hidden: a day-end that quietly drops them is how
            a gap in the receipt numbers becomes unexplainable. */}
        {today && today.voided_count > 0 && (
          <p className="text-xs text-gray-400">
            {today.voided_count} voided {today.voided_count === 1 ? "sale" : "sales"}, not counted.
          </p>
        )}
      </div>
    </WidgetCard>
  );
}
