/* The invoice status chip.
 *
 * It was hand-written in six places (both finance lists, both detail pages, the
 * version table, the financial section of a contact), each spelling out the
 * same padding and colour lookup. One component so a new status, or a change to
 * how a status reads, lands everywhere at once.
 */
import { Badge } from "@/components/ui";
import { INVOICE_STATUS_TONE, INCOMING_STATUS_TONE, statusLabel } from "@/lib/invoiceFormat";

export function InvoiceStatusBadge({ status, className }: { status: string; className?: string }) {
  return (
    <Badge tone={INVOICE_STATUS_TONE[status] ?? "neutral"} className={className}>
      <span className="uppercase">{statusLabel(status)}</span>
    </Badge>
  );
}

export function IncomingStatusBadge({ status, className }: { status: string; className?: string }) {
  return (
    <Badge tone={INCOMING_STATUS_TONE[status] ?? "neutral"} className={className}>
      <span className="uppercase">{statusLabel(status)}</span>
    </Badge>
  );
}

/* The document-kind chip (FB10). "invoice" is the default and gets no chip — a
 * badge on every ordinary invoice would be noise. Only a quotation or a payment
 * slip is worth naming, because both were filed by overriding the classifier. */
const DOCUMENT_KIND_LABEL: Record<string, string> = {
  quotation: "Quotation",
  payment_slip: "Payment slip",
};

export function DocumentKindBadge({ kind, className }: { kind: string; className?: string }) {
  const label = DOCUMENT_KIND_LABEL[kind];
  if (!label) return null;
  return (
    <Badge tone="info" className={className}>
      <span className="uppercase">{label}</span>
    </Badge>
  );
}
