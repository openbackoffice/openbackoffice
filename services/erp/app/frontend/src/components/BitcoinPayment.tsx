import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import axios from "axios";
import { QRCodeSVG } from "qrcode.react";
import { appLocale } from "@/lib/regional";
import type { PublicPayInvoice } from "@/lib/types";
import { Badge, Button, Segmented } from "@/components/ui";

// The parts the two public Bitcoin pay pages share: the stay page (GS-BTC,
// /pay/:token) and the invoice page (INV-BTC-1, /pay/invoice/:token). Both are
// PUBLIC and UNAUTHENTICATED, read their state from the server and never send
// an amount; only what they show around the payment differs.

const pub = axios.create({ baseURL: "/api/v1" });

type QrMode = "unified" | "lightning" | "onchain";

interface PayStateLike {
  stage: string;
  invoice: PublicPayInvoice | null;
}

function countdown(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function detailOf(err: unknown): string | null {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : null;
}

export function PayShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-bg flex items-start sm:items-center justify-center p-4 sm:p-6">
      <div className="bg-card rounded-2xl border border-border w-full max-w-sm p-5 sm:p-6 space-y-4">
        {children}
      </div>
    </div>
  );
}

/** Load the page once, poll while an invoice runs, open one on request. */
export function usePayPage<T extends PayStateLike>(path: string) {
  const [pay, setPay] = useState<T | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "missing" | "error">("loading");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const requested = useRef("");

  useEffect(() => {
    // One load per path (StrictMode runs effects twice in development).
    if (requested.current === path) return;
    requested.current = path;
    pub
      .get<T>(path)
      .then((res) => {
        setPay(res.data);
        setState("ready");
      })
      .catch((err) => setState(err?.response?.status === 404 ? "missing" : "error"));
  }, [path]);

  const running = pay?.stage === "awaiting_payment" || pay?.stage === "confirming";

  // Poll while an invoice runs: the server asks BTCPay, the page only shows.
  const poll = useCallback(async () => {
    try {
      const res = await pub.get<T>(`${path}/status`);
      setPay(res.data);
    } catch (err) {
      if ((err as { response?: { status?: number } })?.response?.status === 404) setState("missing");
    }
  }, [path]);

  useEffect(() => {
    if (!running) return;
    const id = window.setInterval(() => void poll(), 3000);
    return () => window.clearInterval(id);
  }, [running, poll]);

  const openInvoice = useCallback(async () => {
    setBusy(true);
    setProblem(null);
    try {
      const res = await pub.post<T>(`${path}/invoice`);
      setPay(res.data);
    } catch (err) {
      if ((err as { response?: { status?: number } })?.response?.status === 404) setState("missing");
      else setProblem(detailOf(err) ?? "That did not work. Please try again in a moment.");
    } finally {
      setBusy(false);
    }
  }, [path]);

  return { pay, state, busy, problem, running, openInvoice };
}

export function PayLoading() {
  return (
    <PayShell>
      <p className="text-sm text-gray-400 text-center py-8">Loading…</p>
    </PayShell>
  );
}

export function PayMissing({ missing, contact }: { missing: boolean; contact: string }) {
  return (
    <PayShell>
      <div className="text-center space-y-3 py-6">
        <h1 className="text-lg font-semibold text-gray-900">
          {missing ? "This payment link is not available" : "Something went wrong"}
        </h1>
        <p className="text-sm text-gray-500">
          {missing ? `It may have expired, or a newer link was sent to you. ${contact}` : "Please try again in a moment."}
        </p>
      </div>
    </PayShell>
  );
}

/** The running BTCPay invoice: amount, QR, the three codes, countdown, copy. */
export function RunningInvoice({
  invoice,
  confirming,
  amountLabel,
  busy,
  onNewInvoice,
}: {
  invoice: PublicPayInvoice;
  confirming: boolean;
  amountLabel: string;
  busy: boolean;
  onNewInvoice: () => void;
}) {
  // BTC-GAP: an invoice offers exactly ONE method now, so `invoice.lightning`
  // no longer implies an address beside it. "unified" is right for either one
  // on its own, because `payment_uri` then IS that method's own URI.
  const [mode, setMode] = useState<QrMode>("unified");
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  // When the browser refuses the clipboard (no permission, an in-app browser),
  // the text is shown selected instead, so a long press still copies it. A
  // button that silently does nothing was what the first version had.
  const [manual, setManual] = useState<string | null>(null);

  // A new invoice starts on the code that fits it.
  useEffect(() => {
    setMode("unified");
    setManual(null);
  }, [invoice.payment_uri, invoice.lightning]);

  // Countdown from the server's seconds, re-anchored on every poll.
  useEffect(() => {
    const start = invoice.seconds_left;
    if (start == null) {
      setSecondsLeft(null);
      return;
    }
    const began = Date.now();
    setSecondsLeft(start);
    const id = window.setInterval(() => {
      setSecondsLeft(Math.max(0, start - Math.floor((Date.now() - began) / 1000)));
    }, 1000);
    return () => window.clearInterval(id);
  }, [invoice.seconds_left, invoice.payment_uri]);

  // Both codes really there, which is what the tabs below promise.
  const bothCodes = Boolean(invoice.bolt11) && Boolean(invoice.onchain_address);

  const qrValue = useMemo(() => {
    if (!bothCodes) return invoice.payment_uri;
    if (mode === "lightning" && invoice.bolt11) return `lightning:${invoice.bolt11}`;
    if (mode === "onchain" && invoice.onchain_address) {
      return invoice.payment_uri?.replace(/[?&]lightning=[^&]*/i, "") ?? `bitcoin:${invoice.onchain_address}`;
    }
    return invoice.payment_uri;
  }, [invoice, mode, bothCodes]);

  async function copy(label: string, value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setManual(null);
      setCopied(label);
      window.setTimeout(() => setCopied(null), 2000);
    } catch {
      setCopied(null);
      setManual(value);
    }
  }

  const expired = !confirming && secondsLeft === 0;

  return (
    <>
      <div className="text-center">
        <p className="text-3xl font-semibold text-gray-900 tabular-nums">{amountLabel}</p>
        {invoice.amount_sats != null && (
          <p className="text-sm text-gray-500 tabular-nums">
            {invoice.amount_sats.toLocaleString(appLocale())} sats
          </p>
        )}
      </div>

      {confirming ? (
        <div className="rounded-xl border border-border bg-card-raised p-4 space-y-2 text-center">
          <Badge tone="info">Payment seen</Badge>
          <p className="text-sm text-gray-700">
            Your payment is on its way and waits for a block. You can close this page; it counts once confirmed.
          </p>
        </div>
      ) : expired ? (
        <div className="space-y-3 text-center">
          <p className="text-sm text-gray-700">
            This invoice has expired. If you already paid, it will still be counted. Otherwise create a new one at the current rate.
          </p>
          <Button variant="primary" className="w-full" onClick={onNewInvoice} disabled={busy}>
            {busy ? "Creating invoice…" : "New invoice"}
          </Button>
        </div>
      ) : (
        <>
          {/* Fixed white tile like the till: a camera wants dark modules on
              a light field. Tapping it opens the wallet on this phone. */}
          <a
            href={qrValue ?? undefined}
            className="block mx-auto w-full rounded-xl bg-white p-2"
            style={{ maxWidth: "min(18rem, 50vh)" }}
            aria-label="Open in your wallet"
          >
            {qrValue && (
              <QRCodeSVG
                value={qrValue}
                size={256}
                level="M"
                marginSize={4}
                style={{ width: "100%", height: "auto", display: "block" }}
                aria-label="Bitcoin payment code"
              />
            )}
          </a>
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
            <Badge tone="neutral">Waiting for payment</Badge>
            {secondsLeft != null && (
              <span
                className={`tabular-nums ${secondsLeft <= 60 ? "text-amber-600" : "text-gray-500"}`}
                aria-label="Time left to pay"
              >
                {countdown(secondsLeft)}
              </span>
            )}
          </div>
          {/* INV-BTC-1, the operator: someone who opens the page on the phone they pay
              with has nothing to photograph. "Copy payment request" copies
              exactly what the code above holds, amount included, to paste into
              the wallet; the address alone would leave them to type the amount. */}
          <div className="space-y-2">
            {qrValue && (
              <Button variant="primary" className="w-full" onClick={() => void copy("request", qrValue)}>
                {copied === "request" ? "Copied, paste it in your wallet" : "Copy payment request"}
              </Button>
            )}
            <div className="flex flex-wrap justify-center gap-2">
              {invoice.lightning && invoice.bolt11 && (
                <Button size="sm" onClick={() => void copy("lightning", invoice.bolt11 ?? "")}>
                  {copied === "lightning" ? "Copied" : "Copy Lightning invoice"}
                </Button>
              )}
              {invoice.onchain_address && (
                <Button size="sm" onClick={() => void copy("address", invoice.onchain_address ?? "")}>
                  {copied === "address" ? "Copied" : "Copy address"}
                </Button>
              )}
            </div>
            {manual && (
              <div className="space-y-1">
                <p className="text-xs text-gray-500">
                  This browser did not allow copying. Press and hold the text below to copy it.
                </p>
                <textarea
                  readOnly
                  value={manual}
                  rows={3}
                  aria-label="Payment request to copy"
                  className="w-full rounded-lg border border-border bg-card-raised p-2 text-xs text-gray-700 break-all"
                  ref={(el) => el?.select()}
                  onFocus={(e) => e.currentTarget.select()}
                />
              </div>
            )}
          </div>
        </>
      )}
    </>
  );
}
