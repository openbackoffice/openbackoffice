import { useState } from "react";
import { shortCompanyName } from "@/lib/tenantFormat";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { currencySymbol, formatAmount, formatWithSign } from "@/lib/regional";
import WidgetCard from "@/components/dashboard/WidgetCard";
import { MENU_BACKDROP_Z, MENU_Z, ScrollArea, TOUCH_TARGET, cx } from "@/components/ui";
import { useIsMobile, useIsTouchDevice } from "@/lib/useIsMobile";
import type { CashflowItem, CashflowOut } from "@/lib/types";
import { formatDayShort } from "@/lib/datetime";

function itemHref(item: CashflowItem): string {
  return item.kind === "invoice" ? `/finance/invoices/${item.id}` : `/finance/incoming/${item.id}`;
}

// A figure with a hover popover listing the documents behind it (the operator’s
// spec 2026-07-15: "Kachel/Zahl mit Hover-Over das die einzelnen fälligen
// Posten listet, Klick → Rechnung").
//
// The amount truncates with the full value in `title` rather than overflowing:
// a money figure must never push its neighbour out of the tile. `align` flips
// the popover for the right-hand column so it cannot leave the viewport.
function FlowFigure({ label, total, currency, items, tone, size, align = "left" }: {
  label: string;
  total: string;
  currency: string;
  items: CashflowItem[];
  tone: string;
  size: string;
  align?: "left" | "right";
}) {
  const isMobile = useIsMobile();
  const amount = formatWithSign(total, currency);
  // A finger opens the list with a tap and closes it with one beside it; without
  // a mouse the hover never came (MOB-MAIL, 2026-12-29).
  const onTouch = useIsTouchDevice();
  const [open, setOpen] = useState(false);
  const hasItems = items.length > 0;
  return (
    <div className="relative group min-w-0">
      <p className="text-xs text-gray-400">{label}</p>
      <p
        title={amount ?? undefined}
        role={onTouch && hasItems ? "button" : undefined}
        aria-haspopup={onTouch && hasItems ? "menu" : undefined}
        aria-expanded={onTouch && hasItems ? open : undefined}
        onClick={onTouch && hasItems ? () => setOpen((v) => !v) : undefined}
        className={cx(
          "font-semibold tabular-nums truncate",
          size,
          tone,
          hasItems && "cursor-help underline decoration-dotted decoration-gray-300 underline-offset-2",
        )}
      >
        {isMobile ? formatAmount(total, 0) : amount}
      </p>
      {onTouch && open && (
        <div className={cx("fixed inset-0", MENU_BACKDROP_Z)} onClick={() => setOpen(false)} />
      )}
      {hasItems && (
        <div
          className={cx(
            "absolute top-full pt-1 w-72",
            onTouch ? cx(MENU_Z, !open && "hidden") : "z-20 hidden group-hover:block",
            // The middle column of three on a phone: right-aligned to it, the
            // list would start 55px left of the screen.
            align === "right" ? "right-0 max-md:right-auto max-md:-left-24" : "left-0",
          )}
        >
          <ScrollArea max="md" className="bg-card border border-border rounded-lg shadow-overlay p-2 space-y-0.5">
            {items.map((item) => (
              <Link
                key={`${item.kind}-${item.id}`}
                to={itemHref(item)}
                className={cx(
                  "flex items-baseline justify-between gap-2 px-2 py-1 rounded hover:bg-gray-100 text-xs",
                  "max-md:items-center",
                  TOUCH_TARGET,
                )}
              >
                <span className="min-w-0 truncate">
                  <span className="text-gray-900">{item.label}</span>
                  {item.kind === "invoice" && (
                    <span className="text-gray-400"> · {item.contact_name}</span>
                  )}
                </span>
                <span className="whitespace-nowrap tabular-nums text-gray-700">
                  {formatWithSign(item.amount, currency)}
                  <span className={cx("ml-1.5", item.overdue ? "text-red-500" : "text-gray-400")}>
                    {formatDayShort(item.due_date)}
                  </span>
                </span>
              </Link>
            ))}
          </ScrollArea>
        </div>
      )}
    </div>
  );
}

// Expected money movement over the next 7 days, split per company and never
// aggregated (both are ZAR, but the operator wants the naked numbers per firm).
// In = open outgoing invoices due inside the window, ALL overdue ones
// included regardless of age; out = approved incoming invoices, same rule.
// At full width the companies sit side by side; the `companies` setting
// narrows the widget to one firm (feedback round 2026-07-25).
export default function CashflowWidget({ span = 1, settings = {} }: {
  span?: 1 | 2;
  settings?: Record<string, unknown>;
}) {
  const isMobile = useIsMobile();
  const { data } = useQuery<CashflowOut>({
    queryKey: ["dashboard-cashflow"],
    queryFn: () => api.get("/dashboard/cashflow").then((r) => r.data),
    refetchInterval: 60_000,
  });

  const companies = settings.companies;
  const tenants = (data?.tenants ?? []).filter(
    (t) => companies == null || companies === "all" || t.tenant_id === companies
  );
  const sideBySide = span === 2 && tenants.length > 1;

  // The figure grows only when the column it sits in actually got wider: full
  // span with a single company is the one case with real room to spend.
  const figureSize = span === 2 && !sideBySide ? "text-lg" : "text-base";

  return (
    <WidgetCard title="Cashflow, 7 days" linkTo="/finance" linkLabel="Finance">
      {!data ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : tenants.length === 0 ? (
        <p className="text-sm text-gray-400">No company selected.</p>
      ) : (
        <div className={sideBySide ? "grid sm:grid-cols-2 gap-x-8 gap-y-4" : "space-y-4"}>
          {tenants.map((t) => {
            const net = Number(t.net);
            return (
              <div key={t.tenant_id} className="min-w-0">
                <p className="text-xs font-medium text-gray-700 mb-1.5 truncate">
                  {shortCompanyName(t.tenant_name)}
                  {/* On a phone the currency stands here once instead of in front
                      of three figures: "CHF 12 500.00" ended in an ellipsis. */}
                  {isMobile && ` · ${currencySymbol(t.currency)}`}
                </p>
                <div className="grid grid-cols-3 gap-3">
                  <FlowFigure
                    label="In"
                    total={t.incoming.total}
                    currency={t.currency}
                    items={t.incoming.items}
                    tone="text-emerald-600"
                    size={figureSize}
                  />
                  <FlowFigure
                    label="Out"
                    total={t.outgoing.total}
                    currency={t.currency}
                    items={t.outgoing.items}
                    tone="text-red-500"
                    size={figureSize}
                    align="right"
                  />
                  <div className="min-w-0">
                    <p className="text-xs text-gray-400">Net</p>
                    <p
                      title={formatWithSign(t.net, t.currency) ?? undefined}
                      className={cx(
                        "font-semibold tabular-nums truncate",
                        figureSize,
                        net >= 0 ? "text-gray-900" : "text-red-600",
                      )}
                    >
                      {isMobile ? formatAmount(t.net, 0) : formatWithSign(t.net, t.currency)}
                    </p>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </WidgetCard>
  );
}
