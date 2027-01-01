import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import type { Invoice, IncomingInvoice, Person, Company } from "@/lib/types";
import { formatMoney, formatDate } from "@/lib/invoiceFormat";
import { useOpenInvoicePdf } from "@/components/finance/useOpenInvoicePdf";
import { InvoiceStatusBadge, IncomingStatusBadge } from "@/components/finance/StatusBadge";
import { Button, Card, CardBody, CardHeader, EmptyState, Eyebrow, ScrollArea } from "@/components/ui";
import { FieldGrid, type FieldSpec } from "@/components/DetailPrimitives";

// Shared Financial Info section for person + company detail pages.
// Shows the first line-item description per invoice (Test-Protokoll 2026-07-10,
// row 10: "Wäre schön, wenn es noch die item-description dabei hätte").

/** One invoice row. Both directions render the same shape — a title with its
 *  status, an amount on the right, the first description underneath — so the
 *  two lists read as one ledger rather than as two different widgets. */
function InvoiceRow({
  to,
  title,
  status,
  amount,
  description,
  extraCount,
  action,
}: {
  to: string;
  title: string;
  status: React.ReactNode;
  amount: string;
  description?: string;
  extraCount: number;
  action?: React.ReactNode;
}) {
  return (
    <Link
      to={to}
      className="block w-full text-sm py-1.5 px-2 bg-card-raised rounded-lg hover:bg-gray-100 transition-colors"
    >
      {/* The number is never shortened: what does not fit beside it wraps. */}
      <span className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="flex max-w-full items-center gap-2">
          <span className="text-gray-900 font-medium truncate">{title}</span>
          {status}
        </span>
        <span className="ml-auto flex items-center gap-2 flex-shrink-0">
          <span className="text-gray-700 tabular-nums">{amount}</span>
          {action}
        </span>
      </span>
      {description && (
        <span className="block text-xs text-gray-400 truncate mt-0.5">
          {description}
          {extraCount > 0 ? ` (+${extraCount} more)` : ""}
        </span>
      )}
    </Link>
  );
}

/** One outgoing invoice, in either the sent list or the drafts fold. */
function OutgoingInvoiceRow({ inv }: { inv: Invoice }) {
  const openPdf = useOpenInvoicePdf();
  return (
    <InvoiceRow
      to={`/finance/invoices/${inv.id}`}
      title={inv.invoice_number}
      status={<InvoiceStatusBadge status={inv.status} className="flex-shrink-0" />}
      amount={formatMoney(inv.total_amount, inv.currency)}
      description={inv.line_items[0]?.description}
      extraCount={inv.line_items.length - 1}
      action={
        <Button
          size="sm"
          variant="ghost"
          title="View PDF"
          onClick={(e) => {
            e.preventDefault();
            openPdf(inv.id);
          }}
        >
          PDF
        </Button>
      }
    />
  );
}

/** Bank details for a contact (FB2).
 *
 * Read-only here: editing happens in the Details card's edit mode (one edit
 * surface per record, so someone changing an address and a bank does not have
 * to click Save twice for their own reason). Hidden entirely when nothing is
 * on file — the empty case is served by an "Add" hint in the Details card,
 * not by a card of eight dashes.
 */
function BankDetails({ contact }: { contact: Person | Company }) {
  const fields: FieldSpec[] = [
    { label: "Bank", value: contact.bank_name },
    { label: "Account holder", value: contact.bank_account_holder },
    { label: "Account number", value: contact.bank_account_number },
    { label: "Branch code", value: contact.bank_branch_code },
    { label: "SWIFT / BIC", value: contact.bank_swift_bic },
  ];
  if (!fields.some((f) => f.value)) return null;
  return (
    <div className="space-y-1.5">
      <Eyebrow>Bank details</Eyebrow>
      {/* FB3 — partly-filled bank details are the norm (a local account has no
          SWIFT), and this is the one card where knowing what is MISSING is
          operationally useful: a payment fails on an absent branch code. The
          gaps get one line, not five rows. */}
      <div className="bg-card-raised rounded-lg px-3 py-3">
        <FieldGrid fields={fields} />
      </div>
    </div>
  );
}

export default function FinancialSection({
  apiBase,
  targetId,
  contact,
}: {
  apiBase: "persons" | "companies";
  targetId: number;
  contact: Person | Company | null;
}) {
  const { data: invoices = [], isLoading } = useQuery<Invoice[]>({
    queryKey: [`${apiBase}-invoices`, targetId],
    queryFn: () => api.get(`/${apiBase}/${targetId}/invoices`).then((r) => r.data),
  });
  const { data: incoming = [], isLoading: incomingLoading } = useQuery<IncomingInvoice[]>({
    queryKey: [`${apiBase}-incoming-invoices`, targetId],
    queryFn: () => api.get(`/${apiBase}/${targetId}/incoming-invoices`).then((r) => r.data),
  });

  // FB5: a recurring run parks up to a year of future drafts on this contact,
  // and they buried what actually happened — the list said "Invoices sent · 6"
  // over four drafts. Realized invoices (newest first, straight from the API
  // order) are the default; drafts collapse behind one line, the same shape
  // cancelled bookings got in FB3. OUTGOING only: an incoming draft is a
  // supplier bill waiting for approval — the most actionable row there is —
  // while an outgoing draft is scheduled future work (FB1, same word, opposite
  // meaning).
  const [showDrafts, setShowDrafts] = useState(false);
  const sentInvoices = invoices.filter((inv) => inv.status !== "draft");
  const draftInvoices = invoices.filter((inv) => inv.status === "draft");

  const loading = isLoading || incomingLoading;
  const hasBank = Boolean(
    contact?.bank_name || contact?.bank_account_number || contact?.bank_account_holder,
  );
  const empty = !loading && !hasBank && invoices.length === 0 && incoming.length === 0;

  return (
    <Card>
      <CardHeader title="Financial info" />
      <CardBody className="space-y-4">
        {contact && <BankDetails contact={contact} />}
        {loading && <p className="text-sm text-gray-400">Loading…</p>}
        {empty && (
          <EmptyState
            compact
            title="Nothing on file yet."
            hint="Bank details go in the Details card (Edit); invoices land here as soon as one lists this contact."
          />
        )}

        {invoices.length > 0 && (
          <div className="space-y-1.5">
            {sentInvoices.length > 0 && (
              <>
                <Eyebrow>Invoices sent · {sentInvoices.length}</Eyebrow>
                <ScrollArea max="md" className="space-y-1 -mr-1 pr-1">
                  {/* Row click opens the invoice detail (same logic as the Finance
                      module); the PDF stays reachable via its own small action
                      (Test-Protokoll 2026-07-13, item 10). */}
                  {sentInvoices.map((inv) => (
                    <OutgoingInvoiceRow key={inv.id} inv={inv} />
                  ))}
                </ScrollArea>
              </>
            )}
            {draftInvoices.length > 0 && (
              <div className="space-y-1">
                <button
                  type="button"
                  onClick={() => setShowDrafts((v) => !v)}
                  className="max-md:min-h-[44px] text-left text-xs text-gray-400 hover:text-gray-600 transition-colors"
                  aria-expanded={showDrafts}
                >
                  {showDrafts ? "Hide" : "Show"} {draftInvoices.length} scheduled draft
                  {draftInvoices.length === 1 ? "" : "s"} (recurring, not sent yet)
                </button>
                {showDrafts && (
                  <ScrollArea max="md" className="space-y-1 -mr-1 pr-1">
                    {draftInvoices.map((inv) => (
                      <OutgoingInvoiceRow key={inv.id} inv={inv} />
                    ))}
                  </ScrollArea>
                )}
              </div>
            )}
          </div>
        )}

        {incoming.length > 0 && (
          <div className="space-y-1.5">
            <Eyebrow>Invoices received · {incoming.length}</Eyebrow>
            <ScrollArea max="md" className="space-y-1 -mr-1 pr-1">
              {incoming.map((inv) => (
                <InvoiceRow
                  key={inv.id}
                  to={`/finance/incoming/${inv.id}`}
                  title={formatDate(inv.issue_date)}
                  status={<IncomingStatusBadge status={inv.status} className="flex-shrink-0" />}
                  amount={formatMoney(inv.amount, inv.currency)}
                  description={inv.line_items[0]?.description}
                  extraCount={inv.line_items.length - 1}
                />
              ))}
            </ScrollArea>
          </div>
        )}
      </CardBody>
    </Card>
  );
}
