import { useLayoutEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { useTenants } from "@/components/TenantBadge";
import { useIsMobile } from "@/lib/useIsMobile";
import { useScrollHold, type ScrollHold } from "@/lib/useScrollHold";
import { formatDate, formatMoney } from "@/lib/invoiceFormat";
import { shortCompanyName } from "@/lib/tenantFormat";
import type {
  ExpenseCategoryOption,
  ProfitLoss,
  ProfitLossCurrency,
  ProfitLossLine,
  ProfitLossRow,
} from "@/lib/types";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  FilterSheet,
  Input,
  Segmented,
  Select,
  SkeletonList,
  Stat,
  StickyToolbar,
  TOOLBAR_CLEARANCE,
  TOUCH_TARGET,
  cx,
  TEXT_ACTION,
} from "@/components/ui";

/* Profit and loss of one company (FIN-PL-1).
 *
 * the operator: everything is in the ERP already, and nothing said whether a company
 * made a profit. So the answer comes first (four figures), then what it is made
 * of, and every row opens into the payments behind it. Nothing is added up
 * here: each number on this screen is one the backend sent
 * (`services/profit_loss.py`), so the Excel sheet cannot disagree with it.
 *
 * ONE company at a time. "Both" asks for a choice instead of adding two
 * companies together, where one's loss would hide behind the other's profit. */

const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

/* The first two of the house's data colours (docs/design-system.md). Not green
 * and red: those mean good and bad, and an expense is neither. */
const INCOME_COLOUR = "#3987e5";
const EXPENSE_COLOUR = "#d95926";

type Section = "income" | "expense" | "excluded";

type Change = { category?: string | null; treatment?: string };
type Classify = (source: string, id: number, change: Change) => Promise<void>;

/** Say how a document counts. One way for the lines and for the notes. */
function useClassify(): Classify {
  const qc = useQueryClient();
  const toast = useToast();
  return async (source, id, change) => {
    try {
      await api.put("/profit-loss/classify", { source, id, ...change });
      await Promise.all(
        ["profit-loss", "expenses", "incoming-invoices"].map((k) => qc.invalidateQueries({ queryKey: [k] })),
      );
      toast("Saved. The result has been worked out again.");
    } catch {
      toast("Could not save this.", "error");
    }
  };
}

export default function ProfitLossSection({
  tenantParam,
  tabs,
}: {
  tenantParam: string;
  tabs: React.ReactNode;
}) {
  const [params, setParams] = useSearchParams();
  const isMobile = useIsMobile();
  const qc = useQueryClient();
  const toast = useToast();

  const thisYear = new Date().getFullYear();
  const year = Number(params.get("year")) || thisYear;
  const month = Number(params.get("month")) || null;
  const open = params.get("open");

  function set(changes: Record<string, string | null>) {
    setParams(
      (p) => {
        for (const [k, v] of Object.entries(changes)) {
          if (v) p.set(k, v);
          else p.delete(k);
        }
        return p;
      },
      { replace: true },
    );
  }

  const scope = `year=${year}${tenantParam ? `&tenant=${tenantParam}` : ""}`;
  const { data, isLoading, isError } = useQuery<ProfitLoss>({
    queryKey: ["profit-loss", scope],
    queryFn: () => api.get(`/profit-loss?${scope}`).then((r) => r.data),
    enabled: tenantParam !== "all",
  });

  const hold = useScrollHold();
  useLayoutEffect(hold.restore);

  const cur = data?.currencies.find((c) => c.currency === params.get("currency")) ?? data?.currencies[0];

  const [retrying, setRetrying] = useState(false);
  async function retrySheet(filingId: number) {
    setRetrying(true);
    try {
      await api.post(`/accounting-filings/${filingId}/retry`);
      await qc.invalidateQueries({ queryKey: ["profit-loss"] });
      await qc.invalidateQueries({ queryKey: ["accounting-filings"] });
      toast("The sheet is on its way again. It can take a minute.");
    } catch {
      toast("Could not send the sheet again.", "error");
    } finally {
      setRetrying(false);
    }
  }

  const filters = (
    <>
      <Select
        dense
        value={String(year)}
        onChange={(e) => set({ year: e.target.value === String(thisYear) ? null : e.target.value })}
        aria-label="Year"
      >
        {Array.from({ length: 4 }, (_, i) => thisYear - i).map((y) => (
          <option key={y} value={y}>
            {y}
          </option>
        ))}
      </Select>
      <Select
        dense
        value={month ? String(month) : ""}
        onChange={(e) => set({ month: e.target.value || null })}
        aria-label="Month"
      >
        <option value="">Whole year</option>
        {MONTHS.map((m, i) => (
          <option key={m} value={i + 1}>
            {m}
          </option>
        ))}
      </Select>
    </>
  );

  return (
    <div className={cx("space-y-4", TOOLBAR_CLEARANCE)}>
      <StickyToolbar>
        <div className="flex flex-wrap items-center gap-2 max-md:gap-y-4">
          {tabs}
          {tenantParam !== "all" &&
            (isMobile ? <FilterSheet activeCount={month ? 1 : 0}>{filters}</FilterSheet> : filters)}
          {/* Two currencies are two results, so this is a switch, never a sum. */}
          {data && cur && data.currencies.length > 1 && (
            <Segmented
              value={cur.currency}
              options={data.currencies.map((c) => ({ value: c.currency, label: c.currency }))}
              onChange={(v) => set({ currency: v, open: null })}
              size="sm"
              ariaLabel="Currency"
            />
          )}
        </div>
      </StickyToolbar>

      {tenantParam === "all" ? (
        <ChooseCompany />
      ) : isLoading ? (
        <SkeletonList rows={5} />
      ) : isError || !data || !cur ? (
        <EmptyState title="Profit and loss could not be loaded" hint="Reload the page to try again." />
      ) : (
        <>
          <Figures data={data} cur={cur} year={year} month={month} />
          <Notes data={data} />
          <MonthBars cur={cur} month={month} onMonth={(m) => set({ month: m ? String(m) : null })} />

          {(["income", "expense", "excluded"] as const).map((section) => {
            const rows = { income: cur.income, expense: cur.expenses, excluded: cur.excluded }[section]
              .filter((r) => !month || Number(r.months[month - 1]) !== 0);
            if (section === "excluded" && rows.length === 0) return null;
            return (
              <Breakdown
                key={section}
                section={section}
                rows={rows}
                cur={cur}
                data={data}
                month={month}
                scope={scope}
                viewsActiveCompany={!tenantParam}
                open={open}
                onOpen={(key) => set({ open: key })}
                hold={hold}
              />
            );
          })}

          <p className="text-xs text-gray-400">{data.meaning}</p>
          {data.sheet.status && (
            <div className="flex flex-wrap items-center gap-2">
              <p
                className={cx(
                  "text-xs break-words min-w-0",
                  data.sheet.status === "failed" ? "text-red-600" : "text-gray-400",
                )}
              >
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
        </>
      )}
    </div>
  );
}

function ChooseCompany() {
  const { user } = useAuth();
  const tenants = useTenants();
  const [, setParams] = useSearchParams();
  return (
    <Card>
      <EmptyState
        title="Choose one company"
        hint="Profit and loss is shown per company, so one company's loss cannot hide behind another's profit."
        action={
          <div className="flex flex-wrap justify-center gap-2">
            {tenants.map((t) => (
              <Button
                key={t.id}
                onClick={() =>
                  setParams((p) => {
                    if (t.id === user?.default_tenant_id) p.delete("tenant");
                    else p.set("tenant", String(t.id));
                    return p;
                  })
                }
              >
                {shortCompanyName(t.display_name)}
              </Button>
            ))}
          </div>
        }
      />
    </Card>
  );
}

function Figures({
  data,
  cur,
  year,
  month,
}: {
  data: ProfitLoss;
  cur: ProfitLossCurrency;
  year: number;
  month: number | null;
}) {
  const pick = (months: string[], total: string) => (month ? months[month - 1] : total);
  const result = pick(cur.result_months, cur.result);
  const n = Number(result);
  const money = (v: string) => formatMoney(v, cur.currency);
  const period = month ? `${MONTHS[month - 1]} ${year}` : String(year);
  const tiles = [
    {
      label: data.result_name,
      value: money(result),
      tone: n < 0 ? "text-red-600" : n > 0 ? "text-emerald-600" : undefined,
      // The word as well as the colour, and "before wages" never reads as profit.
      hint: `${n < 0 ? "Loss" : n > 0 ? "Profit" : "Even"}${data.missing.length ? ", incomplete" : ""}, ${period}`,
    },
    {
      label: "Income",
      value: money(pick(cur.income_months, cur.income_total)),
      hint:
        !month && Number(cur.vat_in_income) > 0
          ? `${money(cur.vat_in_income)} of it is VAT`
          : "Received",
    },
    { label: "Expenses", value: money(pick(cur.expense_months, cur.expense_total)), hint: "Paid" },
    {
      label: "Still open today",
      value: money(cur.receivable),
      hint: `to receive, and ${money(cur.payable)} to pay`,
    },
  ];
  return (
    <div className="grid grid-cols-2 gap-3 2xl:grid-cols-4">
      {tiles.map((t) => (
        <Card key={t.label}>
          <CardBody>
            <Stat size="xs" label={t.label} value={t.value} title={t.value} tone={t.tone} hint={t.hint} />
          </CardBody>
        </Card>
      ))}
    </div>
  );
}

/** What the reader has to know before trusting the number: a warning means the
 *  result is incomplete or may be wrong, the rest is how it is meant. */
function Notes({ data }: { data: ProfitLoss }) {
  const { can } = useAuth();
  const classify = useClassify();
  const [busy, setBusy] = useState(false);
  if (data.notes.length === 0) return null;
  return (
    <ul className="space-y-1 max-md:space-y-2 rounded-lg border border-border bg-card p-3">
      {data.notes.map((n, i) => (
        <li key={`${n.code}-${i}`} className="flex gap-2 text-xs">
          <span className={cx("font-medium flex-shrink-0", n.level === "warning" ? "text-amber-700" : "text-gray-500")}>
            {n.level === "warning" ? "Check" : "Note"}
          </span>
          <div className="min-w-0 text-gray-700">
            {n.text}{" "}
            {n.link && (
              <Link to={n.link} className={cx(TEXT_ACTION, "whitespace-nowrap")}>
                Open
              </Link>
            )}
            {n.items.length > 0 && (
              <ul className="mt-1 space-y-1 max-md:space-y-2">
                {n.items.map((item, at) => (
                  <li key={at} className="flex flex-wrap items-center gap-x-2 gap-y-1 max-md:gap-y-2">
                    <span className="min-w-0">{item.text}</span>
                    {item.link && (
                      <Link to={item.link} className={cx(TEXT_ACTION, "whitespace-nowrap")}>
                        Open
                      </Link>
                    )}
                    {can("finance", "manage") &&
                      item.choices.map((choice) => (
                        <Button
                          key={choice.treatment}
                          size="sm"
                          disabled={busy}
                          onClick={async () => {
                            setBusy(true);
                            await classify(item.source!, item.source_id!, { treatment: choice.treatment });
                            setBusy(false);
                          }}
                        >
                          {choice.label}
                        </Button>
                      ))}
                  </li>
                ))}
              </ul>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

function MonthBars({
  cur,
  month,
  onMonth,
}: {
  cur: ProfitLossCurrency;
  month: number | null;
  onMonth: (m: number | null) => void;
}) {
  const height = 88;
  const top = Math.max(1, ...[...cur.income_months, ...cur.expense_months].map(Number));
  const bar = (v: string) => `${Number(v) > 0 ? Math.max((Number(v) / top) * height, 3) : 1}px`;
  return (
    <Card>
      <CardBody>
        <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-1">
          <p className="text-xs font-medium text-gray-500">By month</p>
          {[
            ["Income", INCOME_COLOUR],
            ["Expenses", EXPENSE_COLOUR],
          ].map(([label, colour]) => (
            <span key={label} className="flex items-center gap-1.5 text-xs text-gray-500">
              <span className="h-2.5 w-2.5 rounded-sm" style={{ background: colour }} />
              {label}
            </span>
          ))}
        </div>
        {/* A year side by side; the filter picks a month too. */}
        <div data-dense className="flex items-end gap-0.5 sm:gap-1">
          {MONTHS.map((name, i) => {
            const active = month === i + 1;
            const said = `${name}: income ${formatMoney(cur.income_months[i], cur.currency)}, expenses ${formatMoney(cur.expense_months[i], cur.currency)}, result ${formatMoney(cur.result_months[i], cur.currency)}`;
            return (
              <button
                key={name}
                type="button"
                aria-pressed={active}
                aria-label={said}
                title={said}
                onClick={() => onMonth(active ? null : i + 1)}
                className={cx(
                  "flex min-w-0 flex-1 flex-col items-center gap-1 rounded-md px-0.5 pt-1 pb-0.5",
                  "hover:bg-card-raised focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                  active && "bg-card-raised",
                )}
              >
                <span className="flex w-full items-end justify-center gap-0.5 border-b border-border" style={{ height }}>
                  <span
                    className="w-full max-w-4 rounded-t-sm"
                    style={{ height: bar(cur.income_months[i]), background: INCOME_COLOUR }}
                  />
                  <span
                    className="w-full max-w-4 rounded-t-sm"
                    style={{ height: bar(cur.expense_months[i]), background: EXPENSE_COLOUR }}
                  />
                </span>
                <span className={cx("text-xs", active ? "font-medium text-gray-900" : "text-gray-400")}>
                  <span className="sm:hidden">{name[0]}</span>
                  <span className="hidden sm:inline">{name.slice(0, 3)}</span>
                </span>
              </button>
            );
          })}
        </div>
      </CardBody>
    </Card>
  );
}

const SECTION_TITLE: Record<Section, string> = {
  income: "Income",
  expense: "Expenses",
  excluded: "Not part of profit and loss",
};

function Breakdown({
  section,
  rows,
  cur,
  data,
  month,
  scope,
  viewsActiveCompany,
  open,
  onOpen,
  hold,
}: {
  section: Section;
  rows: ProfitLossRow[];
  cur: ProfitLossCurrency;
  data: ProfitLoss;
  month: number | null;
  scope: string;
  viewsActiveCompany: boolean;
  open: string | null;
  onOpen: (key: string | null) => void;
  hold: ScrollHold;
}) {
  // Money in and money out sit side by side in "excluded", so it has no total.
  const total =
    section === "income"
      ? month ? cur.income_months[month - 1] : cur.income_total
      : section === "expense"
        ? month ? cur.expense_months[month - 1] : cur.expense_total
        : null;
  return (
    // Clipped, so an open last row does not paint over the rounded corners.
    <Card className="overflow-hidden">
      <CardHeader
        title={<span data-hold={section}>{SECTION_TITLE[section]}</span>}
        subtitle={
          section === "excluded"
            ? "Money that moved without being income or a running cost."
            : undefined
        }
        actions={
          total !== null ? (
            <span className="whitespace-nowrap text-sm font-semibold text-gray-900 tabular-nums">
              {formatMoney(total, cur.currency)}
            </span>
          ) : undefined
        }
      />
      {rows.length === 0 ? (
        <CardBody>
          <p className="text-sm text-gray-400">Nothing {section === "income" ? "received" : "paid"} in this period.</p>
        </CardBody>
      ) : (
        <ul>
          {rows.map((row) => {
            const id = `${section}|${row.key}`;
            const isOpen = open === id;
            return (
              <li key={row.key} className="border-border [&:not(:first-child)]:border-t">
                <button
                  type="button"
                  aria-expanded={isOpen}
                  data-hold={id}
                  onClick={() => onOpen(isOpen ? null : id)}
                  className={cx(
                    "flex w-full items-center gap-2 px-4 py-2 text-left text-sm hover:bg-card-raised",
                    "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                    TOUCH_TARGET,
                  )}
                >
                  <span aria-hidden className={cx("text-gray-400 transition-transform", isOpen && "rotate-90")}>
                    <Icon name="next" inline />
                  </span>
                  <span className="min-w-0 flex-1 truncate text-gray-900">{row.label}</span>
                  <span className="whitespace-nowrap font-medium text-gray-900 tabular-nums">
                    {formatMoney(month ? row.months[month - 1] : row.total, cur.currency)}
                  </span>
                </button>
                {isOpen && (
                  <Lines
                    query={`${scope}&section=${section}&currency=${cur.currency}&key=${encodeURIComponent(row.key)}${month ? `&month=${month}` : ""}`}
                    data={data}
                    viewsActiveCompany={viewsActiveCompany}
                    hold={hold}
                    around={[id, section]}
                  />
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/** Where a line can be opened. The till journal and the staff file follow the
 *  company you work in, so from another company they would show the wrong one. */
function hrefOf(line: ProfitLossLine, viewsActiveCompany: boolean): string | null {
  switch (line.source) {
    case "invoice":
      return `/finance/invoices/${line.source_id}`;
    case "incoming_invoice":
      return `/finance/incoming/${line.source_id}`;
    case "stay":
      return `/rentals/bookings/${line.source_id}`;
    case "payments":
      return "/rentals/payments";
    case "sale":
      return viewsActiveCompany ? `/pos/journal?from=${line.day}&to=${line.day}` : null;
    case "employee":
      return viewsActiveCompany ? `/staff/${line.source_id}` : null;
    case "wages":
      return null;
  }
}

const NEW_CATEGORY = "new";

/** The category of one bill, with the one that is missing typed right here. */
function CategoryPicker({ line, onPick }: { line: ProfitLossLine; onPick: (key: string | null) => Promise<void> }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [typed, setTyped] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const { data: categories = [] } = useQuery<ExpenseCategoryOption[]>({
    queryKey: ["expense-categories"],
    queryFn: () => api.get("/expenses/categories").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  async function create() {
    const label = typed?.trim();
    if (!label) return;
    setSaving(true);
    try {
      // A name that is on the list already is that category, not an error.
      const known = categories.find((c) => c.label.toLowerCase() === label.toLowerCase());
      const key = known?.key ?? (await api.post("/expenses/categories", { label })).data.key;
      await qc.invalidateQueries({ queryKey: ["expense-categories"] });
      setTyped(null);
      await onPick(key);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not add the category.", "error");
    } finally {
      setSaving(false);
    }
  }

  if (typed !== null) {
    return (
      <span className="flex items-center gap-2 max-xl:w-full">
        <Input
          dense
          fluid
          autoFocus
          className="min-w-0 flex-1 md:w-40"
          value={typed}
          placeholder="Name of the category"
          aria-label="Name of the new category"
          onChange={(e) => setTyped(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void create();
            if (e.key === "Escape") setTyped(null);
          }}
        />
        <Button size="sm" variant="primary" disabled={saving || !typed.trim()} onClick={() => void create()}>
          Add
        </Button>
        <Button size="sm" onClick={() => setTyped(null)}>
          Cancel
        </Button>
      </span>
    );
  }
  return (
    <Select
      dense
      fluid
      className="w-full md:w-40"
      value={line.category ?? ""}
      onChange={(e) => {
        if (e.target.value === NEW_CATEGORY) setTyped("");
        else void onPick(e.target.value || null);
      }}
      aria-label={`Category of ${line.party}`}
    >
      <option value="">Uncategorised</option>
      {categories.map((c) => (
        <option key={c.key} value={c.key}>
          {c.label}
        </option>
      ))}
      <option value={NEW_CATEGORY}>New category…</option>
    </Select>
  );
}

function Lines({
  query,
  data,
  viewsActiveCompany,
  hold,
  around,
}: {
  query: string;
  data: ProfitLoss;
  viewsActiveCompany: boolean;
  hold: ScrollHold;
  /** What to keep in place when no line of this list is left. */
  around: string[];
}) {
  const { can } = useAuth();
  const save = useClassify();
  const mayClassify = can("finance", "manage");

  const { data: lines, isLoading } = useQuery<ProfitLossLine[]>({
    queryKey: ["profit-loss", "lines", query],
    queryFn: () => api.get(`/profit-loss/lines?${query}`).then((r) => r.data),
  });
  useLayoutEffect(hold.restore);

  // Unique within the list: one document can be paid twice on the same day.
  const ids = useMemo(() => {
    const seen = new Map<string, number>();
    return (lines ?? []).map((l) => {
      const base = `${l.source}-${l.source_id}-${l.day}-${l.amount}`;
      const n = (seen.get(base) ?? 0) + 1;
      seen.set(base, n);
      return `${around[0]}|${base}-${n}`;
    });
  }, [lines, around]);

  async function classify(at: number, change: Change) {
    const line = lines![at];
    // The line usually leaves this list, so its place goes to the next one,
    // which is also the next one to look at.
    hold.hold([...ids.slice(at + 1), ...ids.slice(0, at).reverse(), ...around]);
    await save(line.source, line.source_id!, change);
    // One turn later: the answers are in, and React has drawn them.
    setTimeout(hold.release, 100);
  }

  if (isLoading) return <p className="px-4 pb-3 text-xs text-gray-400">Loading…</p>;
  return (
    <ul className="bg-surface">
      {(lines ?? []).map((line, i) => {
        const href = hrefOf(line, viewsActiveCompany);
        return (
          <li
            key={ids[i]}
            data-hold={ids[i]}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border py-2 pl-8 pr-4 text-sm"
          >
            <span className="w-24 flex-shrink-0 whitespace-nowrap text-xs text-gray-500">{formatDate(line.day)}</span>
            <span className="min-w-0 grow basis-24 truncate" title={`${line.party} ${line.reference}`}>
              {href ? (
                <Link to={href} className="font-medium text-gray-900 hover:text-accent-500">
                  {line.party || line.reference}
                </Link>
              ) : (
                <span className="font-medium text-gray-900">{line.party || line.reference}</span>
              )}
              {line.party && line.reference && <span className="text-gray-400"> · {line.reference}</span>}
            </span>
            <span className="whitespace-nowrap text-right text-gray-900 tabular-nums xl:order-last xl:w-28">
              {formatMoney(line.amount, line.currency)}
            </span>
            {line.editable && mayClassify && (
              <span className="flex items-center gap-2 max-xl:w-full">
                {line.source === "incoming_invoice" && line.section === "expense" && (
                  <CategoryPicker line={line} onPick={(category) => classify(i, { category })} />
                )}
                {/* "counted" is sent, not null: a bill booked as an investment
                    in Rentals needs somebody to say that it counts after all. */}
                <Select
                  dense
                  fluid
                  className="w-full md:w-40"
                  value={line.section === "excluded" ? line.treatment ?? "counted" : "counted"}
                  onChange={(e) => classify(i, { treatment: e.target.value })}
                  aria-label={`How ${line.party || line.reference} counts`}
                >
                  <option value="counted">{line.source === "invoice" ? "Counts as income" : "Counts as expense"}</option>
                  {data.treatments.map((t) => (
                    <option key={t.key} value={t.key}>
                      Not counted: {t.label}
                    </option>
                  ))}
                </Select>
              </span>
            )}
          </li>
        );
      })}
    </ul>
  );
}
