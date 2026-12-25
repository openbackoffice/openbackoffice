import { useEffect } from "react";
import { useParams } from "react-router-dom";
import { formatDate, formatMoney } from "@/lib/invoiceFormat";
import type { PublicInvoicePay } from "@/lib/types";
import { Button } from "@/components/ui";
import { PayLoading, PayMissing, PayShell, RunningInvoice, usePayPage } from "@/components/BitcoinPayment";

// The customer's Bitcoin pay page for an outgoing invoice (INV-BTC-1) — PUBLIC
// and UNAUTHENTICATED, opened from the link or QR under the bank details on the
// invoice PDF. The twin of the stay page (PublicPayPage): it never sends an
// amount, the server asks BTCPay for what is outstanding on the invoice, and the
// rate is fixed only when the customer taps the button.
//
// No discount here (the operator, 2026-10-23: the invoice amount), so there is one
// amount, not a card price next to a Bitcoin price.

export default function PublicInvoicePayPage() {
  const { token = "" } = useParams();
  const { pay, state, busy, problem, running, openInvoice } = usePayPage<PublicInvoicePay>(
    `/pay/invoice/${encodeURIComponent(token)}`,
  );

  useEffect(() => {
    document.title = pay ? `Pay invoice ${pay.invoice_number}, ${pay.company_name}` : "Pay with Bitcoin";
  }, [pay]);

  if (state === "loading") return <PayLoading />;
  if (state !== "ready" || !pay) {
    return <PayMissing missing={state === "missing"} contact="Please contact us and we will help." />;
  }

  const open = formatMoney(pay.open_amount, pay.currency);
  const partlyPaid = Number(pay.paid_amount) > 0 && Number(pay.open_amount) > 0;

  return (
    <PayShell>
      <header className="text-center space-y-0.5">
        <p className="text-xs text-gray-400">{pay.company_name}</p>
        <h1 className="text-base font-semibold text-gray-900">Invoice {pay.invoice_number}</h1>
        <p className="text-xs text-gray-500">
          Issued {formatDate(pay.issue_date)}, due {formatDate(pay.due_date)}
        </p>
        {pay.recipient_name && <p className="text-sm text-gray-700">For {pay.recipient_name}</p>}
      </header>

      {pay.stage === "paid" && (
        <div className="rounded-xl border border-green-200 bg-green-50 p-4 text-center space-y-1">
          <p className="text-base font-semibold text-green-700">Paid, thank you</p>
          <p className="text-sm text-green-700">
            This invoice over {formatMoney(pay.total_amount, pay.currency)} is settled.
          </p>
        </div>
      )}

      {pay.stage === "nothing_due" && (
        <p className="text-sm text-gray-700 text-center py-4">There is nothing to pay on this invoice.</p>
      )}

      {pay.stage === "open" && (
        <>
          <div className="border-t border-border pt-3 space-y-2">
            {partlyPaid && (
              <>
                <div className="flex justify-between gap-3 text-sm">
                  <span className="text-gray-500">Invoice total</span>
                  <span className="text-gray-700 tabular-nums">{formatMoney(pay.total_amount, pay.currency)}</span>
                </div>
                <div className="flex justify-between gap-3 text-sm">
                  <span className="text-gray-500">Already paid</span>
                  <span className="text-gray-700 tabular-nums">{formatMoney(pay.paid_amount, pay.currency)}</span>
                </div>
              </>
            )}
            <div className="flex justify-between gap-3 items-baseline">
              <span className="text-sm text-gray-900 font-medium">Amount due</span>
              <span className="text-xl font-semibold text-gray-900 tabular-nums">{open}</span>
            </div>
          </div>
          {pay.available ? (
            <Button variant="primary" className="w-full" onClick={() => void openInvoice()} disabled={busy}>
              {busy ? "Creating invoice…" : `Pay ${open} with Bitcoin`}
            </Button>
          ) : (
            <p className="text-sm text-amber-600 text-center">
              Bitcoin payment is not available right now. Please try again later, or pay by bank transfer
              with the details on the invoice.
            </p>
          )}
          <p className="text-xs text-gray-400 text-center">
            {pay.lightning
              ? "Lightning for this amount. The rate is fixed when you tap the button, for 15 minutes."
              : "On-chain only for this amount. The rate is fixed when you tap the button, for 15 minutes."}
          </p>
        </>
      )}

      {running && pay.invoice && (
        <RunningInvoice
          invoice={pay.invoice}
          confirming={pay.stage === "confirming"}
          amountLabel={open}
          busy={busy}
          onNewInvoice={() => void openInvoice()}
        />
      )}

      {problem && (
        <p className="text-sm text-amber-600 text-center" role="status">{problem}</p>
      )}
    </PayShell>
  );
}
