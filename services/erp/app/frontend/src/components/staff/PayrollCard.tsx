/* Monthly wage bill of the active company (Session 4g).
 *
 * It lived on the Finance page until 2026-07-26, and the operator moved it here for a
 * concrete reason: Finance has its own tenant A/tenant B/Both selector, and this
 * figure ignores it. That is not a bug — salary is class-4 staff data and never
 * crosses a company boundary, so the endpoint always answers for the active
 * company — but a tile that visibly disobeys the selector next to it reads as
 * broken. Staff is tenant-bound throughout, so here the figure agrees with
 * everything around it.
 */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { PayrollSummary } from "@/lib/types";
import { Card, CardBody, EmptyState, Stat, cx } from "@/components/ui";
import { appLocale } from "@/lib/regional";

const BASIS_LABEL: Record<string, string> = {
  monthly_salary: "monthly salary",
  hourly_rate: "derived from hourly rate",
  daily_rate: "derived from daily rate",
};

// In the company's currency code (NI-4; until then "ZAR" on every installation).
function money(value: number | string, currency: string) {
  return `${currency} ${Number(value).toLocaleString(appLocale(), { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export default function PayrollCard() {
  const [open, setOpen] = useState(false);
  const { user } = useAuth();
  const { data: payroll } = useQuery<PayrollSummary>({
    // The active company belongs in the key even though it is not in the URL:
    // the endpoint answers for whatever company is active, so without it a
    // company switch would keep serving the previous one for up to a minute.
    // Showing the wrong company's wage bill is precisely the complaint that
    // moved this card off the Finance page.
    queryKey: ["payroll-summary", user?.default_tenant_id],
    queryFn: () => api.get("/staff/payroll/summary").then((r) => r.data),
    staleTime: 60_000,
  });

  if (!payroll) return null;
  const total = money(payroll.total_monthly, payroll.currency);

  return (
    <div className="space-y-3">
      <Card className={cx("transition-colors", open ? "border-accent-500" : "hover:border-border-strong")}>
        <button
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="w-full text-left p-3 rounded-xl focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
          title="Monthly wage bill of the active company, click for the breakdown"
        >
          <Stat
            label="Payroll"
            value={total}
            title={total}
            hint={`${payroll.tenant_name}, ${payroll.lines.length} employee${payroll.lines.length === 1 ? "" : "s"} per month`}
            size="xs"
          />
        </button>
      </Card>

      {open && (
        <Card>
          <CardBody className="space-y-2">
            <div className="flex items-baseline justify-between gap-3">
              <p className="text-sm font-medium text-gray-900">Monthly payroll, {payroll.tenant_name}</p>
              <p className="text-sm text-gray-500 tabular-nums">Total {total}</p>
            </div>
            {payroll.lines.length === 0 ? (
              <EmptyState
                compact
                title="No active employees with a rate on file."
                hint="A monthly salary or an hourly rate on the personnel file is what this adds up."
              />
            ) : (
              <div className="divide-y divide-border">
                {payroll.lines.map((l) => (
                  <div key={l.employee_id} className="flex items-center justify-between gap-3 py-1.5 text-sm">
                    <span className="min-w-0 truncate">
                      <Link to={`/staff/${l.employee_id}`} className="text-gray-900 hover:text-accent-500 font-medium">
                        {l.name}
                      </Link>
                      {l.position && <span className="text-xs text-gray-400 ml-2">{l.position}</span>}
                    </span>
                    <span
                      className="text-gray-700 whitespace-nowrap tabular-nums"
                      title={BASIS_LABEL[l.basis] ?? l.basis}
                    >
                      {l.basis !== "monthly_salary" && (
                        <span className="text-gray-400 mr-0.5" aria-hidden>≈</span>
                      )}
                      {money(l.monthly, payroll.currency)}
                    </span>
                  </div>
                ))}
              </div>
            )}
            {payroll.missing.length > 0 && (
              <p className="text-xs text-amber-700 bg-amber-50 border border-amber-200 rounded-lg px-2 py-1.5">
                No rate on file for {payroll.missing.map((m) => m.name).join(", ")}, not included in the total.
              </p>
            )}
            <p className="text-xs text-gray-400">
              Gross figures before deductions; PAYE and UIF stay with the accountant. ≈ marks rates
              derived via the information-form formula.
            </p>
          </CardBody>
        </Card>
      )}
    </div>
  );
}
