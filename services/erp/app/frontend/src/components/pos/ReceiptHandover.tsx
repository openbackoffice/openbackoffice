import { useEffect, useRef, useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import type { PosReceiptLink, PosSale, PosSaleDelivery } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Button, Eyebrow } from "@/components/ui";

// Handing the receipt to the guest (Session 16-B).
//
// Two routes out of the till, and they solve different halves of the problem:
//
//   1. The GUEST scans the QR on the screen. Nothing to install, nothing to
//      type, and it is the only moment they are still standing there.
//   2. STAFF share it from their own device. This is the one the operator added, and
//      it quietly answers what no web API can: the app never sends anything, it
//      hands the URL to the operating system, whose share sheet does AirDrop and
//      WhatsApp natively. "There is no web API for AirDrop" stays true and stops
//      mattering.
//
// What this component will not claim: that the guest RECEIVED it. Someone who
// ignores the code leaves no trace. The wording below says "opened", never
// "delivered".

/** Does this browser have a share sheet? Safari on iOS and Chrome on Android do;
 *  a desktop browser at the bar generally does not, and then the button simply
 *  is not there rather than failing when pressed. */
function canShare(): boolean {
  return typeof navigator !== "undefined" && typeof navigator.share === "function";
}

function stamp(iso: string | null): string {
  if (!iso) return "";
  return formatDateTime(iso, {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** The three facts, in one honest line. */
export function DeliveryLine({ delivery }: { delivery: PosSaleDelivery }) {
  if (delivery.link_count === 0) {
    return <span className="text-gray-400">Not issued</span>;
  }
  const parts: string[] = [];
  if (delivery.retrieved_count > 0) {
    parts.push(
      `Opened ${delivery.retrieved_count}×, first ${stamp(delivery.first_retrieved_at)}`,
    );
  }
  if (delivery.sent_at) parts.push(`Shared ${stamp(delivery.sent_at)}`);
  if (parts.length === 0) {
    return (
      <span className="text-gray-400" title={`Issued ${stamp(delivery.issued_at)}`}>
        Issued, not opened
      </span>
    );
  }
  return <span className="text-gray-500">{parts.join(" · ")}</span>;
}

export function ReceiptHandover({
  sale,
  onDelivery,
}: {
  sale: PosSale;
  /** Lets the page around this refresh its own row without a round trip. */
  onDelivery?: (delivery: PosSaleDelivery) => void;
}) {
  const toast = useToast();
  const [link, setLink] = useState<PosReceiptLink | null>(null);
  const [failed, setFailed] = useState(false);
  const [copied, setCopied] = useState(false);
  const [sharing, setSharing] = useState(false);
  const requested = useRef(false);

  useEffect(() => {
    // Guarded because React runs effects twice in development StrictMode, and
    // each call MINTS A LINK — without this the day-end list would show every
    // sale issued twice and the delivery record would be quietly wrong.
    if (requested.current) return;
    requested.current = true;
    api
      .post<PosReceiptLink>(`/pos/sales/${sale.id}/receipt-link`)
      .then((res) => {
        setLink(res.data);
        onDelivery?.(res.data.delivery);
      })
      .catch(() => setFailed(true));
    // Keyed on the sale alone. `onDelivery` is a fresh closure on every render
    // of the page above, so including it would re-run this effect — and re-running
    // it mints another link.
  }, [sale.id]);

  async function copy() {
    if (!link) return;
    try {
      await navigator.clipboard.writeText(link.url);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      toast("Could not copy the link.", "error");
    }
  }

  async function share() {
    if (!link) return;
    setSharing(true);
    try {
      await navigator.share({
        title: `Receipt ${sale.receipt_number}`,
        text: `Your receipt from ${sale.receipt_number}`,
        url: link.url,
      });
      // Only now — a cancelled share sheet rejects with AbortError, and
      // recording that as "sent" would put a fact in the log that never happened.
      const res = await api.post(`/pos/receipt-links/${link.link_id}/sent`);
      setLink({ ...link, delivery: res.data });
      onDelivery?.(res.data);
    } catch (err: any) {
      if (err?.name !== "AbortError") toast("Could not share the receipt.", "error");
    } finally {
      setSharing(false);
    }
  }

  if (failed) {
    return (
      <p className="text-sm text-amber-600">
        Could not create a guest link for this receipt. Printing still works.
      </p>
    );
  }

  return (
    <div className="space-y-3">
      <Eyebrow>Guest copy</Eyebrow>
      <div className="flex items-start gap-4 flex-wrap">
        {/* Deliberately a fixed white tile rather than a themed surface. A QR
            code is read by a camera, not by a person: scanners expect dark
            modules on a light field, and an inverted code fails on a good number
            of phones. The white quiet zone around it is part of the spec. */}
        <div className="rounded-xl bg-white p-3 shrink-0">
          {link ? (
            // marginSize is in MODULES, not pixels, and 4 is what the QR spec
            // calls for as a quiet zone. Leaving it to the CSS padding around
            // the tile would look identical and scan worse, because a phone
            // camera needs that band to find the code's edges at an angle.
            <QRCodeSVG value={link.url} size={148} level="M" marginSize={4} />
          ) : (
            <div className="w-[148px] h-[148px] flex items-center justify-center text-xs text-gray-500">
              Creating link…
            </div>
          )}
        </div>
        <div className="min-w-0 grow basis-32 space-y-2">
          <p className="text-sm text-gray-700">
            Let the guest scan this and the receipt is on their phone.
          </p>
          <div className="flex gap-2 flex-wrap">
            <Button size="sm" onClick={copy} disabled={!link}>
              {copied ? "Copied" : "Copy link"}
            </Button>
            {canShare() && (
              <Button size="sm" onClick={share} disabled={!link || sharing}>
                {sharing ? "Sharing…" : "Share…"}
              </Button>
            )}
          </div>
          {canShare() && (
            <p className="text-xs text-gray-400">
              Share opens your phone's own menu, so WhatsApp and AirDrop work from here.
            </p>
          )}
          {link && (
            <p className="text-xs">
              <DeliveryLine delivery={link.delivery} />
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
