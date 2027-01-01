import { useEffect } from "react";
import { useParams } from "react-router-dom";
import { formatDate, formatMoney } from "@/lib/invoiceFormat";
import type { PublicPay } from "@/lib/types";
import { Button } from "@/components/ui";
import { PayLoading, PayMissing, PayShell, RunningInvoice, usePayPage } from "@/components/BitcoinPayment";

// The guest's Bitcoin pay page for a stay (GS-BTC) — PUBLIC and
// UNAUTHENTICATED, linked from the booking confirmation or sent by WhatsApp.
//
// Same shape as the receipt page next door: outside the auth layout, bare
// axios, mobile-first, the token is the whole identity. What differs is that
// this page can OPEN an invoice. It never sends an amount: the button posts to
// /pay/{token}/invoice with no body, and the server reads everything from the
// booking. The Bitcoin amount is fixed only when the invoice exists (BTCPay's
// rate of that moment, valid for its 15 minutes); before that the page shows
// rand only, because a BTC figure there would already be stale.
//
// The running invoice (QR, codes, countdown, copy) is shared with the invoice
// pay page since INV-BTC-1: components/BitcoinPayment.tsx.

export default function PublicPayPage() {
  const { token = "" } = useParams();
  const { pay, state, busy, problem, running, openInvoice } = usePayPage<PublicPay>(
    `/pay/${encodeURIComponent(token)}`,
  );

  useEffect(() => {
    document.title = pay ? `Pay with Bitcoin, ${pay.company_name}` : "Pay with Bitcoin";
  }, [pay]);

  if (state === "loading") return <PayLoading />;
  if (state !== "ready" || !pay) {
    return <PayMissing missing={state === "missing"} contact="Just reply to our email and we will help." />;
  }

  const full = formatMoney(pay.open_amount, pay.currency);
  const btc = formatMoney(pay.bitcoin_amount, pay.currency);

  return (
    <PayShell>
      <header className="text-center space-y-0.5">
        <p className="text-xs text-gray-400">{pay.company_name}</p>
        <h1 className="text-base font-semibold text-gray-900">{pay.unit_name}</h1>
        <p className="text-xs text-gray-500">
          {formatDate(pay.check_in)} to {formatDate(pay.check_out)}
        </p>
        {/* Durchspiel 2026-10-09: whose booking this is, so someone paying for
            a group knows it is theirs. Contact details never appear here. */}
        {pay.guest_name && (
          <p className="text-sm text-gray-700">Booking for {pay.guest_name}</p>
        )}
      </header>

      {pay.stage === "paid" && (
        <div className="rounded-xl border border-green-200 bg-green-50 p-4 text-center space-y-1">
          <p className="text-base font-semibold text-green-700">Paid, thank you</p>
          <p className="text-sm text-green-700">
            {formatMoney(pay.paid_amount, pay.currency)} of your stay is settled with Bitcoin.
          </p>
        </div>
      )}

      {pay.stage === "nothing_due" && (
        <p className="text-sm text-gray-700 text-center py-4">There is nothing to pay on this booking.</p>
      )}

      {pay.stage === "open" && (
        <>
          <div className="border-t border-border pt-3 space-y-2">
            <div className="flex justify-between gap-3 text-sm">
              <span className="text-gray-500">By card or EFT</span>
              <span className="whitespace-nowrap text-gray-700 tabular-nums">{full}</span>
            </div>
            <div className="flex flex-wrap justify-between gap-x-3 items-baseline">
              <span className="text-sm text-gray-900 font-medium">
                With Bitcoin{pay.discount_label ? ` (${pay.discount_label} off)` : ""}
              </span>
              <span className="ml-auto whitespace-nowrap text-xl font-semibold text-gray-900 tabular-nums">{btc}</span>
            </div>
            {Number(pay.paid_amount) > 0 && (
              <p className="text-xs text-gray-400">
                {formatMoney(pay.paid_amount, pay.currency)} already paid with Bitcoin.
              </p>
            )}
          </div>
          {pay.available ? (
            <Button variant="primary" className="w-full" onClick={() => void openInvoice()} disabled={busy}>
              {busy ? "Creating invoice…" : `Pay ${btc} with Bitcoin`}
            </Button>
          ) : (
            <p className="text-sm text-amber-600 text-center">
              Bitcoin payment is not available right now. Please try again later or reply to our email.
            </p>
          )}
          <p className="text-xs text-gray-400 text-center">
            {pay.lightning
              ? "Lightning for this amount. The rate is fixed when you tap the button, for 15 minutes."
              : "On-chain only for this amount. The rate is fixed when you tap the button, for 15 minutes."}
            {" "}This link works until {formatDate(pay.valid_until)}.
          </p>
        </>
      )}

      {running && pay.invoice && (
        <RunningInvoice
          invoice={pay.invoice}
          confirming={pay.stage === "confirming"}
          amountLabel={btc}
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
