import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import { formatDateTime, parseApi } from "@/lib/datetime";
import type { PublicReceipt } from "@/lib/types";
import { appLocale, businessTimeZone } from "@/lib/regional";

// The guest's copy of a till receipt (Session 16-B) — PUBLIC and
// UNAUTHENTICATED. Reached by scanning the QR on the till screen, or from a link
// a member of staff forwarded via WhatsApp or AirDrop.
//
// Outside the auth layout, bare axios, mobile-first — the same shape as the 4f
// magic-link page and the 4b kiosk. There is no user here: the token in the URL
// is the whole identity, and it grants nothing but this one receipt.
//
// Deliberately plain. Whoever opens this is standing at a bar holding a phone,
// and they want a number and a list, in that order.

const pub = axios.create({ baseURL: "/api/v1" });

function money(amount: string, currency: string): string {
  const value = Number(amount);
  if (Number.isNaN(value)) return amount;
  return `${currency} ${value.toLocaleString(appLocale(), {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function qty(value: string): string {
  const n = Number(value);
  return Number.isNaN(n) ? value : String(n);
}

/** The page title is not cosmetic here. It is what the phone's own share sheet
 *  puts on a forwarded link, and what a WhatsApp preview falls back to — the
 *  difference between "OpenBackoffice" and "Receipt RCP_F20260729-004".
 *
 *  A per-receipt og: tag cannot be done properly from a single-page app: link
 *  crawlers do not run JavaScript, so they only ever see the static index.html.
 *  Setting them live still helps the in-app previews that read the rendered DOM,
 *  which is exactly the path staff use, so it is worth the few lines. */
function useReceiptTitle(receipt: PublicReceipt | null) {
  useEffect(() => {
    if (!receipt) return;
    const title = `Receipt ${receipt.receipt_number} — ${receipt.company.name}`;
    const previous = document.title;
    document.title = title;
    const meta: HTMLMetaElement[] = [];
    const set = (property: string, content: string) => {
      const el = document.createElement("meta");
      el.setAttribute("property", property);
      el.setAttribute("content", content);
      document.head.appendChild(el);
      meta.push(el);
    };
    set("og:title", title);
    set("og:description", `${money(receipt.total_amount, receipt.currency)} · ${parseApi(receipt.sold_at).toLocaleDateString(appLocale(), { timeZone: businessTimeZone() })}`);
    return () => {
      document.title = previous;
      meta.forEach((el) => el.remove());
    };
  }, [receipt]);
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-bg flex items-start sm:items-center justify-center p-4 sm:p-6">
      <div className="bg-card rounded-2xl border border-border w-full max-w-sm p-5 sm:p-6 space-y-4">
        {children}
      </div>
    </div>
  );
}

export default function PublicReceiptPage() {
  const { token = "" } = useParams();
  const [receipt, setReceipt] = useState<PublicReceipt | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "missing" | "error">("loading");
  const requested = useRef("");

  useEffect(() => {
    // A ref guard, and DELIBERATELY no cancel-on-cleanup flag beside it.
    //
    // Fetching here STAMPS A RETRIEVAL, so the request must happen exactly once
    // per token — React re-runs effects in development StrictMode, and without
    // the guard a single scan is recorded as two opens. A production build does
    // not double-invoke, but a delivery record that is only accurate in some
    // builds is not a record worth keeping.
    //
    // The usual `let cancelled = false` partner would break it, and this cost a
    // hang before it was understood: StrictMode runs effect → cleanup → effect.
    // The cleanup cancels the FIRST request, and the second pass returns early
    // at the guard — so nothing ever sets state and the page waits forever on
    // "Loading". Only one of the two mechanisms can own "run once"; here it is
    // the ref, because it is the one that also protects the server-side count.
    // Resolving after unmount is a no-op in React 18, so nothing is leaked.
    if (requested.current === token) return;
    requested.current = token;

    pub
      .get<PublicReceipt>(`/receipts/${encodeURIComponent(token)}`)
      .then((res) => {
        setReceipt(res.data);
        setState("ready");
      })
      .catch((err) => {
        // 404 covers everything the server will not distinguish — unknown token,
        // deleted sale, missing company. There is nothing here to enumerate, so
        // the page says the same thing the server does.
        setState(err?.response?.status === 404 ? "missing" : "error");
      });
  }, [token]);

  useReceiptTitle(receipt);

  if (state === "loading") {
    return (
      <Shell>
        <p className="text-sm text-gray-400 text-center py-8">Loading your receipt…</p>
      </Shell>
    );
  }

  if (state !== "ready" || !receipt) {
    return (
      <Shell>
        <div className="text-center space-y-3 py-6">
          <div className="text-4xl">🧾</div>
          <h1 className="text-lg font-semibold text-gray-900">
            {state === "missing" ? "This receipt is not available" : "Something went wrong"}
          </h1>
          <p className="text-sm text-gray-500">
            {state === "missing"
              ? "The link may be mistyped. Ask at the counter and they can send it again."
              : "Please try again in a moment."}
          </p>
        </div>
      </Shell>
    );
  }

  const hasVat = Number(receipt.vat_amount) > 0;

  return (
    <Shell>
      <header className="text-center space-y-0.5">
        <h1 className="text-base font-semibold text-gray-900">{receipt.company.name}</h1>
        {receipt.company.address && (
          <p className="text-xs text-gray-500">{receipt.company.address}</p>
        )}
        {receipt.company.registration_no && (
          <p className="text-xs text-gray-400">Reg. {receipt.company.registration_no}</p>
        )}
        {/* Only rendered when the company is actually VAT-registered. tenant B is
            not, and an empty VAT line on a receipt invites a question nobody
            wants to answer twice. */}
        {receipt.company.vat_number && (
          <p className="text-xs text-gray-400">VAT {receipt.company.vat_number}</p>
        )}
      </header>

      {/* The danger surface from the design system (bg-50 / text-700 /
          border-200), not a hand-picked red: this is the same pairing the Badge
          primitive uses, so it clears AA in both themes without being
          re-measured here. */}
      {receipt.voided && (
        <div className="bg-red-50 border border-red-200 rounded-lg py-2 text-center">
          <p className="text-sm font-semibold text-red-700">VOID</p>
          {receipt.void_reason && (
            <p className="text-xs text-red-700">{receipt.void_reason}</p>
          )}
        </div>
      )}

      <dl className="text-xs space-y-1 border-t border-border pt-3">
        <div className="flex justify-between gap-3">
          <dt className="text-gray-400">Receipt</dt>
          <dd className="text-gray-900 font-medium">{receipt.receipt_number}</dd>
        </div>
        <div className="flex justify-between gap-3">
          <dt className="text-gray-400">Date</dt>
          <dd className="text-gray-500">
            {/* Business time, exactly what the printed slip says — the guest
                comparing the two must not find two different clocks. */}
            {formatDateTime(receipt.sold_at)}
          </dd>
        </div>
        {receipt.seller_name && (
          <div className="flex justify-between gap-3">
            <dt className="text-gray-400">Served by</dt>
            <dd className="text-gray-500">{receipt.seller_name}</dd>
          </div>
        )}
      </dl>

      <div className="border-t border-border pt-3 space-y-2">
        {receipt.lines.map((line, index) => (
          <div key={index} className="flex justify-between gap-3 text-sm">
            <span className="text-gray-700 min-w-0">
              <span className="tabular-nums text-gray-400">{qty(line.quantity)}× </span>
              {line.description}
            </span>
            <span className="text-gray-900 tabular-nums shrink-0">
              {money(line.line_total, receipt.currency)}
            </span>
          </div>
        ))}
      </div>

      <div className="border-t border-border pt-3 space-y-1">
        {/* GS-BTC: lines are shelf prices; the Bitcoin discount comes off before
            the total, exactly as on the printed slip. */}
        {Number(receipt.discount_amount) > 0 && (
          <div className="flex justify-between gap-3 text-xs">
            <span className="text-gray-400">Bitcoin discount {receipt.discount_label}</span>
            <span className="text-gray-500 tabular-nums">
              -{money(receipt.discount_amount, receipt.currency)}
            </span>
          </div>
        )}
        {hasVat && (
          <>
            <div className="flex justify-between gap-3 text-xs">
              <span className="text-gray-400">Subtotal</span>
              <span className="text-gray-500 tabular-nums">
                {money(receipt.subtotal_amount, receipt.currency)}
              </span>
            </div>
            <div className="flex justify-between gap-3 text-xs">
              <span className="text-gray-400">VAT {receipt.vat_rate_label}</span>
              <span className="text-gray-500 tabular-nums">
                {money(receipt.vat_amount, receipt.currency)}
              </span>
            </div>
          </>
        )}
        <div className="flex justify-between gap-3 items-baseline">
          <span className="text-sm text-gray-700">Total</span>
          <span className="text-xl font-semibold text-gray-900 tabular-nums">
            {money(receipt.total_amount, receipt.currency)}
          </span>
        </div>
        <div className="flex justify-between gap-3 text-xs">
          <span className="text-gray-400">Paid by</span>
          <span className="text-gray-500">{receipt.payment_label}</span>
        </div>
      </div>

      {receipt.note && (
        <p className="text-xs text-gray-500 border-t border-border pt-3">{receipt.note}</p>
      )}

      {/* A real file, not a print dialog: this is what the phone's share sheet
          hands to AirDrop, and what survives being saved for a warranty claim.
          A plain <a download> rather than a fetch — on a guest's phone that goes
          straight to the OS downloader instead of into our JavaScript. */}
      <a
        href={`/api/v1/receipts/${encodeURIComponent(token)}/pdf`}
        className="block w-full text-center h-9 leading-9 rounded-lg bg-accent-fill text-accent-fg text-sm font-medium"
      >
        Download PDF
      </a>

      {hasVat && (
        <p className="text-xs text-gray-400 text-center">Prices include VAT.</p>
      )}
    </Shell>
  );
}
