import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatMoney } from "@/lib/invoiceFormat";
import { appLocale } from "@/lib/regional";
import type { PosPaymentStage, PosSale, PosSalePayment } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Badge, Button, Segmented } from "@/components/ui";
import { useBoltCard } from "@/components/pos/useBoltCard";

// The payment screen of a Bitcoin sale (POS-BTC-1).
//
// The guest scans ONE code. It is BIP21 with a `lightning=` parameter, so an
// on-chain wallet reads the address and a Lightning wallet the invoice; the
// two single-method codes exist only for the odd wallet that chokes on the
// combined one.
//
// This screen never decides that anything was paid. It polls
// GET /pos/sales/{id}/payment every two seconds, and that endpoint asks BTCPay
// itself. Everything the guest sees — the countdown included — comes from the
// server, because the Bitcoinize device is a de-Googled Android whose clock
// nobody sets.
//
// D3 (the operator): the till waits for the payment by default. Once BTCPay has SEEN
// an on-chain payment a person may decide not to wait any longer — a guest who
// cannot, or a bottle of wine at night with nobody queueing — and that decision
// is recorded. The sale still counts in the day-end only once BTCPay settles it.

const POLL_MS = 2000;

/** Stages in which the money can still move: keep asking. */
const OPEN_STAGES: PosPaymentStage[] = [
  "awaiting_payment",
  "partially_paid",
  "confirming",
  "late_payment_confirming",
];

type QrMode = "unified" | "lightning" | "onchain";

function countdown(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function formatSats(sats: number): string {
  // The installation's locale (NI-2 b2), never a literal: a hardcoded "en-ZA"
  // is the bot's answer written into every other installation.
  return `${sats.toLocaleString(appLocale())} sats`;
}

/** Why the sale did not go through, in words for the counter. */
const ENDED: Partial<Record<PosPaymentStage, { title: string; hint: string }>> = {
  expired: {
    title: "Invoice expired",
    hint: "Nothing was paid in time. The receipt number is voided; ring it up again or take cash.",
  },
  cancelled: {
    title: "Payment cancelled",
    hint: "The receipt is voided. If the guest pays the old code anyway, the sale comes back by itself and is marked for you.",
  },
  invalid: {
    title: "Payment invalid",
    hint: "BTCPay did not confirm the payment in time. The receipt is voided.",
  },
  not_started: {
    title: "Bitcoin could not be started",
    hint: "The receipt is voided. Take cash instead.",
  },
};

export function BitcoinPayment({
  sale,
  onSettled,
  onBackToBasket,
  onNewSale,
}: {
  sale: PosSale;
  /** Paid, or handed over to confirm later — show the receipt. */
  onSettled: (sale: PosSale) => void;
  /** The sale ended without money: put the basket back to try again. */
  onBackToBasket: () => void;
  onNewSale: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<QrMode>("unified");
  const [busy, setBusy] = useState<"cancel" | "release" | null>(null);

  const { data: payment } = useQuery<PosSalePayment>({
    queryKey: ["pos-sale-payment", sale.id],
    queryFn: () => api.get(`/pos/sales/${sale.id}/payment`).then((r) => r.data),
    refetchInterval: (query) => {
      const stage = query.state.data?.stage;
      return !stage || OPEN_STAGES.includes(stage) ? POLL_MS : false;
    },
    // The global staleTime is 60 s; a payment screen that shows a minute-old
    // status is the one place that must never happen.
    staleTime: 0,
    refetchIntervalInBackground: true,
  });

  // Local countdown between polls, re-anchored on every answer.
  const [anchor, setAnchor] = useState<{ at: number; left: number } | null>(null);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (payment?.seconds_left != null) setAnchor({ at: Date.now(), left: payment.seconds_left });
  }, [payment?.seconds_left, payment?.last_checked_at]);
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const secondsLeft = anchor ? Math.max(0, anchor.left - Math.floor((now - anchor.at) / 1000)) : null;

  const stage = payment?.stage ?? "awaiting_payment";

  // Paid, or released by a person: fetch the sale as the receipt screen needs it.
  useEffect(() => {
    if (!payment) return;
    if (payment.payment_status === "settled" || payment.released_at) {
      queryClient.invalidateQueries({ queryKey: ["pos-journal"] });
      queryClient.invalidateQueries({ queryKey: ["pos-sales"] });
      api.get(`/pos/sales/${sale.id}`).then((r) => onSettled(r.data));
    } else if (payment.payment_status === "failed") {
      queryClient.invalidateQueries({ queryKey: ["pos-journal"] });
      queryClient.invalidateQueries({ queryKey: ["pos-sales"] });
    }
    // onSettled is a fresh closure every render; keyed on the facts that matter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [payment?.payment_status, payment?.released_at, sale.id]);

  // BTC-GAP: an invoice now offers exactly ONE method, so the three tabs below
  // promised codes that do not exist. Without an address, "On-chain" fell
  // through to the unified URI and would have shown the guest a Lightning QR
  // under an on-chain label. The choice appears only when both codes are real;
  // with one method, `payment_uri` already IS that method's own URI.
  const bothCodes = Boolean(payment?.bolt11) && Boolean(payment?.onchain_address);

  const qrValue = useMemo(() => {
    if (!payment) return null;
    if (!bothCodes) return payment.payment_uri;
    if (mode === "lightning" && payment.bolt11) return `lightning:${payment.bolt11}`;
    if (mode === "onchain" && payment.onchain_address) {
      // The unified URI minus its lightning parameter is exactly the plain
      // BIP21 BTCPay itself would show for on-chain.
      return payment.payment_uri?.replace(/[?&]lightning=[^&]*/i, "") ?? `bitcoin:${payment.onchain_address}`;
    }
    return payment.payment_uri;
  }, [payment, mode, bothCodes]);

  // Bolt Card (POS-BTC-2): listening beside the QR whenever the server says a
  // card may pay this sale. The tap goes to the backend, which calls the
  // card's issuer; the money then arrives through BTCPay like a scan.
  const [card, setCard] = useState<{ busy: boolean; message: string | null }>({ busy: false, message: null });
  const cardBusy = useRef(false);
  async function payWithCard(link: string) {
    if (cardBusy.current) return; // a card held a moment too long reads twice
    cardBusy.current = true;
    setCard({ busy: true, message: null });
    try {
      const res = await api.post<PosSalePayment>(`/pos/sales/${sale.id}/payment/boltcard`, { link });
      queryClient.setQueryData(["pos-sale-payment", sale.id], res.data);
      setCard({ busy: false, message: null });
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      setCard({
        busy: false,
        message: typeof detail === "string" ? detail : "The card could not pay. Try again or use the QR code.",
      });
    } finally {
      cardBusy.current = false;
    }
  }
  const reader = useBoltCard(
    payment?.card_ready === true,
    (link) => void payWithCard(link),
    () => setCard({ busy: false, message: "That card has no Lightning payment on it. Use the QR code." }),
  );

  async function act(kind: "cancel" | "release") {
    setBusy(kind);
    try {
      const res = await api.post<PosSalePayment>(`/pos/sales/${sale.id}/payment/${kind}`);
      // The action answers with the fresh state — straight into the cache the
      // poll reads, so the screen moves now rather than two seconds later.
      queryClient.setQueryData(["pos-sale-payment", sale.id], res.data);
    } catch (err: any) {
      toast(err?.response?.data?.detail ?? "That did not work. Try again.", "error");
    } finally {
      setBusy(null);
    }
  }

  const ended = ENDED[stage];
  const amount = formatMoney(sale.total_amount, sale.currency);

  if (ended && payment?.payment_status === "failed") {
    return (
      <Screen label={`${ended.title}, ${sale.receipt_number}`}>
        <Heading title={ended.title} receipt={sale.receipt_number} />
        <p className="text-sm text-gray-700">{ended.hint}</p>
        {payment.flag === "partial_payment" && (
          <p className="text-sm text-amber-600">
            Part of the amount did arrive. Refund it to the guest in BTCPay.
          </p>
        )}
        <div className="flex gap-2 flex-wrap justify-center">
          <Button variant="primary" onClick={onBackToBasket}>Back to basket</Button>
          <Button onClick={onNewSale}>New sale</Button>
        </div>
      </Screen>
    );
  }

  const confirming = stage === "confirming" || stage === "late_payment_confirming";

  return (
    <Screen label={`Bitcoin payment, ${sale.receipt_number}`}>
        <Heading title={confirming ? "Payment seen" : "Scan to pay"} receipt={sale.receipt_number} />
        <div className="text-center">
          <p className="text-3xl font-semibold text-gray-900 tabular-nums">{amount}</p>
          {payment?.amount_sats != null && (
            <p className="text-sm text-gray-500 tabular-nums">{formatSats(payment.amount_sats)}</p>
          )}
          {Number(sale.discount_amount) > 0 && (
            <p className="text-xs text-gray-500">
              {Number(sale.discount_percent)} % Bitcoin discount included ({formatMoney(sale.discount_amount, sale.currency)})
            </p>
          )}
        </div>

        {confirming ? (
          <div className="rounded-xl border border-border bg-card-raised p-4 space-y-2 text-center">
            <Badge tone="info">Confirming</Badge>
            <p className="text-sm text-gray-700">
              The payment is on its way and waits for a block. This can take a few minutes.
            </p>
            <p className="text-xs text-gray-400">
              It counts in the day-end once it is confirmed.
            </p>
          </div>
        ) : (
          <>
            {/* A fixed white tile, like the receipt QR: a camera wants dark
                modules on a light field, and the quiet zone is part of the
                spec. Capped by the screen's HEIGHT as well as its width: on
                the 6-inch Bitcoinize (360×720) the code, the countdown and
                Cancel must all be visible without scrolling. */}
            <div
              className="mx-auto w-full rounded-xl bg-white p-2"
              style={{ maxWidth: "min(20rem, 50vh)" }}
            >
              {qrValue ? (
                <QRCodeSVG
                  value={qrValue}
                  size={256}
                  level="M"
                  marginSize={4}
                  style={{ width: "100%", height: "auto", display: "block" }}
                  aria-label="Bitcoin payment code"
                />
              ) : (
                <div className="aspect-square flex items-center justify-center text-sm text-gray-500">
                  Creating invoice…
                </div>
              )}
            </div>
            {bothCodes && (
              <div className="flex justify-center">
                <Segmented
                  size="sm"
                  ariaLabel="Payment code"
                  value={mode}
                  onChange={(v) => setMode(v as QrMode)}
                  options={[
                    { value: "unified", label: "Any wallet" },
                    { value: "lightning", label: "Lightning" },
                    { value: "onchain", label: "On-chain" },
                  ]}
                />
              </div>
            )}
            <div className="flex items-center justify-center gap-2 text-sm">
              {stage === "partially_paid" ? (
                <Badge tone="warning">Partly paid, waiting for the rest</Badge>
              ) : (
                <Badge tone="neutral">Waiting for payment</Badge>
              )}
              {secondsLeft != null && (
                <span
                  className={`tabular-nums ${secondsLeft <= 60 ? "text-amber-600" : "text-gray-500"}`}
                  aria-label="Time left to pay"
                >
                  {secondsLeft > 0 ? countdown(secondsLeft) : "Expiring…"}
                </span>
              )}
            </div>
            <CardLine
              ready={payment?.card_ready === true}
              note={payment?.card_note ?? null}
              reader={reader}
              busy={card.busy}
              message={card.message}
            />
          </>
        )}

        {payment?.last_error && (
          <p className="text-xs text-amber-600 text-center" role="status">
            BTCPay is not answering right now. Still checking.
          </p>
        )}

        <div className="flex gap-2 flex-wrap justify-center">
          {confirming && payment?.can_release && (
            <Button onClick={() => act("release")} disabled={busy !== null}>
              {busy === "release" ? "Handing over…" : "Hand over, confirm later"}
            </Button>
          )}
          {!confirming && (
            <Button onClick={() => act("cancel")} disabled={busy !== null || !payment?.can_cancel}>
              {busy === "cancel" ? "Cancelling…" : "Cancel"}
            </Button>
          )}
        </div>
    </Screen>
  );
}

/** The whole screen, above the app's header and navigation.
 *
 *  Full-screen on purpose (the session brief says "Vollbild-Zahlansicht", and
 *  the first measurement showed why): inside the page, header, sub-navigation
 *  and company picker took half of a 6-inch screen and pushed the QR below
 *  the fold. A dialog role, because that is what it is — the rest of the app
 *  is not reachable until the payment has an outcome — and because the audit
 *  recognises an overlay by it. `!m-0` for the space-y trap the Modal
 *  primitive documents: a margin moves a `fixed inset-0` element. */
function Screen({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={label}
      className="fixed inset-0 z-50 overflow-y-auto bg-surface !m-0"
    >
      <div className="min-h-full max-w-md mx-auto px-4 py-4 flex flex-col justify-center gap-3">
        {children}
      </div>
    </div>
  );
}

/** The Bolt Card line under the QR. Says nothing on a browser without Web NFC
 *  and nothing while a card cannot pay, except the one fact the counter needs
 *  (the total is above the card limit). The reader sits behind the printer on
 *  the Bitcoinize (its own NFC test app says "top or bottom of the print
 *  compartment"), hence the wording. */
function CardLine({
  ready,
  note,
  reader,
  busy,
  message,
}: {
  ready: boolean;
  note: string | null;
  reader: ReturnType<typeof useBoltCard>;
  busy: boolean;
  message: string | null;
}) {
  if (reader.state === "unsupported") return null;
  if (!ready) {
    return note ? <p className="text-xs text-gray-500 text-center">{note}</p> : null;
  }
  return (
    <div className="text-center space-y-1.5" role="status">
      {busy ? (
        <Badge tone="info">Charging the card…</Badge>
      ) : reader.state === "listening" ? (
        <p className="text-sm text-gray-700">Or hold a Bolt Card or ring to the printer.</p>
      ) : reader.state === "blocked" ? (
        <p className="text-xs text-amber-600">
          The card reader is off. Switch on NFC on this device, or use the QR code.
        </p>
      ) : (
        // First use on this device: the browser asks once whether the till
        // may use NFC, and it only asks after a tap.
        <Button size="sm" onClick={() => void reader.start()}>
          Turn on the card reader
        </Button>
      )}
      {message && !busy && <p className="text-xs text-amber-600">{message}</p>}
    </div>
  );
}

function Heading({ title, receipt }: { title: string; receipt: string }) {
  return (
    <div className="text-center">
      <h2 className="text-lg font-semibold text-gray-900">{title}</h2>
      <p className="text-xs text-gray-400">{receipt}</p>
    </div>
  );
}
