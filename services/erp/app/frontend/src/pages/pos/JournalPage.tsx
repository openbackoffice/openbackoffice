import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PosJournal, PosJournalGroup, PosSale } from "@/lib/types";
import { PosShell } from "@/components/pos/PosNav";
import { DeliveryLine, ReceiptHandover } from "@/components/pos/ReceiptHandover";
import { SaleBooks, useSaleBooks } from "@/components/pos/SaleBooks";
import { useToast } from "@/components/Toast";
import { useTenants } from "@/components/TenantBadge";
import { formatMoney } from "@/lib/invoiceFormat";
import { formatTime } from "@/lib/datetime";
import { useIsMobile } from "@/lib/useIsMobile";
import { fetchBlob } from "@/lib/staffFormat";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Field,
  FilterSheet,
  Input,
  Modal,
  Segmented,
  Stat,
  Td,
  TableWrap,
  Th,
  TEXT_ACTION,
  cx,
} from "@/components/ui";

// Day end. The question this screen answers is "does the cash in the drawer
// match?", so it defaults to today and counts voided sales SEPARATELY rather
// than hiding them — a drawer that is short needs somewhere to look.
//
// The date range lives in the URL (UI rule): a link to a particular day's
// takings has to survive being sent to someone else and being reloaded.

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

function GroupTable({
  title,
  rows,
  showQuantity,
  currency,
}: {
  title: string;
  rows: PosJournalGroup[];
  showQuantity?: boolean;
  /** The journal's own currency (the till's company). */
  currency: string;
}) {
  if (rows.length === 0) return null;
  return (
    <Card as="section">
      <CardHeader title={title} />
      <CardBody className="p-0">
        <TableWrap>
          <thead>
            <tr>
              <Th>{title}</Th>
              {showQuantity && <Th className="text-right">Qty</Th>}
              <Th className="text-right">Sales</Th>
              <Th className="text-right">Total</Th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.key}>
                <Td className="text-gray-900">{row.label}</Td>
                {showQuantity && (
                  <Td className="text-right tabular-nums">
                    {row.quantity === null ? "—" : Number(row.quantity)}
                  </Td>
                )}
                <Td className="text-right tabular-nums">{row.count}</Td>
                <Td className="text-right tabular-nums whitespace-nowrap" title={formatMoney(row.total, currency)}>
                  {formatMoney(row.total, currency)}
                </Td>
              </tr>
            ))}
          </tbody>
        </TableWrap>
      </CardBody>
    </Card>
  );
}

function VoidDialog({
  sale,
  onClose,
  onVoided,
}: {
  sale: PosSale;
  onClose: () => void;
  onVoided: () => void;
}) {
  const toast = useToast();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    setBusy(true);
    try {
      await api.post(`/pos/sales/${sale.id}/void`, { reason: reason.trim() || null });
      toast(`${sale.receipt_number} voided.`);
      onVoided();
      onClose();
    } catch (err: any) {
      toast(err?.response?.data?.detail ?? "Could not void the sale.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title={`Void ${sale.receipt_number}`}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="danger" onClick={submit} disabled={busy}>
            {busy ? "Voiding…" : "Void sale"}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-gray-500">
          The sale stays on record and stops counting towards the day's takings. Receipt numbers
          run in sequence, so a deleted sale would leave a gap nobody can explain.
        </p>
        <Field label="Reason" hint="Optional, but it is what makes a short drawer explainable.">
          <Input
            autoFocus
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="e.g. rang up the wrong drink"
          />
        </Field>
      </div>
    </Modal>
  );
}

/** Re-showing the QR after the guest has walked off, or after a sale from before
 *  this feature existed. Minting again is safe — a link already handed out keeps
 *  working, because the plaintext of the earlier one cannot be recovered and
 *  killing it would break a bookmark somebody already made. */
function HandoverDialog({
  sale,
  onClose,
  onChanged,
}: {
  sale: PosSale;
  onClose: () => void;
  onChanged: () => void;
}) {
  return (
    <Modal
      // wide, so the QR tile sits beside its explanation rather than wrapping
      // under it — the default max-w-md leaves the text column too narrow once
      // a 148px code and its quiet zone are in the row.
      wide
      title={`Guest copy — ${sale.receipt_number}`}
      onClose={onClose}
      footer={<Button onClick={onClose}>Done</Button>}
    >
      <ReceiptHandover sale={sale} onDelivery={onChanged} />
    </Modal>
  );
}

/** Why a Bitcoin sale ended where it did, in the day-end's words. */
const ENDED_LABEL: Partial<Record<NonNullable<PosSale["payment_stage"]>, string>> = {
  expired: "Expired",
  cancelled: "Cancelled",
  invalid: "Invalid",
  not_started: "Not started",
};

const FLAG_LABEL: Record<NonNullable<PosSale["payment_flag"]>, string> = {
  paid_after_cancel: "Paid after cancel",
  paid_after_expiry: "Paid after expiry",
  partial_payment: "Partial payment, refund",
  overpaid: "Overpaid",
  marked_in_btcpay: "Set in BTCPay",
};

/** The state column that fits in the receipt cell: void, and for Bitcoin how
 *  the money went (POS-BTC-1). A flag is the thing a person must look at. */
function SaleStateBadges({ sale }: { sale: PosSale }) {
  const stage = sale.payment_stage;
  return (
    <>
      {sale.voided_at && (
        <Badge tone="danger" title={sale.void_reason ?? undefined}>
          {(stage && ENDED_LABEL[stage]) ?? "Void"}
        </Badge>
      )}
      {!sale.voided_at && sale.payment_status === "pending" && (
        <Badge
          tone="info"
          title={sale.payment_released_at ? "Handed over before the confirmation" : undefined}
        >
          {stage === "confirming" || stage === "late_payment_confirming"
            ? "Confirming"
            : "Awaiting payment"}
        </Badge>
      )}
      {sale.payment_flag && (
        <Badge tone="warning">{FLAG_LABEL[sale.payment_flag]}</Badge>
      )}
    </>
  );
}

const REMOTE_METHOD_LABEL: Record<string, string> = {
  lightning: "Lightning",
  onchain: "On-chain",
};

/** "Open the transaction" (POS-BTC-2, the operator’s choice): every Bitcoin sale links
 *  to its invoice in BTCPay, which shows Lightning and on-chain alike and asks
 *  no third party. One line per payment that arrived, with the start and end of
 *  its id, so it can be matched against the wallet; an unpaid invoice still
 *  links (a partial payment to refund lives there). Needs a BTCPay login. */
function BitcoinPaymentLinks({ sale }: { sale: PosSale }) {
  if (!sale.payment_link) return null;
  const link = (children: string, key: string, title?: string) => (
    <a
      key={key}
      href={sale.payment_link ?? undefined}
      target="_blank"
      rel="noopener noreferrer"
      title={title}
      className={cx(TEXT_ACTION, "whitespace-nowrap")}
    >
      {children}
    </a>
  );
  if (sale.remote_payments.length === 0) return link("Invoice in BTCPay", "invoice");
  return (
    <span className="flex flex-wrap gap-x-4 max-md:gap-y-2 md:flex-col">
      {sale.remote_payments.map((p) => {
        // On-chain ids are `<txid>-<vout>`; a wallet shows the bare txid, so
        // the short form is cut from that, not from the output number.
        const shown = p.method === "onchain" ? p.id.replace(/-\d+$/, "") : p.id;
        return link(
          `${REMOTE_METHOD_LABEL[p.method] ?? p.method} ${shown.slice(0, 6)}…${shown.slice(-4)}`,
          p.id,
          `${p.id} (${p.status}). Opens the invoice in BTCPay.`,
        );
      })}
    </span>
  );
}

function soldItems(sale: PosSale): string {
  return sale.lines.map((l) => `${Number(l.quantity)}× ${l.description}`).join(", ");
}

export default function JournalPage() {
  const toast = useToast();
  const isMobile = useIsMobile();
  const queryClient = useQueryClient();
  const book = useSaleBooks();
  const tenants = useTenants();
  const [params, setParams] = useSearchParams();
  const [voiding, setVoiding] = useState<PosSale | null>(null);
  const [handing, setHanding] = useState<PosSale | null>(null);
  const [archiving, setArchiving] = useState(false);

  const from = params.get("from") ?? today();
  const to = params.get("to") ?? from;

  function setRange(next: { from?: string; to?: string }) {
    const merged = new URLSearchParams(params);
    merged.set("from", next.from ?? from);
    merged.set("to", next.to ?? to);
    setParams(merged, { replace: true });
  }

  const { data: journal, isLoading } = useQuery<PosJournal>({
    queryKey: ["pos-journal", from, to],
    queryFn: () => api.get("/pos/journal", { params: { from, to } }).then((r) => r.data),
  });

  const { data: sales = [] } = useQuery<PosSale[]>({
    queryKey: ["pos-sales", from, to],
    queryFn: () => api.get("/pos/sales", { params: { from, to, limit: 200 } }).then((r) => r.data),
  });

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ["pos-journal"] });
    queryClient.invalidateQueries({ queryKey: ["pos-sales"] });
  }

  async function openReceipt(sale: PosSale) {
    try {
      await fetchBlob(`/pos/sales/${sale.id}/receipt`, { open: true });
    } catch {
      toast("Could not open the receipt.", "error");
    }
  }

  const saleActions = (sale: PosSale) => (
    <>
      <Button size="sm" onClick={() => setHanding(sale)}>QR</Button>
      <Button size="sm" onClick={() => openReceipt(sale)}>Receipt</Button>
      <PrintPdfButton
        url={`/pos/sales/${sale.id}/receipt`}
        label=""
        title="Print the receipt"
        onPrinted={() => void book(sale, "printed")}
      />
      {!sale.voided_at && (
        <Button size="sm" variant="danger-ghost" onClick={() => setVoiding(sale)}>Void</Button>
      )}
    </>
  );

  // Built here, not read from Content-Disposition: that header is not exposed to
  // JS cross-origin unless the server opts in, so in dev (Vite on :5173, API on
  // :8000) it arrives as undefined and every file would be called "download".
  // The server sets the same name for anyone calling the endpoint directly, and
  // every other download in this app builds its name client-side for this reason.
  function download(blob: Blob, name: string) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }

  function periodName(kind: string, extension: string): string {
    const company = tenants.find((t) => t.id === journal?.tenant_id)?.name ?? "pos";
    const period = from === to ? from : `${from}_${to}`;
    return `pos-${kind}-${company}-${period}.${extension}`;
  }

  async function exportCsv() {
    try {
      const res = await api.get("/pos/journal/export", {
        params: { from, to },
        responseType: "blob",
      });
      download(new Blob([res.data], { type: "text/csv" }), periodName("day-end", "csv"));
    } catch {
      toast("Could not export the day end.", "error");
    }
  }

  /** Every receipt of the period as PDFs in a ZIP. The CSV next to it is the
   *  analysable form; this is the evidential one. */
  async function exportArchive() {
    setArchiving(true);
    try {
      const res = await api.get("/pos/journal/archive", {
        params: { from, to },
        responseType: "blob",
      });
      download(new Blob([res.data], { type: "application/zip" }), periodName("receipts", "zip"));
    } catch (err: any) {
      // The refusal above 500 receipts is a real message worth passing through —
      // it tells the user to narrow the range instead of leaving them guessing.
      // responseType "blob" means even the error body arrives as one, so it has
      // to be read back into text before it can be shown.
      let detail = "Could not build the receipt archive.";
      try {
        const parsed = JSON.parse(await (err?.response?.data as Blob).text());
        if (parsed?.detail) detail = parsed.detail;
      } catch {
        /* not a JSON error body — keep the generic message */
      }
      toast(detail, "error");
    } finally {
      setArchiving(false);
    }
  }

  const preset = from === to && from === today() ? "today" : "custom";
  const nothingToExport =
    !journal ||
    journal.sale_count +
      journal.voided_count +
      journal.payment_failed_count +
      journal.payment_pending_count +
      journal.undecided_count +
      journal.internal_count ===
      0;
  // Bitcoin sales outside the takings, said next to the voids but not added to
  // them: "why is the drawer short" and "did that guest ever pay" are different
  // questions (POS-BTC-1).
  const outsideTakings = journal
    ? [
        "Not counted above",
        journal.internal_count > 0 && `${journal.internal_count} internal or test`,
        journal.payment_pending_count > 0 && `${journal.payment_pending_count} Bitcoin confirming`,
        journal.payment_failed_count > 0 && `${journal.payment_failed_count} Bitcoin not paid`,
      ]
        .filter(Boolean)
        .join(" · ")
    : "";

  return (
    <PosShell
      actions={
        <>
          <Button onClick={exportCsv} disabled={!journal || nothingToExport}>
            Export CSV
          </Button>
          <Button onClick={exportArchive} disabled={!journal || nothingToExport || archiving}>
            {archiving ? "Building…" : "Export receipts (ZIP)"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {/* `data-chrome`: period switch plus two date fields, all of them
            narrowing the journal — controls, not content (MOB-1). */}
        <div data-chrome="filters" className="flex items-end gap-3 flex-wrap">
          {/* MOB-1, Zug 2: all three controls go behind one tap below `md`. The
              journal is read far more often than it is re-ranged — the default
              is today, which is the answer most of the time — so the period
              switch has no claim on the phone row either.

              `activeCount` is 1 exactly when the range is NOT the default
              single day, since that is the state a closed sheet could otherwise
              hide: a total for last month looking like a total for today. */}
          <FilterSheet title="Period" activeCount={preset === "custom" ? 1 : 0}>
            <Segmented
              size="sm"
              ariaLabel="Period"
              value={preset}
              onChange={(v) => {
                if (v === "today") setRange({ from: today(), to: today() });
              }}
              options={[
                { value: "today", label: "Today" },
                { value: "custom", label: "Range" },
              ]}
            />
            <label className="flex items-center gap-2 text-xs text-gray-500">
              From
              <Input dense type="date" value={from} onChange={(e) => setRange({ from: e.target.value })} />
            </label>
            <label className="flex items-center gap-2 text-xs text-gray-500">
              To
              <Input dense type="date" value={to} onChange={(e) => setRange({ to: e.target.value })} />
            </label>
          </FilterSheet>
        </div>

        {isLoading || !journal ? (
          <p className="text-sm text-gray-400 py-8 text-center">Loading…</p>
        ) : (
          <>
            <Card as="section">
              <CardBody className="grid grid-cols-2 lg:grid-cols-4 gap-4">
                <Stat
                  label="Takings"
                  value={formatMoney(journal.total_gross, journal.currency)}
                  size="xs"
                  title={formatMoney(journal.total_gross, journal.currency)}
                  hint={
                    // GS-BTC: categories are summed at shelf price, so the
                    // discount is named here — otherwise they do not add up.
                    Number(journal.total_discount) > 0
                      ? `${journal.sale_count} sale${journal.sale_count === 1 ? "" : "s"}, after ${formatMoney(journal.total_discount, journal.currency)} Bitcoin discount`
                      : `${journal.sale_count} sale${journal.sale_count === 1 ? "" : "s"}`
                  }
                />
                <Stat
                  label="Excl. VAT"
                  value={formatMoney(journal.total_net, journal.currency)}
                  size="xs"
                  title={formatMoney(journal.total_net, journal.currency)}
                />
                <Stat
                  label="VAT"
                  value={formatMoney(journal.total_vat, journal.currency)}
                  size="xs"
                  title={formatMoney(journal.total_vat, journal.currency)}
                  hint={Number(journal.total_vat) === 0 ? "Not VAT-registered" : undefined}
                />
                <Stat
                  label="Voided"
                  value={journal.voided_count}
                  size="xs"
                  hint={outsideTakings}
                />
              </CardBody>
            </Card>

            {journal.undecided_count > 0 && (
              <p className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
                {journal.undecided_count} paid sale{journal.undecided_count === 1 ? "" : "s"},{" "}
                {formatMoney(journal.undecided_total, journal.currency)}, not in the takings above: no receipt
                was printed or opened. Say below whether {journal.undecided_count === 1 ? "it was" : "they were"} real.
              </p>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-start">
              <GroupTable title="Payment method" rows={journal.by_payment_method} currency={journal.currency} />
              <GroupTable title="Category" rows={journal.by_category} showQuantity currency={journal.currency} />
              <GroupTable title="Seller" rows={journal.by_seller} currency={journal.currency} />
              {journal.by_day.length > 1 && <GroupTable title="Day" rows={journal.by_day} currency={journal.currency} />}
            </div>

            <Card as="section">
              <CardHeader title="Sales" subtitle={`${sales.length} receipt${sales.length === 1 ? "" : "s"}`} />
              <CardBody className="p-0">
                {sales.length === 0 ? (
                  <EmptyState title="Nothing sold in this period" />
                ) : isMobile ? (
                  <ul className="divide-y divide-border">
                    {sales.map((sale) => (
                      <li key={sale.id} className="px-4 py-2.5">
                        <div className="flex items-baseline gap-3">
                          <p className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5 text-base text-gray-900">
                            {sale.receipt_number}
                            <SaleStateBadges sale={sale} />
                          </p>
                          <span className="whitespace-nowrap font-medium tabular-nums text-gray-900">
                            {formatMoney(sale.total_amount, sale.currency)}
                          </span>
                        </div>
                        <p className="text-sm text-gray-500">
                          {[formatTime(sale.sold_at), sale.payment_label, sale.seller_name].filter(Boolean).join(" · ")}
                        </p>
                        <p className="text-sm text-gray-500">{soldItems(sale)}</p>
                        <div className="text-xs text-gray-500">
                          <SaleBooks sale={sale} lead="In the books:" />
                          <p>Guest copy: <DeliveryLine delivery={sale.delivery} /></p>
                          <BitcoinPaymentLinks sale={sale} />
                        </div>
                        <div className="mt-2 flex flex-wrap gap-2">{saleActions(sale)}</div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <TableWrap>
                    <thead>
                      <tr>
                        <Th>Receipt</Th>
                        <Th>Time</Th>
                        <Th>In the books</Th>
                        <Th>Items</Th>
                        <Th>Paid by</Th>
                        <Th>Seller</Th>
                        {/* Not "Delivered": the system knows the receipt was made
                            available and whether somebody opened it. A guest who
                            ignores the QR leaves no trace, and the column must
                            not pretend otherwise. */}
                        <Th>Guest copy</Th>
                        <Th className="text-right">Total</Th>
                        <Th />
                      </tr>
                    </thead>
                    <tbody>
                      {sales.map((sale) => (
                        <tr key={sale.id}>
                          <Td className="whitespace-nowrap">
                            <span className="flex items-center gap-1.5">
                              <span className="text-gray-900">{sale.receipt_number}</span>
                              <SaleStateBadges sale={sale} />
                            </span>
                          </Td>
                          <Td className="whitespace-nowrap text-gray-500">
                            {formatTime(sale.sold_at)}
                          </Td>
                          <Td className="text-xs">
                            <SaleBooks sale={sale} />
                          </Td>
                          <Td className="min-w-48 text-gray-500">{soldItems(sale)}</Td>
                          <Td className="text-gray-500">
                            {sale.payment_label}
                            <BitcoinPaymentLinks sale={sale} />
                          </Td>
                          <Td className="text-gray-500">{sale.seller_name ?? "—"}</Td>
                          <Td className="min-w-40 text-xs">
                            <DeliveryLine delivery={sale.delivery} />
                          </Td>
                          <Td
                            className="text-right tabular-nums whitespace-nowrap"
                            title={formatMoney(sale.total_amount, sale.currency)}
                          >
                            {formatMoney(sale.total_amount, sale.currency)}
                          </Td>
                          <Td className="text-right whitespace-nowrap">
                            <span className="inline-flex gap-1.5">{saleActions(sale)}</span>
                          </Td>
                        </tr>
                      ))}
                    </tbody>
                  </TableWrap>
                )}
              </CardBody>
            </Card>
          </>
        )}
      </div>

      {voiding && (
        <VoidDialog sale={voiding} onClose={() => setVoiding(null)} onVoided={refresh} />
      )}

      {handing && (
        <HandoverDialog
          sale={handing}
          onClose={() => setHanding(null)}
          // The row behind the dialog has to catch up: issuing a link, and
          // sharing it, both change the delivery column it shows.
          onChanged={refresh}
        />
      )}
    </PosShell>
  );
}
