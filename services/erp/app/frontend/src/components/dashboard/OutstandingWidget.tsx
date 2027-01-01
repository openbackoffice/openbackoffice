import { shortCompanyName } from "@/lib/tenantFormat";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { formatWithSign } from "@/lib/regional";
import WidgetCard from "@/components/dashboard/WidgetCard";
import { formatDayShort } from "@/lib/datetime";
import { ROW, RowList, RowText, cx } from "@/components/ui";
import type { CashflowItem, CashflowOut, CashflowTenant } from "@/lib/types";

function itemHref(item: CashflowItem): string {
  return item.kind === "invoice" ? `/finance/invoices/${item.id}` : `/finance/incoming/${item.id}`;
}

function Section({ label, items, currency }: { label: string; items: CashflowItem[]; currency: string }) {
  if (items.length === 0) return null;
  return (
    <div>
      <p className="text-xs text-gray-500">{label}</p>
      <div className="-mx-4 md:max-h-64 md:overflow-y-auto">
        <RowList label={label} className="!mx-0">
          {items.map((item) => (
            <li key={item.id}>
              <Link to={itemHref(item)} className={ROW}>
                <RowText
                  title={item.kind === "invoice" ? item.contact_name : item.label}
                  aside={formatWithSign(item.amount, currency)}
                  sub={item.kind === "invoice" ? item.label : undefined}
                  subAside={
                    item.overdue ? (
                      <span className="font-medium text-red-600">Overdue {formatDayShort(item.due_date)}</span>
                    ) : (
                      `Due ${formatDayShort(item.due_date)}`
                    )
                  }
                />
              </Link>
            </li>
          ))}
        </RowList>
      </div>
    </div>
  );
}

function TenantBlock({ t }: { t: CashflowTenant }) {
  const hasAnything = t.incoming.items.length > 0 || t.outgoing.items.length > 0;
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-baseline justify-between gap-x-2 mb-1">
        <p className="text-sm font-medium text-gray-700">
          {shortCompanyName(t.tenant_name)}
        </p>
        <p className="ml-auto text-sm tabular-nums whitespace-nowrap">
          <span className="text-emerald-600">{formatWithSign(t.incoming.total, t.currency)}</span>
          <span className="text-gray-400"> / </span>
          <span className="text-red-500">{formatWithSign(t.outgoing.total, t.currency)}</span>
        </p>
      </div>
      {!hasAnything ? (
        <p className="text-sm text-gray-400">Nothing outstanding.</p>
      ) : (
        <div className="space-y-2">
          <Section label="Receivable" items={t.incoming.items} currency={t.currency} />
          <Section label="Payable" items={t.outgoing.items} currency={t.currency} />
        </div>
      )}
    </div>
  );
}

// All open invoices, both directions, per company — the modern version of the
// old CRM's outstanding block, deliberately WITHOUT its "active projects"
// section (the operator 2026-07-15). At full width the companies sit side by side
// (tenant A left, tenant B right); the `companies` setting narrows to one firm.
//
// 14-B: each section scrolls inside its own box (D60), so a company with
// twenty open invoices no longer stretches the row it shares.
export default function OutstandingWidget({ span = 1, settings = {} }: {
  span?: 1 | 2;
  settings?: Record<string, unknown>;
}) {
  const { data } = useQuery<CashflowOut>({
    queryKey: ["dashboard-outstanding"],
    queryFn: () => api.get("/dashboard/outstanding").then((r) => r.data),
    refetchInterval: 60_000,
  });

  const companies = settings.companies;
  const tenants = (data?.tenants ?? []).filter(
    (t) => companies == null || companies === "all" || t.tenant_id === companies
  );
  const sideBySide = span === 2 && tenants.length > 1;

  return (
    <WidgetCard title="Outstanding invoices" linkTo="/finance" linkLabel="Finance">
      {!data ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : tenants.length === 0 ? (
        <p className="text-sm text-gray-400">No company selected.</p>
      ) : (
        <div className={cx(sideBySide ? "grid sm:grid-cols-2 gap-x-8 gap-y-4" : "space-y-4")}>
          {tenants.map((t) => <TenantBlock key={t.tenant_id} t={t} />)}
        </div>
      )}
    </WidgetCard>
  );
}
