import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PaymentSummary } from "@/lib/types";
import { formatMoney, formatDate } from "@/lib/invoiceFormat";
import { useToast } from "@/components/Toast";
import { todayLocal } from "@/components/finance/paymentDate";
import { Button, Card, CardBody, CardHeader, EmptyState, Field, Input } from "@/components/ui";

// Payments on an invoice, both directions (Session 15, D80).
//
// The shape follows the operator’s constraint that the common case must not get
// slower: "paying in full" stays ONE click on the page header ("Mark as paid"),
// and this card is where the exceptions live — a deposit, a second instalment,
// a correction. So the form starts closed and prefilled with the remainder,
// which is the amount that is right whenever it is opened at all.

export default function PaymentsCard({
  kind,
  documentId,
  canRecord,
  currency,
  depositAmount,
  defaultPaidOn,
}: {
  kind: "invoice" | "incoming-invoice";
  documentId: number;
  /** False on a draft: the backend refuses money against one, so the form
   *  should not be offered in the first place. */
  canRecord: boolean;
  currency: string;
  /** The deposit the invoice asks for, if any. Offered as its own button so
   *  paying it does not mean copying the figure out of the page above — which
   *  is exactly how "78 635,78" once became 7 863 578.00. */
  depositAmount?: string | null;
  /** What "Paid on" should start at, `yyyy-mm-dd`. Today when the caller does
   *  not say. It says for an expense; `paymentDate.ts` holds the reasoning and
   *  the measured case. */
  defaultPaidOn?: string | null;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const base = kind === "invoice" ? "invoices" : "incoming-invoices";
  const queryKey = [base, documentId, "payments"];

  const { data, isLoading } = useQuery<PaymentSummary>({
    queryKey,
    queryFn: () => api.get(`/${base}/${documentId}/payments`).then((r) => r.data),
  });

  const [open, setOpen] = useState(false);
  const [amount, setAmount] = useState("");
  const startingPaidOn = () => defaultPaidOn || todayLocal(new Date());
  const [paidOn, setPaidOn] = useState(startingPaidOn);
  const [note, setNote] = useState("");
  const [paidBy, setPaidBy] = useState("");
  const [busy, setBusy] = useState(false);

  // Suggestions rather than a maintained list (D121): the vocabulary differs
  // per company and the accounting structure is being rebuilt, so what has been
  // typed before is a truer list than one somebody has to keep true.
  const { data: payers = [] } = useQuery<string[]>({
    queryKey: ["payment-payers"],
    queryFn: () => api.get("/payments/payers").then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey });
    // The document itself carries the derived status and the outstanding
    // amount, and the lists show both — all of it is stale the moment money
    // moves.
    qc.invalidateQueries({ queryKey: [kind === "invoice" ? "invoice" : "incoming-invoice", String(documentId)] });
    qc.invalidateQueries({ queryKey: ["invoices"] });
    qc.invalidateQueries({ queryKey: ["incoming-invoices"] });
    qc.invalidateQueries({ queryKey: ["dashboard-cashflow"] });
    qc.invalidateQueries({ queryKey: ["dashboard-outstanding"] });
    qc.invalidateQueries({ queryKey: ["payment-payers"] });
    // FIN-FILE-1: a payment that settles an incoming invoice queues its filing.
    qc.invalidateQueries({ queryKey: ["accounting-filings"] });
  }

  function startRecording(prefill?: { amount: string; note: string }) {
    setAmount(prefill?.amount ?? data?.amount_outstanding ?? "");
    setPaidOn(startingPaidOn());
    setNote(prefill?.note ?? "");
    // Carried over from the last payment on this document: instalments almost
    // always come from the same account.
    setPaidBy(data?.payments?.[data.payments.length - 1]?.paid_by ?? "");
    setOpen(true);
  }

  async function record() {
    setBusy(true);
    try {
      await api.post(`/${base}/${documentId}/payments`, {
        amount,
        paid_on: paidOn,
        note: note.trim() || null,
        paid_by: paidBy.trim() || null,
      });
      refresh();
      setOpen(false);
      toast("Payment recorded.");
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "The payment could not be recorded.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove(paymentId: number, mirrored: boolean) {
    setBusy(true);
    try {
      await api.delete(`/payments/${paymentId}`);
      refresh();
      toast(mirrored ? "Payment removed on both companies." : "Payment removed.");
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "The payment could not be removed.", "error");
    } finally {
      setBusy(false);
    }
  }

  if (isLoading || !data) return null;

  const settled = data.payment_state === "paid";

  return (
    <Card>
      <CardHeader
        title="Payments"
        subtitle={
          settled
            ? "Settled in full."
            : `${formatMoney(data.amount_outstanding, currency)} of ${formatMoney(data.total_amount, currency)} still outstanding.`
        }
      />
      <CardBody className="space-y-4">
        {data.payments.length > 0 && (
          <ul className="divide-y divide-border">
            {data.payments.map((p) => (
              <li key={p.id} className="flex items-baseline justify-between gap-3 py-2">
                <span className="min-w-0">
                  <span className="text-sm text-gray-800">{formatMoney(p.amount, currency)}</span>
                  <span className="text-xs text-gray-400"> on {formatDate(p.paid_on)}</span>
                  {p.paid_by && (
                    <span className="text-xs text-gray-500"> · paid by {p.paid_by}</span>
                  )}
                  {p.mirrored && (
                    <span
                      className="text-xs text-gray-500"
                      title="This invoice is between our own two companies. The payment is recorded on both sides, and removing it here removes it there too."
                    >
                      {" "}· on both companies
                    </span>
                  )}
                  {p.note && <span className="text-xs text-gray-500 block truncate">{p.note}</span>}
                </span>
                <Button
                  variant="danger-ghost"
                  size="sm"
                  disabled={busy}
                  onClick={() => remove(p.id, p.mirrored)}
                  title="Remove this payment"
                >
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        )}

        {data.payments.length === 0 && (
          <EmptyState
            compact
            title="No payments recorded yet."
            hint={
              canRecord
                ? "Money that has actually moved goes here; the status follows from it (D80)."
                : undefined
            }
          />
        )}

        {canRecord && !settled && !open && (
          <div className="flex flex-wrap gap-2">
            {depositAmount && data.payments.length === 0 && (
              <Button
                size="sm"
                onClick={() =>
                  startRecording({ amount: depositAmount, note: "Deposit" })
                }
              >
                Record the deposit ({formatMoney(depositAmount, currency)})
              </Button>
            )}
            <Button size="sm" onClick={() => startRecording()}>
              Record a part payment…
            </Button>
          </div>
        )}

        {open && (
          <div className="space-y-3 border-t border-border pt-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              {/* type="text", not "number": the amount is usually PASTED off a
                  scanned invoice, and a number input silently mangles "78 635,78"
                  into 7863578. The backend parses the notation instead. */}
              <Field label={`Amount (${currency}) *`} htmlFor="payment-amount"
                     hint="Prefilled with what is still outstanding. 1 234,56 and 1,234.56 both work.">
                <Input id="payment-amount" type="text" inputMode="decimal" value={amount}
                       onChange={(e) => setAmount(e.target.value)} />
              </Field>
              <Field label="Paid on *" htmlFor="payment-date">
                <Input id="payment-date" type="date" value={paidOn}
                       onChange={(e) => setPaidOn(e.target.value)} />
              </Field>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <Field
                label="Paid by"
                htmlFor="payment-paid-by"
                hint="Optional. Who paid, or from which account."
              >
                <Input
                  id="payment-paid-by"
                  list="payment-payer-options"
                  value={paidBy}
                  onChange={(e) => setPaidBy(e.target.value)}
                />
                <datalist id="payment-payer-options">
                  {payers.map((p) => (
                    <option key={p} value={p} />
                  ))}
                </datalist>
              </Field>
              <Field label="Note" htmlFor="payment-note" hint="Optional, e.g. a bank reference.">
                <Input id="payment-note" value={note} onChange={(e) => setNote(e.target.value)} />
              </Field>
            </div>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" size="sm" onClick={() => setOpen(false)} disabled={busy}>
                Cancel
              </Button>
              <Button variant="primary" size="sm" onClick={record}
                      disabled={busy || amount === "" || !paidOn}>
                {busy ? "Saving…" : "Record payment"}
              </Button>
            </div>
          </div>
        )}
      </CardBody>
    </Card>
  );
}
