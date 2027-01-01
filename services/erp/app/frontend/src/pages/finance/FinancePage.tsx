import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { Invoice, IncomingInvoice, IntakeScanResult, IntakeStatus } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import {
  INVOICE_STATUSES,
  INCOMING_STATUSES,
  OPEN_INVOICE_STATUSES,
  OPEN_INCOMING_STATUSES,
  INVOICE_TRANSITIONS,
  transitionLabel,
  formatMoney,
  formatDate,
  statusLabel,
  isDocumentUrl,
} from "@/lib/invoiceFormat";
import { useOpenInvoicePdf } from "@/components/finance/useOpenInvoicePdf";
import { InvoiceStatusBadge, IncomingStatusBadge, DocumentKindBadge } from "@/components/finance/StatusBadge";
import ExpensesSection from "@/components/finance/ExpensesSection";
import ProfitLossSection from "@/components/finance/ProfitLossSection";
import RecordExpenseDialog from "@/components/finance/RecordExpenseDialog";
import OpenFilingsNotice from "@/components/finance/OpenFilingsNotice";
import TenantBadge, { useTenantCurrency, useTenants } from "@/components/TenantBadge";
import { fetchBlob } from "@/lib/staffFormat";
import { shortCompanyName } from "@/lib/tenantFormat";
import { useIsMobile } from "@/lib/useIsMobile";
import Icon from "@/components/Icon";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  FilterChip,
  Input,
  PageHeader,
  QuietSelect,
  ROW,
  RowList,
  RowText,
  SELECTED,
  Segmented,
  Select,
  Stat,
  StickyToolbar,
  TOOLBAR_CLEARANCE,
  FilterSheet,
  SkeletonList,
  Td,
  Th,
  cx,
} from "@/components/ui";
import { appLocale } from "@/lib/regional";
import { invoiceNumberMatches } from "@/lib/invoiceNumber";

/* "expenses" (EXP-1) is the payment_slip half of Incoming, on its own tab.
 * the operator, 2026-12-11: "soll nicht unsere in- und outcoming invoices dashboard
 * cluttern" — a R80 till slip is already paid, so it answers none of the
 * questions the creditors list is for. */
/* "profit" (FIN-PL-1) reads all three, plus stays, sales and wages. */
type Tab = "outgoing" | "incoming" | "expenses" | "profit";
type View = "cards" | "list";

const SORT_OPTIONS = [
  { value: "date_desc", label: "Newest first" },
  { value: "date_asc", label: "Oldest first" },
  { value: "amount_desc", label: "Largest amount" },
  { value: "amount_asc", label: "Smallest amount" },
  { value: "recipient", label: "Recipient A-Z" },
  { value: "status", label: "By status" },
] as const;

/* The status filter is a multi-select, and the URL has to be able to say three
 * different things (D65):
 *
 *   no `status` param   the default, whatever "open" means for this tab
 *   `status=draft,paid` exactly these
 *   `status=none`       deliberately nothing, which is reachable by switching
 *                       every chip off and needs to survive a reload
 *
 * A param that survives from an older link (`?status=closed`) parses to an
 * empty set, which would silently show nothing; it falls back to the default
 * instead. That is the only case where the URL is overruled. */
const NONE = "none";

function parseStatusParam(raw: string, all: readonly string[], fallback: readonly string[]): string[] {
  if (!raw) return [...fallback];
  if (raw === NONE) return [];
  const picked = raw.split(",").filter((s) => all.includes(s));
  return picked.length > 0 ? picked : [...fallback];
}

function serialiseStatusParam(selected: string[], all: readonly string[], fallback: readonly string[]): string {
  if (selected.length === 0) return NONE;
  const sameAsDefault =
    selected.length === fallback.length && fallback.every((s) => selected.includes(s));
  if (sameAsDefault) return ""; // default state keeps the URL clean
  // Store in workflow order so the URL does not depend on click order.
  return all.filter((s) => selected.includes(s)).join(",");
}

/** Is the current selection exactly this set? Used to show a money tile as
 *  pressed, and to make a second click on it undo the filter. */
function sameSet(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((s) => b.includes(s));
}

/* ── Status chips ──────────────────────────────────────────────────
 *
 * These replaced the row of big counter tiles that used to sit above the list.
 * The tiles counted per status and a separate dropdown filtered per status:
 * two controls for one question. The chip both counts and filters, so the
 * numbers you read are the numbers you can click. Money sums, which a chip
 * cannot carry, stayed behind as their own strip. */
function StatusChips({
  all,
  counts,
  selected,
  defaults,
  onChange,
}: {
  all: readonly string[];
  counts: Record<string, number>;
  selected: string[];
  /** The "open" set this tab falls back to — see `OPEN_INVOICE_STATUSES`. */
  defaults: readonly string[];
  onChange: (next: string[]) => void;
}) {
  const allSelected = all.every((s) => selected.includes(s));
  // The chip itself moved to @/components/ui in 23-B — ContactsPage carried a
  // character-for-character copy, and the touch pass had to raise the height in
  // both. What stays here is the only part that was ever Finance-specific: the
  // accessible name.
  return (
    <div className="flex items-center gap-1.5 max-md:gap-y-2.5 flex-wrap">
      {all.map((s) => {
        const count = counts[s] ?? 0;
        return (
          <FilterChip
            key={s}
            label={<span className="capitalize">{statusLabel(s)}</span>}
            count={count}
            active={selected.includes(s)}
            // Without this the name computes to "Draft 11", where the count
            // reads as part of the status rather than as a quantity.
            ariaLabel={`${s}, ${count} invoice${count === 1 ? "" : "s"}`}
            onToggle={() =>
              onChange(
                selected.includes(s) ? selected.filter((x) => x !== s) : [...selected, s],
              )
            }
          />
        );
      })}
      {/* The one affordance Contacts has had since 14-B and Finance did not
          (FB1). A shortcut, not an extra state: a second click returns to the
          default rather than to nothing, matching the money tiles above. The
          reset lives outside this component as "Show open only" — one is
          enough. */}
      <FilterChip
        label="All"
        active={allSelected}
        onToggle={() => onChange(allSelected ? [...defaults] : [...all])}
        title="Include paid and every other status"
      />
    </div>
  );
}

/* ── Money strip ───────────────────────────────────────────────────
 *
 * What the chips cannot say: sums. Each tile also filters the list to the
 * statuses it totals (the operator 2026-07-26), so the figure you read and the rows
 * behind it are one click apart. Clicking a tile that is already the active
 * filter puts the default back. */
const STRIP_COLS: Record<number, string> = {
  2: "grid-cols-1 sm:grid-cols-2",
  3: "grid-cols-1 sm:grid-cols-2 lg:grid-cols-3",
};

/** "Check now" for the watched OneDrive folders, on the screen where the drafts
 *  actually appear (the operator, 2026-07-30). Settings is where you CONFIGURE the
 *  folders; this is where you wait for their result.
 *
 *  Renders nothing unless a folder is switched on — including for a user who
 *  may not open Settings at all, which is the normal case for whoever processes
 *  invoices. The status endpoint needs only Finance rights. */
function CheckFoldersButton() {
  const toast = useToast();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);

  const { data: status } = useQuery<IntakeStatus>({
    queryKey: ["document-intake-status"],
    queryFn: () => api.get("/document-intake/status").then((r) => r.data),
    // A missing folder config is not an error worth retrying on every render.
    retry: false,
  });

  if (!status?.configured || !status.folders.some((f) => f.enabled)) return null;

  async function check() {
    setBusy(true);
    try {
      const { data: r } = await api.post<IntakeScanResult>("/document-intake/scan");
      qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
      qc.invalidateQueries({ queryKey: ["document-intake-status"] });
      qc.invalidateQueries({ queryKey: ["document-intake-files"] });
      if (r.not_mirrored > 0 && r.created === 0) {
        toast(
          `${r.not_mirrored} folder(s) have never been synced to the server, so there was nothing to read.`,
          "error",
        );
      } else if (r.awaiting_confirmation > 0) {
        toast(
          `${r.awaiting_confirmation} documents need a decision in Settings before they are imported.`,
          "error",
        );
      } else if (r.created > 0) {
        toast(`${r.created} draft(s) created.`);
      } else {
        toast("Checked — nothing new.");
      }
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "The check could not be run.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Button variant="ghost" onClick={check} disabled={busy}>
      {busy ? "Checking folders…" : "Check folders"}
    </Button>
  );
}

/** On a phone one line of figures, not a stack of tiles: they are read together. */
function MoneyStrip({ count, children }: { count: number; children: React.ReactNode }) {
  const isMobile = useIsMobile();
  return isMobile ? (
    <div className="-mx-4 grid auto-cols-fr grid-flow-col divide-x divide-border border-y border-border">
      {children}
    </div>
  ) : (
    <div className={cx("grid gap-3", STRIP_COLS[count] ?? STRIP_COLS[3])}>{children}</div>
  );
}

/** A tile total over rows in more than one currency (NI-2 b2). */
const MIXED = "mixed";

/** The one currency a list is in, or MIXED. An empty list is in the currency
 *  its next row would get. */
function listCurrency(rows: { currency: string }[], empty: string): string {
  const codes = new Set(rows.map((r) => r.currency));
  if (codes.size === 0) return empty;
  return codes.size === 1 ? [...codes][0] : MIXED;
}

function MoneyTile({
  label,
  amount,
  currency,
  count,
  tone,
  statuses,
  selected,
  onFilter,
}: {
  label: string;
  amount: number;
  count: number;
  tone?: string;
  /** From `listCurrency`: a code, or MIXED. */
  currency: string;
  /** The statuses this tile totals; clicking filters the list to exactly them. */
  statuses: readonly string[];
  selected: string[];
  /** `null` means "back to the default", NOT "select nothing" — clicking an
   *  already-active tile has to undo itself, and an empty array is the
   *  deliberate show-nothing state the chips own. */
  onFilter: (next: string[] | null) => void;
}) {
  const isMobile = useIsMobile();
  const digits = isMobile ? 0 : 2;
  const figure = amount.toLocaleString(appLocale(), {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  // NI-2 b2: two companies may keep different currencies, and "all companies"
  // then sums francs and rand into one number. Said on the tile rather than
  // hidden: the count is still true, the sum is only a rough size.
  const formatted = currency === MIXED ? figure : `${currency} ${figure}`;
  const titleText = currency === MIXED ? `${figure}, summed across currencies without conversion` : formatted;
  const active = sameSet(selected, statuses);
  if (isMobile) {
    return (
      <button
        type="button"
        aria-pressed={active}
        onClick={() => onFilter(active ? null : [...statuses])}
        className={cx("min-w-0 px-3 py-2.5 text-left", active && SELECTED)}
      >
        <span className="block truncate text-xs text-gray-500">{label}</span>
        <span className={cx("block truncate text-sm font-semibold tabular-nums", tone ?? "text-gray-900")}>
          {formatted}
        </span>
      </button>
    );
  }
  return (
    <Card className={cx("transition-colors", active ? "border-accent-500" : "hover:border-border-strong")}>
      <button
        type="button"
        aria-pressed={active}
        onClick={() => onFilter(active ? null : [...statuses])}
        title={active ? "Showing only these, click to go back to open" : `Show only ${label.toLowerCase()}`}
        className="w-full text-left p-3 rounded-xl focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
      >
        <Stat
          label={label}
          value={formatted}
          title={titleText}
          hint={`${count} invoice${count === 1 ? "" : "s"}${currency === MIXED ? ", mixed currencies" : ""}`}
          tone={tone}
          size="xs"
        />
      </button>
    </Card>
  );
}

/* ── Shared filter row ─────────────────────────────────────────── */

function FilterRow({
  search,
  onSearch,
  searchPlaceholder,
  dateFrom,
  dateTo,
  onDate,
  sort,
  onSort,
  view,
  onView,
  resultCount,
}: {
  search: string;
  onSearch: (v: string) => void;
  searchPlaceholder: string;
  dateFrom: string;
  dateTo: string;
  onDate: (which: "from" | "to", v: string) => void;
  sort: string;
  onSort: (v: string) => void;
  view: View;
  onView: (v: View) => void;
  resultCount: number | null;
}) {
  const isMobile = useIsMobile();
  return (
    <div className="flex items-center gap-2 flex-wrap">
      {/* `fluid` because `dense` alone sets w-auto, which Tailwind emits after
          w-56 — the box would shrink to the input's default character count
          and clip the placeholder. */}
      <Input
        dense
        fluid
        type="search"
        placeholder={searchPlaceholder}
        value={search}
        onChange={(e) => onSearch(e.target.value)}
        className="w-56"
      />
      <span className="inline-flex items-center gap-1">
        <Input dense type="date" value={dateFrom} onChange={(e) => onDate("from", e.target.value)} title="Issue date from" />
        <span className="text-gray-400 text-xs">to</span>
        <Input dense type="date" value={dateTo} onChange={(e) => onDate("to", e.target.value)} title="Issue date to" />
      </span>
      <Select dense value={sort} onChange={(e) => onSort(e.target.value)} title="Sort order">
        {SORT_OPTIONS.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
      </Select>
      {!isMobile && (
        <Segmented
          value={view}
          options={[
            { value: "list", label: "List" },
            { value: "cards", label: "Cards" },
          ]}
          onChange={onView}
          size="sm"
          ariaLabel="Layout"
        />
      )}
      {resultCount !== null && (
        <span className="text-xs text-gray-400 tabular-nums">
          {resultCount} result{resultCount !== 1 ? "s" : ""}
        </span>
      )}
    </div>
  );
}

/** A sortable column header. It writes the same `sort` param the select above
 *  writes, so the two controls can never disagree. */
function SortTh({
  label,
  values,
  sort,
  onSort,
  className,
}: {
  label: string;
  /** The sort values this column cycles through, in click order. */
  values: readonly string[];
  sort: string;
  onSort: (v: string) => void;
  className?: string;
}) {
  const idx = values.indexOf(sort);
  const active = idx >= 0;
  return (
    <Th className={className}>
      <button
        type="button"
        onClick={() => onSort(values[(idx + 1) % values.length])}
        className="inline-flex items-center gap-1 hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
      >
        {label}
        {active && <Icon name={idx === 0 ? "down" : "up"} className="h-3 w-3" />}
      </button>
    </Th>
  );
}

/* ── Outgoing invoice card ─────────────────────────────────────── */

function StatusQuickSelect({ invoice, onError }: { invoice: Invoice; onError: (msg: string | null) => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const nextStatuses = INVOICE_TRANSITIONS[invoice.status] ?? [];

  async function transition(next: string) {
    setBusy(true);
    onError(null);
    try {
      if (invoice.status === "draft" && next === "sent") {
        await api.post(`/invoices/${invoice.id}/send`);
      } else {
        await api.put(`/invoices/${invoice.id}/status`, { status: next });
      }
      qc.invalidateQueries({ queryKey: ["invoices"] });
    } catch {
      onError(`Could not change ${invoice.invoice_number} to ${next}.`);
    } finally {
      setBusy(false);
      setOpen(false);
    }
  }

  /* Settling from the list stays one click (D80). "paid" left INVOICE_TRANSITIONS
   * because it is no longer a status, but dropping the entry entirely would have
   * made the common case slower from the list than it was — so it is offered
   * here as what it now is: a payment for the whole remainder. */
  const canSettle = ["sent", "overdue", "reminded"].includes(invoice.status);

  async function settle() {
    setBusy(true);
    onError(null);
    try {
      await api.post(`/invoices/${invoice.id}/payments`, {
        amount: invoice.amount_outstanding,
        paid_on: new Date().toISOString().slice(0, 10),
      });
      qc.invalidateQueries({ queryKey: ["invoices"] });
    } catch {
      onError(`Could not record the payment for ${invoice.invoice_number}.`);
    } finally {
      setBusy(false);
      setOpen(false);
    }
  }

  if (nextStatuses.length === 0 && !canSettle) return <InvoiceStatusBadge status={invoice.status} />;

  return (
    <span className="relative inline-flex flex-shrink-0">
      <button
        onClick={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOpen(!open);
        }}
        disabled={busy}
        title="Change status"
        className="inline-flex items-center gap-0.5 rounded disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
      >
        <InvoiceStatusBadge status={invoice.status} />
        <Icon name="down" className="h-3.5 w-3.5 text-gray-400" />
      </button>
      {open && (
        <>
          <span
            className="fixed inset-0 z-10"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              setOpen(false);
            }}
          />
          <span className="absolute z-20 top-full right-0 mt-1 bg-card-raised border border-border rounded-lg shadow-overlay py-1 min-w-40">
            {nextStatuses.map((s) => (
              <button
                key={s}
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  transition(s);
                }}
                className="block w-full text-left px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-100 hover:text-gray-900"
              >
                {transitionLabel(invoice.status, s)}
              </button>
            ))}
            {canSettle && (
              <button
                onClick={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  settle();
                }}
                className="block w-full text-left px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-100 hover:text-gray-900"
              >
                Mark as paid
              </button>
            )}
          </span>
        </>
      )}
    </span>
  );
}

function InvoiceCard({
  invoice,
  showTenant,
  onError,
}: {
  invoice: Invoice;
  showTenant: boolean;
  onError: (msg: string | null) => void;
}) {
  const descriptions = invoice.line_items.map((li) => li.description).filter(Boolean);
  const amount = formatMoney(invoice.total_amount, invoice.currency);
  const openPdf = useOpenInvoicePdf();
  return (
    <Card className="hover:border-border-strong transition-colors">
      <Link to={`/finance/invoices/${invoice.id}`} className="block p-3 space-y-1.5 rounded-xl">
        {/* Side by side where both fit in full, otherwise one below the other. */}
        <div className="flex flex-wrap items-start justify-between gap-x-2 gap-y-1">
          <span className="min-w-0 max-w-full truncate text-sm font-medium text-gray-900">
            {invoice.invoice_number}
            {/* One row per invoice, with a mark when it is not the version that
                first went out (extra round, 2026-07-29). A pencil rather than a
                badge: the row is already carrying a status chip, and this is a
                footnote, not a state. */}
            {invoice.revision_count > 0 && (
              <span className="ml-1.5 inline-block align-[-2px] text-gray-400" title="Corrected after it was sent">
                <Icon name="edit" className="h-3.5 w-3.5" label="Corrected after it was sent" />
              </span>
            )}
            {invoice.version > 1 && <span className="ml-1.5 text-xs text-gray-400">v{invoice.version}</span>}
          </span>
          <StatusQuickSelect invoice={invoice} onError={onError} />
        </div>
        <div className="flex items-center gap-2 min-w-0">
          <span className="text-sm text-gray-700 truncate">{invoice.recipient_name}</span>
          {showTenant && <TenantBadge tenantId={invoice.tenant_id} short className="flex-shrink-0" />}
        </div>
        {descriptions.length > 0 && (
          <p className="text-xs text-gray-400 truncate">
            {descriptions.slice(0, 2).join(" · ")}
            {descriptions.length > 2 ? ` (+${descriptions.length - 2} more)` : ""}
          </p>
        )}
        <p className="text-xs text-gray-400">
          Issued {formatDate(invoice.issue_date)} · Due {formatDate(invoice.due_date)}
        </p>
        {invoice.payment_state === "partially_paid" && (
          <p className="text-xs text-gray-500">
            <InvoiceStatusBadge status="partially_paid" className="mr-1.5" />
            {formatMoney(invoice.amount_paid, invoice.currency)} paid,{" "}
            {formatMoney(invoice.amount_outstanding, invoice.currency)} left
          </p>
        )}
        <div className="flex items-end justify-between gap-2 pt-0.5">
          <p className="text-base font-semibold text-gray-900 tabular-nums truncate" title={amount}>
            {amount}
          </p>
          <Button
            size="sm"
            variant="ghost"
            onClick={(e) => {
              e.preventDefault();
              openPdf(invoice.id);
            }}
            className="flex-shrink-0"
          >
            PDF
          </Button>
        </div>
      </Link>
    </Card>
  );
}

/** A phone's list: who, how much, and below it which one and how it stands. The
 *  rest, changing the status included, is one tap further on the invoice. */
function InvoiceRows({ invoices, showTenant }: { invoices: Invoice[]; showTenant: boolean }) {
  return (
    <RowList label="Outgoing invoices">
      {invoices.map((inv) => (
        <li key={inv.id}>
          <Link to={`/finance/invoices/${inv.id}`} className={ROW}>
            <RowText
              title={inv.recipient_name}
              aside={formatMoney(inv.total_amount, inv.currency)}
              sub={
                <>
                  {showTenant && (
                    <>
                      <TenantBadge tenantId={inv.tenant_id} plain /> ·{" "}
                    </>
                  )}
                  {inv.invoice_number} · due {formatDate(inv.due_date)}
                </>
              }
              subAside={
                <InvoiceStatusBadge
                  status={inv.payment_state === "partially_paid" ? "partially_paid" : inv.status}
                />
              }
            />
          </Link>
        </li>
      ))}
    </RowList>
  );
}

function IncomingRows({ invoices, showTenant }: { invoices: IncomingInvoice[]; showTenant: boolean }) {
  return (
    <RowList label="Incoming invoices">
      {invoices.map((inv) => (
        <li key={inv.id}>
          <Link to={`/finance/incoming/${inv.id}`} className={ROW}>
            <RowText
              title={inv.counterparty_name}
              aside={formatMoney(inv.amount, inv.currency)}
              sub={
                <>
                  {showTenant && (
                    <>
                      <TenantBadge tenantId={inv.tenant_id} plain /> ·{" "}
                    </>
                  )}
                  due {formatDate(inv.due_date)}
                </>
              }
              subAside={
                inv.needs_review ? (
                  <Badge tone="warning">Unchecked</Badge>
                ) : (
                  <span className="flex items-center gap-1">
                    <DocumentKindBadge kind={inv.document_kind} />
                    <IncomingStatusBadge
                      status={inv.payment_state === "partially_paid" ? "partially_paid" : inv.status}
                    />
                  </span>
                )
              }
            />
          </Link>
        </li>
      ))}
    </RowList>
  );
}

/* The desktop's list, and since 2026-12-30 what Finance opens with. Cards cut the
 * invoice number off and fit a dozen on a screen; here an amount stands under an
 * amount. The cards stay one click away (the operator 2026-07-26). */
function InvoiceTable({
  invoices,
  showTenant,
  sort,
  onSort,
  onError,
}: {
  invoices: Invoice[];
  showTenant: boolean;
  sort: string;
  onSort: (v: string) => void;
  onError: (msg: string | null) => void;
}) {
  const openPdf = useOpenInvoicePdf();
  return (
    <Card className="overflow-hidden">
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr>
              <Th>Number</Th>
              <SortTh label="Recipient" values={["recipient"]} sort={sort} onSort={onSort} />
              {showTenant && <Th>Company</Th>}
              <SortTh label="Issued" values={["date_desc", "date_asc"]} sort={sort} onSort={onSort} />
              <Th>Due</Th>
              <SortTh label="Status" values={["status"]} sort={sort} onSort={onSort} />
              <SortTh
                label="Amount"
                values={["amount_desc", "amount_asc"]}
                sort={sort}
                onSort={onSort}
                className="text-right"
              />
              <Th />
            </tr>
          </thead>
          <tbody>
            {invoices.map((inv) => (
              <tr key={inv.id} className="hover:bg-card-raised transition-colors">
                <Td className="whitespace-nowrap">
                  <Link to={`/finance/invoices/${inv.id}`} className="font-medium text-gray-900 hover:text-accent-500">
                    {inv.invoice_number}
                  </Link>
                  {inv.revision_count > 0 && (
                    <span className="ml-1.5 inline-block align-[-2px] text-gray-400" title="Corrected after it was sent">
                      <Icon name="edit" className="h-3.5 w-3.5" label="Corrected after it was sent" />
                    </span>
                  )}
                  {inv.version > 1 && <span className="ml-1.5 text-xs text-gray-400">v{inv.version}</span>}
                </Td>
                <Td className="max-w-48 truncate">{inv.recipient_name}</Td>
                {showTenant && (
                  <Td>
                    <TenantBadge tenantId={inv.tenant_id} short />
                  </Td>
                )}
                <Td className="whitespace-nowrap text-gray-500">{formatDate(inv.issue_date)}</Td>
                <Td className="whitespace-nowrap text-gray-500">{formatDate(inv.due_date)}</Td>
                <Td>
                  <StatusQuickSelect invoice={inv} onError={onError} />
                </Td>
                <Td className="text-right whitespace-nowrap font-medium text-gray-900 tabular-nums">
                  {formatMoney(inv.total_amount, inv.currency)}
                </Td>
                <Td className="text-right">
                  <PrintPdfButton url={`/invoices/${inv.id}/pdf`} label="" title="Print the invoice" />
                  <Button size="sm" variant="ghost" onClick={() => openPdf(inv.id)}>
                    PDF
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

/* ── Outgoing section ──────────────────────────────────────────── */

// D51: lists run the full width, up to five card columns.
const GRID = "grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5 gap-3";

// The statuses each money tile totals, and therefore filters to.
const OUTSTANDING_STATUSES = ["sent", "overdue", "reminded"] as const;

function OutgoingSection({ tenantParam, tabs, newHref }: { tenantParam: string; tabs: React.ReactNode; newHref: (base: string) => string }) {
  const [params, setParams] = useSearchParams();
  const selected = parseStatusParam(params.get("status") ?? "", INVOICE_STATUSES, OPEN_INVOICE_STATUSES);
  const dateFrom = params.get("from") ?? "";
  const dateTo = params.get("to") ?? "";
  const search = params.get("q") ?? "";
  const sort = params.get("sort") ?? "date_desc";
  const view: View = params.get("view") === "cards" ? "cards" : "list";
  const [actionError, setActionError] = useState<string | null>(null);

  function setParam(key: string, value: string) {
    setParams((p) => {
      if (value) p.set(key, value);
      else p.delete(key);
      return p;
    });
  }

  function setStatuses(next: string[] | null) {
    setParam("status", next === null ? "" : serialiseStatusParam(next, INVOICE_STATUSES, OPEN_INVOICE_STATUSES));
  }

  // date_desc is the default, so it drops out of the URL rather than being
  // spelled out. One place, because the select and the column headers both
  // write this param.
  function setSort(v: string) {
    setParam("sort", v === "date_desc" ? "" : v);
  }

  const { data: invoices = [], isLoading, error } = useQuery<Invoice[]>({
    queryKey: ["invoices", tenantParam],
    queryFn: () =>
      api.get("/invoices", { params: tenantParam ? { tenant: tenantParam } : {} }).then((r) => r.data),
  });
  // NI-2 b2: the currency these tiles sum in (see `listCurrency`).
  const currencyOf = useTenantCurrency();
  const currency = listCurrency(invoices, currencyOf(/^d+$/.test(tenantParam) ? Number(tenantParam) : null));

  // Counts and sums always describe the WHOLE tab, never the current filter:
  // they are the overview you filter from, so they must not move when you
  // click one of them.
  const totals = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const s of INVOICE_STATUSES) counts[s] = 0;
    let outstandingSum = 0, outstandingCount = 0;
    let overdueSum = 0, overdueCount = 0;
    let paidSum = 0, paidCount = 0;
    for (const inv of invoices) {
      counts[inv.status] = (counts[inv.status] ?? 0) + 1;
      // A part-paid invoice counts under BOTH its workflow status and this one,
      // which is exactly how the filter behaves (the backend matches either
      // axis). It is still overdue AND still half settled; hiding one of those
      // to keep the totals tidy would hide the thing you needed to know.
      if (inv.payment_state === "partially_paid") {
        counts.partially_paid = (counts.partially_paid ?? 0) + 1;
      }
      // Since D80 the money tiles count what is still OWED, not what was
      // billed: a half-settled invoice belongs in "outstanding" for its
      // remainder only, or the tile overstates the month.
      const owed = Number(inv.amount_outstanding);
      if (OUTSTANDING_STATUSES.includes(inv.status as (typeof OUTSTANDING_STATUSES)[number])) {
        outstandingSum += owed;
        outstandingCount += 1;
      }
      if (inv.status === "overdue") {
        overdueSum += owed;
        overdueCount += 1;
      }
      // Only fully settled invoices, so the figure keeps matching the rows the
      // tile filters to (the rule from the operator’s 14-B feedback round).
      if (inv.status === "paid") {
        paidSum += Number(inv.amount_paid);
        paidCount += 1;
      }
    }
    return { counts, outstandingSum, outstandingCount, overdueSum, overdueCount, paidSum, paidCount };
  }, [invoices]);

  const filtered = useMemo(() => {
    const list = invoices.filter((inv) => {
      if (!selected.includes(inv.status)) return false;
      if (dateFrom && inv.issue_date < dateFrom) return false;
      if (dateTo && inv.issue_date > dateTo) return false;
      if (search) {
        const needle = search.toLowerCase();
        if (
          !inv.recipient_name.toLowerCase().includes(needle) &&
          !invoiceNumberMatches(inv.invoice_number, needle)
        ) {
          return false;
        }
      }
      return true;
    });
    const byDateDesc = (a: Invoice, b: Invoice) => b.issue_date.localeCompare(a.issue_date) || b.id - a.id;
    switch (sort) {
      case "date_asc":
        return [...list].sort((a, b) => a.issue_date.localeCompare(b.issue_date) || a.id - b.id);
      case "amount_desc":
        return [...list].sort((a, b) => Number(b.total_amount) - Number(a.total_amount) || byDateDesc(a, b));
      case "amount_asc":
        return [...list].sort((a, b) => Number(a.total_amount) - Number(b.total_amount) || byDateDesc(a, b));
      case "recipient":
        return [...list].sort((a, b) => a.recipient_name.localeCompare(b.recipient_name) || byDateDesc(a, b));
      case "status":
        return [...list].sort(
          (a, b) =>
            INVOICE_STATUSES.indexOf(a.status as (typeof INVOICE_STATUSES)[number]) -
              INVOICE_STATUSES.indexOf(b.status as (typeof INVOICE_STATUSES)[number]) || byDateDesc(a, b),
        );
      default:
        return [...list].sort(byDateDesc);
    }
  }, [invoices, selected, dateFrom, dateTo, search, sort]);

  const isDefaultStatus = params.get("status") === null;
  const hasOtherFilters = Boolean(dateFrom || dateTo || search);
  const showTenant = tenantParam === "all";

  // Defined once and rendered either inline (desktop) or inside the sheet
  // (phone) — see the comment at the toolbar.
  const isMobile = useIsMobile();
  const statusGroup = (
    <>
      <StatusChips
        all={INVOICE_STATUSES}
        counts={totals.counts}
        selected={selected}
        defaults={OPEN_INVOICE_STATUSES}
        onChange={setStatuses}
      />
      {!isDefaultStatus && (
        <Button size="sm" variant="ghost" onClick={() => setParam("status", "")}>
          Show open only
        </Button>
      )}
    </>
  );
  const filterRow = (
    <FilterRow
      search={search}
      onSearch={(v) => setParam("q", v)}
      searchPlaceholder="Search recipient or number"
      dateFrom={dateFrom}
      dateTo={dateTo}
      onDate={(which, v) => setParam(which, v)}
      sort={sort}
      onSort={setSort}
      view={view}
      onView={(v) => setParam("view", v === "list" ? "" : v)}
      resultCount={isLoading ? null : filtered.length}
    />
  );
  // What the badge counts: anything narrowing the list away from its default.
  // A non-default status SET counts as one, not as six — the number has to read
  // as "how much am I hiding", and six would be alarming for one click.
  const activeFilterCount =
    (isDefaultStatus ? 0 : 1) + (dateFrom ? 1 : 0) + (dateTo ? 1 : 0) + (search ? 1 : 0);

  /* D161: the money tiles answer "how does it stand overall", which on a phone
     is never the first question. They move BELOW the list under md and stay
     exactly where they were above it. Moved rather than hidden — the figures
     are half the reason this screen exists — and moved by POSITION rather than
     by a `hidden md:grid` class, because that would put two display utilities
     on one element and let Tailwind's output order decide which wins (§5). */
  const moneyStrip = (
    <MoneyStrip count={3}>
      <MoneyTile
        currency={currency}
        label="Outstanding"
        amount={totals.outstandingSum}
        count={totals.outstandingCount}
        tone="text-accent-500"
        statuses={OUTSTANDING_STATUSES}
        selected={selected}
        onFilter={setStatuses}
      />
      <MoneyTile
        currency={currency}
        label="Overdue"
        amount={totals.overdueSum}
        count={totals.overdueCount}
        tone={totals.overdueCount > 0 ? "text-red-600" : undefined}
        statuses={["overdue"]}
        selected={selected}
        onFilter={setStatuses}
      />
      <MoneyTile
        currency={currency}
        label="Paid"
        amount={totals.paidSum}
        count={totals.paidCount}
        tone="text-emerald-600"
        statuses={["paid"]}
        selected={selected}
        onFilter={setStatuses}
      />
    </MoneyStrip>
  );

  return (
    <div className={cx("space-y-4", TOOLBAR_CLEARANCE)}>
      {/* D160: below md everything except the Outgoing/Incoming tabs folds into
          one sheet. This screen counted SEVEN control rows on the operator’s phone and
          the first invoice was entirely below the fold; the tabs stay out
          because they are navigation between two different lists, not a filter
          on one.
          The two branches are explicit rather than one `FilterSheet` wrapping
          everything, and that is the whole point: the status chips and the
          filter row are SIBLINGS AT DIFFERENT LEVELS of the toolbar, so nesting
          both inside one wrapper would have pulled the filter row up into the
          chip row on the desktop. Same JSX either way — the two groups are
          defined once, above — so the desktop tree is unchanged and the two
          cannot drift. */}
      <StickyToolbar>
        <div className="flex items-center gap-3 flex-wrap">
          {tabs}
          {!isMobile && statusGroup}
          {isMobile && (
            <FilterSheet activeCount={activeFilterCount}>
              {statusGroup}
              {filterRow}
            </FilterSheet>
          )}
        </div>
        {!isMobile && filterRow}
      </StickyToolbar>

      {!isMobile && moneyStrip}

      {actionError && (
        <p className="text-sm text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{actionError}</p>
      )}

      {isLoading ? (
        <SkeletonList rows={6} variant={view === "list" ? "row" : "card"} />
      ) : error ? (
        <EmptyState title="Failed to load invoices." />
      ) : filtered.length === 0 ? (
        <EmptyState
          title={
            selected.length === 0
              ? "No status selected."
              : isDefaultStatus && !hasOtherFilters
                ? "Nothing open."
                : "No invoices match these filters."
          }
          hint={
            selected.length === 0
              ? "Switch at least one status back on."
              : isDefaultStatus && !hasOtherFilters
                ? "Everything is paid. Switch on Paid to see the settled ones."
                : undefined
          }
          action={
            isDefaultStatus && !hasOtherFilters && invoices.length === 0 ? (
              <Link to={newHref("/finance/invoices/new")}>
                <Button variant="primary">New invoice</Button>
              </Link>
            ) : !isDefaultStatus || hasOtherFilters ? (
              <Button
                onClick={() =>
                  setParams((p) => {
                    ["status", "from", "to", "q"].forEach((k) => p.delete(k));
                    return p;
                  })
                }
              >
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : isMobile ? (
        <InvoiceRows invoices={filtered} showTenant={showTenant} />
      ) : view === "list" ? (
        <InvoiceTable
          invoices={filtered}
          showTenant={showTenant}
          sort={sort}
          onSort={setSort}
          onError={setActionError}
        />
      ) : (
        <div className={GRID}>
          {filtered.map((inv) => (
            <InvoiceCard key={inv.id} invoice={inv} showTenant={showTenant} onError={setActionError} />
          ))}
        </div>
      )}

      {isMobile && moneyStrip}
    </div>
  );
}

/* ── Incoming section ──────────────────────────────────────────── */

function IncomingSection({ tenantParam, tabs, newHref }: { tenantParam: string; tabs: React.ReactNode; newHref: (base: string) => string }) {
  const [params, setParams] = useSearchParams();
  // "i_"-prefixed keys so incoming filters don't clash with the outgoing tab's
  // status/from/to/q params on the same page.
  const selected = parseStatusParam(params.get("i_status") ?? "", INCOMING_STATUSES, OPEN_INCOMING_STATUSES);
  const dateFrom = params.get("i_from") ?? "";
  const dateTo = params.get("i_to") ?? "";
  const search = params.get("i_q") ?? "";
  const sort = params.get("i_sort") ?? "date_desc";
  const view: View = params.get("i_view") === "cards" ? "cards" : "list";

  function setParam(key: string, value: string) {
    setParams((p) => {
      if (value) p.set(key, value);
      else p.delete(key);
      return p;
    });
  }

  function setStatuses(next: string[] | null) {
    setParam(
      "i_status",
      next === null ? "" : serialiseStatusParam(next, INCOMING_STATUSES, OPEN_INCOMING_STATUSES),
    );
  }

  function setSort(v: string) {
    setParam("i_sort", v === "date_desc" ? "" : v);
  }

  const { data: invoices = [], isLoading, error } = useQuery<IncomingInvoice[]>({
    queryKey: ["incoming-invoices", tenantParam],
    queryFn: () =>
      api.get("/incoming-invoices", { params: tenantParam ? { tenant: tenantParam } : {} }).then((r) => r.data),
  });
  // NI-2 b2: the currency these tiles sum in (see `listCurrency`).
  const currencyOf = useTenantCurrency();
  const currency = listCurrency(invoices, currencyOf(/^d+$/.test(tenantParam) ? Number(tenantParam) : null));

  const showTenant = tenantParam === "all";

  const totals = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const s of INCOMING_STATUSES) counts[s] = 0;
    let toPaySum = 0, toPayCount = 0;
    let unapprovedSum = 0, unapprovedCount = 0;
    for (const inv of invoices) {
      counts[inv.status] = (counts[inv.status] ?? 0) + 1;
      if (inv.payment_state === "partially_paid") {
        counts.partially_paid = (counts.partially_paid ?? 0) + 1;
      }
      // What is left to pay, not what was billed (D80). the operator paid a 78 635
      // deposit on an 85 473 invoice and the tile still read 85 473 — the
      // number he needed was the 6 837 he still owes.
      if (inv.status === "approved") {
        toPaySum += Number(inv.amount_outstanding);
        toPayCount += 1;
      }
      if (inv.status === "draft") {
        unapprovedSum += Number(inv.amount_outstanding);
        unapprovedCount += 1;
      }
    }
    return { counts, toPaySum, toPayCount, unapprovedSum, unapprovedCount };
  }, [invoices]);

  const filtered = useMemo(() => {
    const list = invoices.filter((inv) => {
      if (!selected.includes(inv.status)) return false;
      if (dateFrom && inv.issue_date < dateFrom) return false;
      if (dateTo && inv.issue_date > dateTo) return false;
      if (search && !inv.counterparty_name.toLowerCase().includes(search.toLowerCase())) return false;
      return true;
    });
    const byDateDesc = (a: IncomingInvoice, b: IncomingInvoice) =>
      b.issue_date.localeCompare(a.issue_date) || b.id - a.id;
    switch (sort) {
      case "date_asc":
        return [...list].sort((a, b) => a.issue_date.localeCompare(b.issue_date) || a.id - b.id);
      case "amount_desc":
        return [...list].sort((a, b) => Number(b.amount) - Number(a.amount) || byDateDesc(a, b));
      case "amount_asc":
        return [...list].sort((a, b) => Number(a.amount) - Number(b.amount) || byDateDesc(a, b));
      case "recipient":
        return [...list].sort((a, b) => a.counterparty_name.localeCompare(b.counterparty_name) || byDateDesc(a, b));
      case "status":
        return [...list].sort(
          (a, b) =>
            INCOMING_STATUSES.indexOf(a.status as (typeof INCOMING_STATUSES)[number]) -
              INCOMING_STATUSES.indexOf(b.status as (typeof INCOMING_STATUSES)[number]) || byDateDesc(a, b),
        );
      default:
        return [...list].sort(byDateDesc);
    }
  }, [invoices, selected, dateFrom, dateTo, search, sort]);

  const isDefaultStatus = params.get("i_status") === null;
  const hasOtherFilters = Boolean(dateFrom || dateTo || search);

  // Same two-branch shape as the outgoing tab above — see the comment there.
  const isMobile = useIsMobile();
  const statusGroup = (
    <>
      <StatusChips
        all={INCOMING_STATUSES}
        counts={totals.counts}
        selected={selected}
        defaults={OPEN_INCOMING_STATUSES}
        onChange={setStatuses}
      />
      {!isDefaultStatus && (
        <Button size="sm" variant="ghost" onClick={() => setParam("i_status", "")}>
          Show open only
        </Button>
      )}
    </>
  );
  const filterRow = (
    <FilterRow
      search={search}
      onSearch={(v) => setParam("i_q", v)}
      searchPlaceholder="Search counterparty"
      dateFrom={dateFrom}
      dateTo={dateTo}
      onDate={(which, v) => setParam(`i_${which}`, v)}
      sort={sort}
      onSort={setSort}
      view={view}
      onView={(v) => setParam("i_view", v === "list" ? "" : v)}
      resultCount={isLoading ? null : filtered.length}
    />
  );
  const activeFilterCount =
    (isDefaultStatus ? 0 : 1) + (dateFrom ? 1 : 0) + (dateTo ? 1 : 0) + (search ? 1 : 0);
  // D161, as on the outgoing tab: moved below the list under md, not hidden.
  const moneyStrip = (
    <MoneyStrip count={2}>
      <MoneyTile
        currency={currency}
        label="Approved, to pay"
        amount={totals.toPaySum}
        count={totals.toPayCount}
        tone="text-amber-700"
        statuses={["approved"]}
        selected={selected}
        onFilter={setStatuses}
      />
      <MoneyTile
        currency={currency}
        label="Draft, not approved"
        amount={totals.unapprovedSum}
        count={totals.unapprovedCount}
        statuses={["draft"]}
        selected={selected}
        onFilter={setStatuses}
      />
    </MoneyStrip>
  );

  return (
    <div className={cx("space-y-4", TOOLBAR_CLEARANCE)}>
      <StickyToolbar>
        <div className="flex items-center gap-3 flex-wrap">
          {tabs}
          {!isMobile && statusGroup}
          {isMobile && (
            <FilterSheet activeCount={activeFilterCount}>
              {statusGroup}
              {filterRow}
            </FilterSheet>
          )}
        </div>
        {!isMobile && filterRow}
      </StickyToolbar>

      {!isMobile && moneyStrip}

      {isLoading ? (
        <SkeletonList rows={6} variant={view === "list" ? "row" : "card"} />
      ) : error ? (
        <EmptyState title="Failed to load incoming invoices." />
      ) : filtered.length === 0 ? (
        <EmptyState
          title={
            selected.length === 0
              ? "No status selected."
              : isDefaultStatus && !hasOtherFilters
                ? "Nothing open."
                : "No incoming invoices match these filters."
          }
          hint={
            selected.length === 0
              ? "Switch at least one status back on."
              : isDefaultStatus && !hasOtherFilters
                ? "Everything is paid. Switch on Paid to see the settled ones."
                : undefined
          }
          action={
            isDefaultStatus && !hasOtherFilters && invoices.length === 0 ? (
              <Link to={newHref("/finance/incoming/new")}>
                <Button variant="primary">Record an incoming invoice</Button>
              </Link>
            ) : !isDefaultStatus || hasOtherFilters ? (
              <Button
                onClick={() =>
                  setParams((p) => {
                    ["i_status", "i_from", "i_to", "i_q"].forEach((k) => p.delete(k));
                    return p;
                  })
                }
              >
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : isMobile ? (
        <IncomingRows invoices={filtered} showTenant={showTenant} />
      ) : view === "list" ? (
        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr>
                  <SortTh label="Counterparty" values={["recipient"]} sort={sort} onSort={setSort} />
                  {showTenant && <Th>Company</Th>}
                  <SortTh label="Issued" values={["date_desc", "date_asc"]} sort={sort} onSort={setSort} />
                  <Th>Due</Th>
                  <SortTh label="Status" values={["status"]} sort={sort} onSort={setSort} />
                  <SortTh
                    label="Amount"
                    values={["amount_desc", "amount_asc"]}
                    sort={sort}
                    onSort={setSort}
                    className="text-right"
                  />
                  <Th />
                </tr>
              </thead>
              <tbody>
                {filtered.map((inv) => (
                  <tr key={inv.id} className="hover:bg-card-raised transition-colors">
                    <Td className="max-w-48 truncate">
                      <Link to={`/finance/incoming/${inv.id}`} className="font-medium text-gray-900 hover:text-accent-500">
                        {inv.counterparty_name}
                      </Link>
                      {inv.needs_review && (
                        <Badge
                          tone="warning"
                          className="ml-1.5"
                          title="Imported automatically, nobody has checked the figures yet"
                        >
                          Unchecked
                        </Badge>
                      )}
                    </Td>
                    {showTenant && (
                      <Td>
                        <TenantBadge tenantId={inv.tenant_id} short />
                      </Td>
                    )}
                    <Td className="whitespace-nowrap text-gray-500">{formatDate(inv.issue_date)}</Td>
                    <Td className="whitespace-nowrap text-gray-500">{formatDate(inv.due_date)}</Td>
                    <Td>
                      <span className="inline-flex items-center gap-1 flex-wrap">
                        <IncomingStatusBadge status={inv.status} />
                        <DocumentKindBadge kind={inv.document_kind} />
                      </span>
                    </Td>
                    <Td className="text-right whitespace-nowrap font-medium text-gray-900 tabular-nums">
                      {formatMoney(inv.amount, inv.currency)}
                    </Td>
                    <Td className="text-right">
                      {/* A watched-folder draft carries the document's OneDrive
                          PATH, not a URL — rendering that as a link would give
                          a dead one. Same field, two shapes, told apart by the
                          scheme. */}
                      {isDocumentUrl(inv.external_ref) ? (
                        <a
                          href={inv.external_ref!}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-xs text-accent-500 hover:underline"
                          title="Original document"
                        >
                          Document
                        </a>
                      ) : (
                        inv.external_ref && (
                          <span className="text-xs text-gray-400" title={inv.external_ref}>
                            In OneDrive
                          </span>
                        )
                      )}
                    </Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      ) : (
        <div className={GRID}>
          {filtered.map((inv) => {
            const amount = formatMoney(inv.amount, inv.currency);
            return (
              <Card key={inv.id} className="hover:border-border-strong transition-colors">
                <Link to={`/finance/incoming/${inv.id}`} className="block p-3 space-y-1.5 rounded-xl">
                  <div className="flex flex-wrap items-start justify-between gap-x-2 gap-y-1">
                    <span className="min-w-0 max-w-full truncate text-sm font-medium text-gray-900">{inv.counterparty_name}</span>
                    <span className="flex flex-wrap items-center gap-1">
                      {/* Two badges, because they answer two questions: how far
                          along the workflow is, and how much money has moved.
                          Only showing the first is what sent the operator into the
                          detail page to find out anything was paid at all. */}
                      {inv.needs_review && (
                        <Badge
                          tone="warning"
                          title="Imported automatically, nobody has checked the figures yet"
                        >
                          Unchecked
                        </Badge>
                      )}
                      {inv.payment_state === "partially_paid" && (
                        <IncomingStatusBadge status="partially_paid" />
                      )}
                      <IncomingStatusBadge status={inv.status} />
                      <DocumentKindBadge kind={inv.document_kind} />
                    </span>
                  </div>
                  {showTenant && <TenantBadge tenantId={inv.tenant_id} short />}
                  <p className="text-xs text-gray-400">
                    Issued {formatDate(inv.issue_date)} · Due {formatDate(inv.due_date)}
                  </p>
                  {inv.payment_state === "partially_paid" && (
                    <p className="text-xs text-gray-500">
                      {formatMoney(inv.amount_paid, inv.currency)} paid,{" "}
                      {formatMoney(inv.amount_outstanding, inv.currency)} left
                    </p>
                  )}
                  <div className="flex items-end justify-between gap-2 pt-0.5">
                    <p className="text-base font-semibold text-gray-900 tabular-nums truncate" title={amount}>
                      {amount}
                    </p>
                    {inv.external_ref && (
                      <span className="flex-shrink-0 text-gray-400" title="Original document linked">
                        <Icon name="link" className="h-4 w-4" label="Original document linked" />
                      </span>
                    )}
                  </div>
                </Link>
              </Card>
            );
          })}
        </div>
      )}

      {isMobile && moneyStrip}
    </div>
  );
}

/* ── Main page ─────────────────────────────────────────────────── */

/* StickyToolbar and TOOLBAR_CLEARANCE moved to @/components/ui in 14-C — this
 * was one of two identical copies (the other in ContactsPage), and staff and
 * rentals needed a third. The hard-won anatomy notes live with the primitive. */

export default function FinancePage() {
  const [params, setParams] = useSearchParams();
  const { user } = useAuth();
  const tenants = useTenants();
  const tab = (params.get("tab") as Tab) ?? "outgoing";
  const isPhone = useIsMobile();

  // Module-level tenant selector (decision 2026-07-13, Optimierungsrunde
  // Finance/Invoicing): Finance is the tenant-scoped module, so the selector
  // lives HERE, not in the sidebar. "" = active tenant (backend default),
  // a tenant id = explicit choice, "all" = both companies.
  const rawTenantParam = params.get("tenant") ?? "";
  // An explicit id equal to the active tenant behaves like the default.
  const tenantParam = rawTenantParam === String(user?.default_tenant_id ?? "") ? "" : rawTenantParam;

  function setTab(t: Tab) {
    setParams((p) => {
      p.set("tab", t);
      return p;
    });
  }

  function setTenant(value: string) {
    setParams((p) => {
      if (value) p.set("tenant", value);
      else p.delete("tenant");
      return p;
    });
  }

  const activeTenantId = String(user?.default_tenant_id ?? "");
  const tenantChoices: { value: string; label: string }[] = [
    ...tenants.map((t) => ({
      // The active tenant maps to "" so the URL stays clean by default.
      value: String(t.id) === activeTenantId ? "" : String(t.id),
      // Short, for the same reason the finance card grid uses the short badge
      // (14-B): the legal suffix is not what tells the two companies apart. At
      // full length these three options measured 479px on a 335px phone screen
      // and were the largest single overflow on this route.
      label: shortCompanyName(t.display_name),
    })),
    { value: "all", label: "Both" },
  ];

  // The module accent follows the VIEWED company (the operator 2026-07-27): pick
  // tenant B in the switcher and the page's buttons and chips turn orange, pick
  // tenant A and they turn blue. Finance shows one company at a time here, so the
  // colour is semantically true — D54's "chrome stays neutral" is about
  // cross-tenant surfaces, which this explicitly is not. "" (active) and "all"
  // carry no attribute: the active company's accent inherits from <html>.
  const viewedTenantSlug =
    tenantParam && tenantParam !== "all"
      ? tenants.find((t) => String(t.id) === tenantParam)?.name
      : undefined;

  /* A new document belongs to the company you are LOOKING at, not to the one
   * set as your default in Settings (the operator 2026-07-28: "wahrscheinlich nimmt
   * es die beim user gesetzte default company, soll aber nicht gelten, wenn der
   * user vorher den tenant bei finance wechselt"). The selector is this
   * module's answer to "which company", so switching it and then clicking New
   * has to carry over — otherwise every tenant A invoice starts as a tenant B one
   * and has to be corrected by hand.
   *
   * Passed as an explicit id, because "" means "my default" further down and
   * that is exactly the meaning we are trying to get away from here. "Both"
   * has no single answer, so it falls back to the default. */
  const newDocumentTenant = tenantParam === "all" ? "" : tenantParam || activeTenantId;
  const newHref = (base: string) =>
    newDocumentTenant ? `${base}?tenant=${newDocumentTenant}` : base;

  // Outgoing/Incoming rides in the sticky toolbar next to the status chips
  // rather than in the page header: it answers "what am I looking at", the
  // same question the chips answer, and it has to stay reachable while the
  // list scrolls. The header keeps what is about the page as a whole, the
  // company and the one primary action.
  const tabs = (
    <Segmented
      value={tab}
      options={[
        { value: "outgoing", label: "Outgoing" },
        { value: "incoming", label: "Incoming" },
        { value: "expenses", label: "Expenses" },
        // Written out it is cut off on a phone, where the strip scrolls sideways.
        { value: "profit", label: isPhone ? "P&L" : "Profit and loss" },
      ]}
      onChange={setTab}
      tabs
      ariaLabel="What to show"
    />
  );

  /* Recording an expense is a dialog, not a route: the act it has to beat is
   * somebody standing at a till with a phone, and a navigation there means a
   * lost form the moment anything interrupts. */
  const [recording, setRecording] = useState(false);
  const pageQc = useQueryClient();
  const toast = useToast();

  /* The same year as the screen, and as complete as this person may see it. */
  async function downloadProfitLoss() {
    const year = params.get("year") ?? String(new Date().getFullYear());
    try {
      await fetchBlob(`/profit-loss/xlsx?year=${year}${tenantParam ? `&tenant=${tenantParam}` : ""}`, {
        filename: `Profit_and_Loss_${year}.xlsx`,
      });
    } catch {
      toast("Could not create the Excel file.", "error");
    }
  }

  return (
    <div className="space-y-4" data-tenant={viewedTenantSlug}>
      <PageHeader
        title="Finance"
        scope={
          tenants.length > 0 &&
          (isPhone ? (
            <QuietSelect value={tenantParam} options={tenantChoices} onChange={setTenant} ariaLabel="Company" />
          ) : (
            <Segmented value={tenantParam} options={tenantChoices} onChange={setTenant} ariaLabel="Company" />
          ))
        }
        actions={
          <>
            {/* the operator, 2026-07-30: trigger the folder check where the drafts land,
                not only in Settings. */}
            {tab === "incoming" && <CheckFoldersButton />}
            {tab === "expenses" ? (
              <Button variant="primary" icon="plus" onClick={() => setRecording(true)}>
                Record expense
              </Button>
            ) : tab === "profit" ? (
              tenantParam !== "all" && (
                <Button variant="primary" icon="download" onClick={downloadProfitLoss}>
                  Download Excel
                </Button>
              )
            ) : (
              <Link to={newHref(tab === "outgoing" ? "/finance/invoices/new" : "/finance/incoming/new")}>
                <Button variant="primary" icon="plus">
                  {tab === "outgoing" ? "New invoice" : "New incoming"}
                </Button>
              </Link>
            )}
          </>
        }
      />

      {/* Stuck filings, on all three tabs rather than only on Expenses: a
          supplier invoice's filing can fail too, and the one surface that
          shows it today is that invoice's own page, which nobody opens unless
          they already suspect something. Renders nothing when everything has
          gone through. */}
      <OpenFilingsNotice />

      {tab === "outgoing" ? (
        <OutgoingSection tenantParam={tenantParam} tabs={tabs} newHref={newHref} />
      ) : tab === "incoming" ? (
        <IncomingSection tenantParam={tenantParam} tabs={tabs} newHref={newHref} />
      ) : tab === "profit" ? (
        <ProfitLossSection tenantParam={tenantParam} tabs={tabs} />
      ) : (
        <ExpensesSection
          tenantParam={tenantParam}
          tabs={tabs}
          onRecord={() => setRecording(true)}
        />
      )}

      {recording && (
        <RecordExpenseDialog
          tenantId={tenantParam || activeTenantId}
          onClose={() => setRecording(false)}
          // The list and the sheet's status both move when an expense lands.
          onRecorded={() => void pageQc.invalidateQueries({ queryKey: ["expenses"] })}
        />
      )}
    </div>
  );
}
