import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { AccountingFiling, AccountingFilingState, PaymentSummary } from "@/lib/types";
import { useToast } from "@/components/Toast";
import {
  Badge, Button, Card, CardBody, CardHeader, FilePicker, TOUCH_TARGET,
} from "@/components/ui";

// Where this document went in the accountants' OneDrive folders (FIN-FILE-1).
//
// Filing itself happens without anyone pressing anything: on send for an
// outgoing invoice, on "fully paid" for an incoming one. The box carries the
// job out within a minute, so a fresh row reads "Queued" and the card polls
// until it does not. What a person can do here is the exception: retry a
// failed job, or hand over a file the ERP does not have.

const KIND_LABEL: Record<AccountingFiling["kind"], string> = {
  sales_invoice: "Invoice (Debtors)",
  purchase_invoice: "Invoice (Creditors)",
  purchase_receipt: "Receipt / slip",
  bank_statement: "Bank statement",
  proof_of_payment: "Proof of payment",
  // Never shown by this card, which only ever lists a document's own filings
  // and the sheet has no document. Here because the map has to be total, and
  // being total is what made the compiler point at the missing one.
  expense_sheet: "Expense sheet",
  profit_loss_sheet: "Profit and loss sheet",
  rental_payments_sheet: "Rental payments sheet",
  inbox_done: "Inbox, done",
};

const STATUS_TONE = { queued: "info", filed: "success", failed: "danger" } as const;
const STATUS_LABEL = { queued: "Queued", filed: "Filed", failed: "Failed" } as const;

/** "onedrive:Project OpenBackoffice/tenant A/Accounting/2026/10_October/…"
 *  → "tenant A/Accounting/2026/10_October/…": the remote name and the
 *  shared top folder are the same on every row and say nothing. The top
 *  folder is dropped by position, not by name: the name belongs to the
 *  installation (test_instance_neutrality). */
function shortPath(target: string): string {
  const path = target.replace(/^[^:]+:/, "");
  const parts = path.split("/");
  // Keep at least company/Accounting/…; only a path that deep has a top to drop.
  return parts.length > 4 ? parts.slice(1).join("/") : path;
}

/** The folder of a target, and its file name, said separately.
 *
 *  Both are needed in the "move it" sentence, because a corrected date
 *  changes both: the month folder, and the date written into a name this
 *  system generated (EXP-1c). Split rather than printing the whole path,
 *  which at 375px wrapped over seven lines and buried the two parts that
 *  actually differ from the line directly above. */
function folderOf(target: string): string {
  return shortPath(target).split("/").slice(0, -1).join("/");
}

function nameOf(target: string): string {
  return target.split("/").pop() ?? target;
}

export function filingQueryKey(kind: "invoice" | "incoming", documentId: number) {
  return ["accounting-filings", kind, documentId];
}

/** Upload one file for an incoming invoice. Shared with the "Mark as paid"
 *  header, which hands over the files chosen next to the button. */
export async function uploadFiling(
  incomingInvoiceId: number,
  file: File,
  opts: { proofOfPayment: boolean; paidOn?: string },
): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  form.append("proof_of_payment", opts.proofOfPayment ? "true" : "false");
  if (opts.paidOn) form.append("paid_on", opts.paidOn);
  await api.post(`/accounting-filings/incoming/${incomingInvoiceId}/upload`, form);
}

export default function OneDriveFilingCard({
  kind,
  documentId,
  paid,
}: {
  kind: "invoice" | "incoming";
  documentId: number;
  /** Incoming only: fully paid, so the invoice itself is due for filing. */
  paid?: boolean;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const queryKey = filingQueryKey(kind, documentId);
  const { data } = useQuery<AccountingFilingState>({
    queryKey,
    queryFn: () => api.get(`/accounting-filings/${kind}/${documentId}`).then((r) => r.data),
    // The box picks a job up within a minute; asking every 15 s while one is
    // waiting turns "Queued" into "Filed" without a reload.
    refetchInterval: (q) =>
      q.state.data?.filings.some((f) => f.status === "queued") ? 15_000 : false,
  });

  // The month a proof of payment belongs to is the month the money moved: the
  // latest payment. Same query key as PaymentsCard, so this is no extra request.
  const { data: payments } = useQuery<PaymentSummary>({
    queryKey: ["incoming-invoices", documentId, "payments"],
    queryFn: () => api.get(`/incoming-invoices/${documentId}/payments`).then((r) => r.data),
    enabled: kind === "incoming",
  });
  const lastPaidOn = payments?.payments.reduce<string | null>(
    (latest, p) => (latest === null || p.paid_on > latest ? p.paid_on : latest),
    null,
  );

  const [invoiceFile, setInvoiceFile] = useState<File | null>(null);
  const [popFile, setPopFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);

  if (!data || !data.enabled) return null;

  const hasInvoiceFiling = data.filings.some(
    (f) => f.kind !== "proof_of_payment" && f.status !== "failed",
  );
  const canUploadInvoice = kind === "incoming" && !hasInvoiceFiling && !data.document_source;

  async function retry(id: number) {
    setBusy(true);
    try {
      await api.post(`/accounting-filings/${id}/retry`);
      qc.invalidateQueries({ queryKey });
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "Could not retry.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function relocate(id: number) {
    setBusy(true);
    try {
      await api.post(`/accounting-filings/${id}/relocate`);
      qc.invalidateQueries({ queryKey });
      toast("Queued for the accounting folder.");
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "Could not move it.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function upload(file: File, proofOfPayment: boolean) {
    setBusy(true);
    try {
      await uploadFiling(documentId, file, {
        proofOfPayment,
        paidOn: lastPaidOn ?? undefined,
      });
      if (proofOfPayment) setPopFile(null);
      else setInvoiceFile(null);
      qc.invalidateQueries({ queryKey });
      toast("Queued for the accounting folder.");
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "The file could not be queued.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader
        title="Accounting folder"
        subtitle={
          data.root_configured
            ? "Filed into the accountants' folder of the document's month."
            : undefined
        }
      />
      <CardBody className="space-y-3">
        {!data.root_configured && (
          <p className="text-sm text-gray-500">
            No accounting folder is set for this company, so nothing is filed.
            Set it in Settings, Company.
          </p>
        )}

        {data.filings.length > 0 && (
          <ul className="divide-y divide-border">
            {data.filings.map((f) => (
              <li key={f.id} className="py-2 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={STATUS_TONE[f.status]}>{STATUS_LABEL[f.status]}</Badge>
                  <span className="text-sm text-gray-700">{KIND_LABEL[f.kind]}</span>
                  {f.status === "failed" && (
                    <Button size="sm" variant="ghost" disabled={busy} onClick={() => retry(f.id)}>
                      Retry
                    </Button>
                  )}
                </div>
                <p className="text-xs text-gray-500 break-all">{shortPath(f.target)}</p>
                {f.error && <p className="text-xs text-red-700">{f.error}</p>}
                {/* Without this line the two screens contradict each other:
                    the Finance header has stopped counting this failure, and
                    here it still looks like news nobody has seen. */}
                {f.dismissed_at && (
                  <p className="text-xs text-gray-500">
                    Left as it is, so it no longer counts as open. Retry puts it back in the
                    queue.
                  </p>
                )}
                {/* EXP-1c: the date on the document was corrected after it was
                    filed, so the file is in the month the old date named. An
                    offered action, not an automatic one: this is the one place
                    where correcting a row here moves a file the accountants
                    may already have booked against, so the sentence says what
                    will happen before anybody presses it. The year's sheet is
                    rebuilt without asking, which is why it is not mentioned. */}
                {f.should_be_at && (
                  <div className="space-y-1 rounded-md border border-amber-200 bg-amber-50 p-2">
                    <p className="text-sm text-amber-700">
                      The date on this document changed, so the filed copy no longer matches
                      it. Filing it again puts it in{" "}
                      <span className="break-all font-medium">{folderOf(f.should_be_at)}</span>{" "}
                      as{" "}
                      <span className="break-all font-medium">{nameOf(f.should_be_at)}</span>
                      . Nothing else in that folder is touched.
                    </p>
                    {/* In a list row, so the thumb gets its 44px below md
                        (MOB-1). The sibling Retry above predates that rule. */}
                    <Button size="sm" variant="secondary" disabled={busy}
                            className={TOUCH_TARGET}
                            onClick={() => relocate(f.id)}>
                      Move it
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}

        {data.root_configured && kind === "incoming" && (
          <div className="space-y-3 border-t border-border pt-3">
            {canUploadInvoice && (
              <div className="space-y-1">
                <p className="text-xs text-gray-500">
                  {paid
                    ? "The ERP has no copy of this invoice. Add it to file it in Creditors."
                    : "No copy of this invoice here yet. Add it now or when you mark it paid."}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <FilePicker
                    file={invoiceFile}
                    onChange={setInvoiceFile}
                    accept="application/pdf,image/*"
                    buttonLabel="Choose invoice…"
                    disabled={busy}
                  />
                  {invoiceFile && (
                    <Button size="sm" variant="primary" disabled={busy}
                            onClick={() => upload(invoiceFile, false)}>
                      File invoice
                    </Button>
                  )}
                </div>
              </div>
            )}
            {paid && (
              <div className="flex flex-wrap items-center gap-2">
                <FilePicker
                  file={popFile}
                  onChange={setPopFile}
                  accept="application/pdf,image/*"
                  buttonLabel="Add proof of payment…"
                  emptyLabel="Optional"
                  disabled={busy}
                />
                {popFile && (
                  <Button size="sm" variant="primary" disabled={busy}
                          onClick={() => upload(popFile, true)}>
                    File proof of payment
                  </Button>
                )}
              </div>
            )}
          </div>
        )}
      </CardBody>
    </Card>
  );
}
