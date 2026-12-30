import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, BookingBitcoin, BookingPayStage } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Badge, Button, TOUCH_TARGET } from "@/components/ui";
import { formatDate, formatMoney } from "@/lib/invoiceFormat";
import { formatDateTime } from "@/lib/staffFormat";

/** Bitcoin for this stay (GS-BTC).
 *
 *  What the team needs at a glance: what is still open, what it costs in
 *  Bitcoin, the guest's link to copy into WhatsApp, and whether anything was
 *  paid. The manual mail "Bitcoin payment link" carries the same link; this
 *  card is for the chat, and for checking at the door (the link stops working
 *  after its days, Settings → Instance, and never later than the arrival day,
 *  the operator: "beim Check-in persönlich sicherstellen").
 *  NightsBridge does not learn about a Bitcoin payment: whoever sees "Paid"
 *  here marks the payment as received there, like an EFT.
 *
 *  Folded by default (GS-2, the operator: "wird nicht oft verwendet"), and open on
 *  its own while something is happening: an invoice running or confirming, a
 *  payment in, or a flagged one that needs a hand in BTCPay. */
const STAGE: Record<BookingPayStage, { label: string; tone: "neutral" | "success" | "warning" | "info" }> = {
  open: { label: "Open", tone: "warning" },
  awaiting_payment: { label: "Invoice running", tone: "info" },
  confirming: { label: "Payment seen, confirming", tone: "info" },
  paid: { label: "Paid with Bitcoin", tone: "success" },
  nothing_due: { label: "Nothing open", tone: "neutral" },
};

const FLAG_TEXT: Record<string, string> = {
  paid_after_expiry: "paid after the invoice expired",
  partial_payment: "only part arrived, refund it in BTCPay",
  overpaid: "more than asked arrived",
  marked_in_btcpay: "status set by hand in BTCPay",
};

export default function BitcoinPaymentCard({ booking }: { booking: Booking }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  // null = the person has not touched the toggle; the card then follows the stage.
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const key = ["booking-bitcoin", booking.id];
  const { data } = useQuery<BookingBitcoin>({
    queryKey: key,
    queryFn: () => api.get(`/bookings/${booking.id}/bitcoin`).then((r) => r.data),
  });

  if (!data) return null;

  async function makeLink(renew: boolean) {
    setBusy(true);
    try {
      const res = await api.post(`/bookings/${booking.id}/bitcoin/link`, { renew });
      qc.setQueryData(key, res.data);
      if (renew) toast("New link made. The old one no longer works.");
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not make the link.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      toast("Link copied. Paste it into WhatsApp or the platform chat.");
    } catch {
      toast("Could not copy. Select the link and copy it by hand.", "error");
    }
  }

  const stage = STAGE[data.stage];
  const money = (v: string) => formatMoney(v, data.currency);
  const open = userOpen ?? bitcoinCardOpensItself(data);

  return (
    <div className="space-y-3">
      <h2 className="pt-4 border-t border-border">
        <button
          type="button"
          onClick={() => setUserOpen(!open)}
          aria-expanded={open}
          className={`w-full flex items-center gap-2 text-left rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 ${TOUCH_TARGET}`}
        >
          <span aria-hidden="true" className="text-xs text-gray-500 w-3">{open ? <Icon name="down" inline /> : <Icon name="next" inline />}</span>
          <span className="text-xs font-medium text-gray-500 uppercase tracking-wider">Bitcoin payment</span>
          {!open && (
            <span className="ml-auto text-xs text-gray-400">
              {stage.label}
              {Number(data.open_amount) > 0 && data.booking_value != null && <> · {money(data.bitcoin_amount)} with Bitcoin</>}
            </span>
          )}
        </button>
      </h2>

      {open && (
        <>

        <div className="flex items-center gap-2 flex-wrap">
          <Badge tone={stage.tone}>{stage.label}</Badge>
          {data.discount_label && <Badge>{data.discount_label} off</Badge>}
          {!data.lightning && Number(data.open_amount) > 0 && <Badge>On-chain only</Badge>}
        </div>

        {data.booking_value == null ? (
          <p className="text-xs text-gray-400">
            Enter the booking value first. The Bitcoin link asks for what is still open.
          </p>
        ) : (
          <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm max-w-sm">
            <dt className="text-gray-500">Open by card or EFT</dt>
            <dd className="text-gray-900 tabular-nums text-right">{money(data.open_amount)}</dd>
            <dt className="text-gray-500">With Bitcoin</dt>
            <dd className="text-gray-900 tabular-nums text-right font-medium">{money(data.bitcoin_amount)}</dd>
            {Number(data.paid_amount) > 0 && (
              <>
                <dt className="text-gray-500">Paid with Bitcoin</dt>
                <dd className="text-gray-900 tabular-nums text-right">{money(data.paid_amount)}</dd>
              </>
            )}
          </dl>
        )}

        {data.problem && (
          <p className="text-xs text-amber-700">{data.problem}</p>
        )}

        {data.link_usable ? (
          data.link_url ? (
            <div className="space-y-1.5">
              <div className="flex items-center gap-2 min-w-0">
                <a
                  href={data.link_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={data.link_url}
                  className="text-sm text-accent-600 hover:underline truncate min-w-0 flex-1"
                >
                  {data.link_url.replace(/^https?:\/\//, "")}
                </a>
                <Button size="sm" variant="ghost" onClick={() => copy(data.link_url ?? "")}>Copy</Button>
              </div>
              <p className="text-xs text-gray-400">
                Works until {formatDate(data.link_valid_until)}. The guest mail
                "Bitcoin payment link" under Guest communication carries the same link.{" "}
                {/* Durchspiel 2026-10-09: "macht er den alten Link ungültig?" Yes —
                    so the button says it instead of leaving it to be guessed. */}
                <button
                  type="button"
                  className="text-accent-600 hover:underline"
                  onClick={() => void makeLink(true)}
                  disabled={busy}
                >
                  New link (the old one stops working)
                </button>
              </p>
            </div>
          ) : data.link_expired ? (
            // GS-2: the days ran out before arrival and nothing came in. The
            // ERP cancels nothing by itself; the bell said it, a person decides.
            <div className="space-y-2">
              <p className="text-sm text-amber-700">
                The link expired on {formatDate(data.link_valid_until)}, unpaid. Cancel the booking to
                free the calendar, or make a new link if the guest still wants to pay.
              </p>
              <Button size="sm" onClick={() => void makeLink(true)} disabled={busy}>
                {busy ? "Making link…" : "New link"}
              </Button>
            </div>
          ) : (
            data.booking_value != null && (
              <Button size="sm" onClick={() => void makeLink(false)} disabled={busy}>
                {busy ? "Making link…" : "Make Bitcoin link"}
              </Button>
            )
          )
        ) : (
          <p className="text-xs text-gray-400">
            The link only works for a confirmed stay, at the latest up to the arrival day.
          </p>
        )}

        {data.payments.length > 0 && (
          <ul className="space-y-1 text-xs text-gray-500">
            {data.payments.map((p) => (
              <li key={p.id}>
                {formatDateTime(p.created_at)} · {money(p.amount)} for {money(p.list_amount)} ·{" "}
                {p.status === "settled" ? "settled" : p.status === "failed" ? "not paid" : "waiting"}
                {p.flag && <> · {FLAG_TEXT[p.flag] ?? p.flag}</>}
                {p.invoice_url && (
                  <>
                    {" "}·{" "}
                    <a href={p.invoice_url} target="_blank" rel="noopener noreferrer" className="text-accent-600 hover:underline">
                      BTCPay <Icon name="external" inline />
                    </a>
                  </>
                )}
              </li>
            ))}
          </ul>
        )}
        {data.stage === "paid" && (
          <p className="text-xs text-gray-400">
            Mark the payment as received in NightsBridge too, so it sends no reminder.
          </p>
        )}
        </>
      )}
    </div>
  );
}

/** Open without a click while something is going on that the team must see. */
export function bitcoinCardOpensItself(
  data: Pick<BookingBitcoin, "stage" | "payments" | "link_expired">,
): boolean {
  if (data.stage === "awaiting_payment" || data.stage === "confirming" || data.stage === "paid") return true;
  if (data.link_expired && data.stage === "open") return true;
  return data.payments.some((p) => p.status === "settled" || Boolean(p.flag));
}
