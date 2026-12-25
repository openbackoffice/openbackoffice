import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { useIsMobile } from "@/lib/useIsMobile";
import { formatDate, formatMoney } from "@/lib/invoiceFormat";
import TenantBadge, { useTenantCurrency } from "@/components/TenantBadge";
import type { ExpenseCategoryOption, ExpenseList } from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  EmptyState,
  FilterChip,
  FilterSheet,
  Select,
  SkeletonList,
  Stat,
  StickyToolbar,
  TOOLBAR_CLEARANCE,
  TableWrap,
  Td,
  Th,
  cx,
} from "@/components/ui";

/* The Expenses screen (EXP-1).
 *
 * What it is FOR, in the operator’s words: "aktuell ist es ein bisschen ein black
 * hole, wir geben einfach aus — das möchten wir mit hilfe des erp beleuchten."
 * So the numbers come first and the rows second: the month strip and the
 * category breakdown are above the list, because the question is almost never
 * "what was that one slip" and almost always "what are we spending this on".
 *
 * Everything on this screen is a `payment_slip` row that is already paid. There
 * is no status column for that reason — a recorded expense has exactly one
 * state, and a column that always reads the same is a column that teaches
 * nobody anything. What CAN differ is whether anybody said what it was for, and
 * that is what the Uncategorised chip is: the bot's Telegram receipts arrive
 * without a category, and this is where they get one.
 *
 * EVERY ROW IS A DOOR TO THE SLIP. The shop's name links to
 * `/finance/incoming/<id>`, which is the only page that can correct an amount
 * or a date and the only page that shows where the photo went. It was missing
 * until 2026-12-11: nothing on this screen showed the id or led anywhere, so
 * correcting the three receipts of the operator’s first real round meant searching
 * the whole app for the shop's name to find a page whose URL was already the
 * right one. The same link pattern as the Incoming list, deliberately — two
 * lists of documents should not be navigated two different ways. */

const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

const MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export default function ExpensesSection({
  tenantParam,
  tabs,
  onRecord,
}: {
  tenantParam: string;
  tabs: React.ReactNode;
  onRecord: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const isMobile = useIsMobile();
  const currencyOf = useTenantCurrency();

  const thisYear = new Date().getFullYear();
  const [year, setYear] = useState(thisYear);
  const [month, setMonth] = useState<number | null>(null);
  const [category, setCategory] = useState<string | null>(null);
  const [advancedOnly, setAdvancedOnly] = useState(false);

  const query = useMemo(() => {
    const p = new URLSearchParams();
    if (tenantParam) p.set("tenant", tenantParam);
    p.set("year", String(year));
    if (month) p.set("month", String(month));
    if (category) p.set("category", category);
    if (advancedOnly) p.set("paid_with", "advanced");
    return p.toString();
  }, [tenantParam, year, month, category, advancedOnly]);

  const { data, isLoading } = useQuery<ExpenseList>({
    queryKey: ["expenses", query],
    queryFn: () => api.get(`/expenses?${query}`).then((r) => r.data),
  });

  const { data: categories = [] } = useQuery<ExpenseCategoryOption[]>({
    queryKey: ["expense-categories"],
    queryFn: () => api.get("/expenses/categories").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  const rows = data?.expenses ?? [];
  const mixedCurrencies = (data?.currencies.length ?? 0) > 1;
  /* The currency comes from the rows, because that is what was actually spent.
   * With no rows there is nothing to read it off, and "0,00" with no currency
   * in front of it looked like a bug on the empty screen — so fall back to the
   * company being viewed, and to the installation's own when that is "Both". */
  const currency =
    data?.currencies[0] ??
    (tenantParam && tenantParam !== "all" ? currencyOf(Number(tenantParam)) : currencyOf(null));
  const uncategorised = rows.filter((e) => e.uncategorised).length;

  /* Recategorising happens in the list, not on a detail page: the rows that
   * need it are the ones the bot booked, they arrive in batches, and sending
   * somebody to a page per slip would mean nobody ever does it. */
  async function setRowCategory(id: number, key: string) {
    try {
      await api.put(`/expenses/${id}`, { category: key || null });
      await qc.invalidateQueries({ queryKey: ["expenses"] });
      toast("Category saved. The sheet has been rebuilt.");
    } catch {
      toast("Could not save the category.", "error");
    }
  }

  /* Hands the sheet's filing row back to the host script. `retry` re-queues
   * the job the row already describes, so nothing is rebuilt here — the file
   * in the outbox is still the right file. */
  const [retrying, setRetrying] = useState(false);
  async function retrySheet(filingId: number) {
    setRetrying(true);
    try {
      await api.post(`/accounting-filings/${filingId}/retry`);
      await qc.invalidateQueries({ queryKey: ["expenses"] });
      await qc.invalidateQueries({ queryKey: ["accounting-filings"] });
      toast("The sheet is on its way again. It can take a minute.");
    } catch {
      toast("Could not send the sheet again.", "error");
    } finally {
      setRetrying(false);
    }
  }

  const years = Array.from({ length: 4 }, (_, i) => thisYear - i);
  const monthTotals = data?.by_month ?? [];
  const maxMonth = monthTotals.reduce((m, t) => Math.max(m, Number(t.amount)), 0);
  // What is narrowing the list right now. The year is not a filter: there is
  // always exactly one, and counting it would mean the button never reads
  // "Filters" on a screen nobody has filtered.
  const activeFilterCount = (month ? 1 : 0) + (category ? 1 : 0) + (advancedOnly ? 1 : 0);

  // Defined once and placed by the branch below, the way the other two tabs do
  // it (D160): the desktop tree must come out identical whether or not the
  // sheet exists, so the same JSX goes into both arms.
  const filters = (
    <>
      <Select
        dense
        value={String(year)}
        onChange={(e) => setYear(Number(e.target.value))}
        aria-label="Year"
      >
        {years.map((y) => (
          <option key={y} value={y}>
            {y}
          </option>
        ))}
      </Select>
      <Select
        dense
        value={month ? String(month) : ""}
        onChange={(e) => setMonth(e.target.value ? Number(e.target.value) : null)}
        aria-label="Month"
      >
        <option value="">All months</option>
        {MONTHS.map((m, i) => (
          <option key={m} value={i + 1}>
            {m}
          </option>
        ))}
      </Select>
      {uncategorised > 0 && (
        <FilterChip
          label="Uncategorised"
          count={uncategorised}
          ariaLabel={`uncategorised, ${uncategorised}`}
          active={category === "none"}
          onToggle={() => setCategory(category === "none" ? null : "none")}
        />
      )}
      <FilterChip
        label="Cash and private cards"
        active={advancedOnly}
        onToggle={() => setAdvancedOnly(!advancedOnly)}
      />
      {(category || month || advancedOnly) && (
        <Button
          size="sm"
          onClick={() => {
            setCategory(null);
            setMonth(null);
            setAdvancedOnly(false);
          }}
        >
          Clear
        </Button>
      )}
    </>
  );

  return (
    <div className={cx("space-y-4", TOOLBAR_CLEARANCE)}>
      <StickyToolbar>
        {/* Below md the filters fold into one sheet, as on Outgoing and
            Incoming. This screen is MEANT to be used on a phone at the till,
            so the band that MOB-1 took off Finance must not come back here:
            year, month and two chips wrap into two rows on a 375px screen and
            would push the month strip, which is the thing worth seeing, under
            the fold. The tabs stay outside, because they are navigation
            between three lists rather than a filter on one. */}
        <div className="flex flex-wrap items-center gap-2">
          {tabs}
          {isMobile ? (
            <FilterSheet activeCount={activeFilterCount}>{filters}</FilterSheet>
          ) : (
            filters
          )}
        </div>
      </StickyToolbar>

      {/* ── The numbers ─────────────────────────────────────────── */}
      <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardBody>
            <Stat
              size="sm"
              label={month ? `${MONTHS[month - 1]} ${year}` : `Total ${year}`}
              value={
                mixedCurrencies
                  ? data!.currencies.join(" + ")
                  : formatMoney(data?.total ?? "0", currency)
              }
              hint={
                mixedCurrencies
                  ? "Two currencies in view, so there is no single total. Pick one company."
                  : `${rows.length} ${rows.length === 1 ? "expense" : "expenses"}`
              }
            />
          </CardBody>
        </Card>

        <Card className="md:col-span-2">
          <CardBody>
            <p className="mb-2 text-xs font-medium text-gray-500">By month</p>
            {monthTotals.length === 0 ? (
              <p className="text-sm text-gray-400">Nothing recorded for {year} yet.</p>
            ) : (
              /* A bar per month, as a grid rather than a chart: twelve numbers
               * with one comparison in them do not need Recharts, and this one
               * stays readable at 335px where a chart's axis labels do not. */
              <div className="flex items-end gap-1" style={{ height: 72 }}>
                {MONTHS_SHORT.map((label, i) => {
                  const total = Number(
                    monthTotals.find((t) => t.month === i + 1)?.amount ?? 0,
                  );
                  const share = maxMonth > 0 ? total / maxMonth : 0;
                  return (
                    <button
                      key={label}
                      type="button"
                      onClick={() => setMonth(month === i + 1 ? null : i + 1)}
                      className="group flex min-w-0 flex-1 flex-col items-center justify-end gap-1"
                      title={`${MONTHS[i]}: ${total ? formatMoney(String(total), currency) : "nothing"}`}
                      aria-label={`${MONTHS[i]}`}
                    >
                      <span
                        className={cx(
                          "w-full rounded-t",
                          month === i + 1 ? "bg-accent-500" : "bg-accent-deep group-hover:bg-accent-500",
                        )}
                        style={{ height: `${Math.max(share * 48, total > 0 ? 3 : 1)}px` }}
                      />
                      <span className="text-xs text-gray-400">{label}</span>
                    </button>
                  );
                })}
              </div>
            )}
          </CardBody>
        </Card>
      </div>

      {(data?.by_category.length ?? 0) > 0 && (
        <Card>
          <CardBody>
            <p className="mb-2 text-xs font-medium text-gray-500">By category</p>
            <div className="flex flex-wrap gap-2">
              {data!.by_category.map((c) => (
                <FilterChip
                  key={c.key ?? "none"}
                  label={`${c.label} · ${mixedCurrencies ? c.amount : formatMoney(c.amount, currency)}`}
                  active={category === (c.key ?? "none")}
                  onToggle={() => {
                    const key = c.key ?? "none";
                    setCategory(category === key ? null : key);
                  }}
                />
              ))}
            </div>
          </CardBody>
        </Card>
      )}

      {/* ── Where the sheet went ────────────────────────────────── */}
      {/* A failed sheet gets a Retry here, and this is the only place it can
          get one: the sheet belongs to no document, so it has no detail page
          like every other filing has. Before 2026-12-11 the line below could
          say the sheet had failed and offer nothing to do about it, and the
          only thing that ever cleared such a row was recording another
          expense, which rebuilds and re-queues it by accident. */}
      {data?.sheet.status && (
        <div className="flex flex-wrap items-center gap-2">
          <p className={cx("text-xs", data.sheet.status === "failed" ? "text-red-600" : "text-gray-400")}>
            {data.sheet.status === "filed"
              ? `Sheet filed: ${data.sheet.target}`
              : data.sheet.status === "queued"
                ? `Sheet on its way to ${data.sheet.target}`
                : `The sheet could not be filed: ${data.sheet.error}`}
          </p>
          {data.sheet.status === "failed" && data.sheet.id && (
            <Button size="sm" disabled={retrying} onClick={() => retrySheet(data.sheet.id!)}>
              {retrying ? "Sending…" : "Try again"}
            </Button>
          )}
        </div>
      )}

      {/* ── The rows ────────────────────────────────────────────── */}
      {isLoading ? (
        <SkeletonList rows={4} />
      ) : rows.length === 0 ? (
        <EmptyState
          title="No expenses recorded"
          hint="Photograph a till slip, or enter a cash purchase by hand. Both end up in the company's accounting folder and in this year's sheet."
          action={
            <Button variant="primary" onClick={onRecord}>
              Record expense
            </Button>
          }
        />
      ) : isMobile ? (
        <div className="space-y-2">
          {rows.map((e) => (
            <Card key={e.id}>
              <CardBody className="space-y-2">
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <Link
                      to={`/finance/incoming/${e.id}`}
                      className="block truncate text-sm font-semibold text-gray-900 hover:text-accent-500"
                    >
                      {e.paid_to}
                    </Link>
                    <p className="text-xs text-gray-400">
                      {formatDate(e.spent_on)}
                      {e.paid_with_label ? ` · ${e.paid_with_label}` : ""}
                      {e.paid_by_person ? ` (${e.paid_by_person})` : ""}
                    </p>
                  </div>
                  <p className="whitespace-nowrap text-sm font-semibold text-gray-900 tabular-nums">
                    {formatMoney(e.amount, e.currency)}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Select
                    dense
                    value={e.category ?? ""}
                    onChange={(ev) => setRowCategory(e.id, ev.target.value)}
                    aria-label="Category"
                  >
                    <option value="">Uncategorised</option>
                    {categories.map((c) => (
                      <option key={c.key} value={c.key}>
                        {c.label}
                      </option>
                    ))}
                  </Select>
                  {e.has_document && <Badge>Receipt filed</Badge>}
                  {tenantParam === "all" && <TenantBadge tenantId={e.tenant_id} short />}
                </div>
              </CardBody>
            </Card>
          ))}
        </div>
      ) : (
        <TableWrap>
          <table className="w-full text-sm">
            <thead>
              <tr>
                <Th>Date</Th>
                <Th>Paid to</Th>
                <Th>Category</Th>
                <Th>Paid with</Th>
                <Th className="text-right">Amount</Th>
                <Th>Receipt</Th>
              </tr>
            </thead>
            <tbody>
              {rows.map((e) => (
                <tr key={e.id} className="transition-colors hover:bg-card-raised">
                  <Td className="whitespace-nowrap text-gray-500">{formatDate(e.spent_on)}</Td>
                  <Td className="max-w-48">
                    <span className="flex min-w-0 items-center gap-2">
                      <Link
                        to={`/finance/incoming/${e.id}`}
                        className="truncate font-medium text-gray-900 hover:text-accent-500"
                      >
                        {e.paid_to}
                      </Link>
                      {tenantParam === "all" && <TenantBadge tenantId={e.tenant_id} short />}
                    </span>
                  </Td>
                  <Td>
                    <Select
                      dense
                      value={e.category ?? ""}
                      onChange={(ev) => setRowCategory(e.id, ev.target.value)}
                      aria-label="Category"
                    >
                      <option value="">Uncategorised</option>
                      {categories.map((c) => (
                        <option key={c.key} value={c.key}>
                          {c.label}
                        </option>
                      ))}
                    </Select>
                  </Td>
                  <Td className="text-gray-500">
                    {e.paid_with_label ?? ""}
                    {e.paid_by_person ? ` (${e.paid_by_person})` : ""}
                  </Td>
                  <Td className="whitespace-nowrap text-right font-medium text-gray-900 tabular-nums">
                    {formatMoney(e.amount, e.currency)}
                  </Td>
                  <Td>
                    {e.has_document ? <Badge>Filed</Badge> : <span className="text-gray-400">None</span>}
                  </Td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </div>
  );
}
