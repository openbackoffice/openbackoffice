import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RentalPaymentTodo, RentalStayChoice } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import TenantBadge from "@/components/TenantBadge";
import { Badge, Button, Card, CardBody, EmptyState, Select, SkeletonList } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";
import { formatWithSign } from "@/lib/regional";
import { RentalDocumentsCard, RentalExportCard } from "@/components/rentals/RentalDocuments";

/** RENT-FIN-1, after the walk-through (2026-12-02): what to chase, in one
 *  list — guest balances overdue or due soon, payouts the platforms owe,
 *  the few check-list items that need a person, payment mails the ERP could
 *  not read. the operator: "offenen Zahlungen nachrennen" is the job; a list of
 *  fee differences was not. */

const KIND: Record<RentalPaymentTodo["kind"], { label: string; tone: "danger" | "warning" | "info" | "neutral" }> = {
  overdue: { label: "Overdue", tone: "danger" },
  payout_late: { label: "Payout late", tone: "danger" },
  due_soon: { label: "Due soon", tone: "info" },
  check: { label: "To check", tone: "warning" },
  unattached_payment: { label: "Payment without a booking", tone: "warning" },
  unreadable_mail: { label: "Unreadable mail", tone: "neutral" },
};

const DATE_WORD: Partial<Record<RentalPaymentTodo["kind"], string>> = {
  overdue: "due", due_soon: "due", payout_late: "expected",
};

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

/** Say which stay a payment belongs to. The mail named a booking the ERP does
 *  not have, so only a person knows; the likeliest stays come first. */
function AssignStay({ paymentId, onDone }: { paymentId: number; onDone: () => void }) {
  const toast = useToast();
  const [choosing, setChoosing] = useState(false);
  const [picked, setPicked] = useState("");
  const [saving, setSaving] = useState(false);
  const { data: stays } = useQuery<RentalStayChoice[]>({
    queryKey: ["rental-payment-stays", paymentId],
    queryFn: () => api.get(`/rental-payments/${paymentId}/stays`).then((r) => r.data),
    enabled: choosing,
  });
  const suggested = stays?.filter((s) => s.suggested) ?? [];
  // Filled in only when the mail names exactly one guest we know.
  const value = picked || (suggested.length === 1 ? String(suggested[0].booking_id) : "");

  async function assign() {
    setSaving(true);
    try {
      await api.post(`/rental-payments/${paymentId}/attach`, { booking_id: Number(value) });
      toast("The payment is on the stay now.");
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not assign the payment."), "error");
      setSaving(false);
    }
  }

  if (!choosing) return <Button size="sm" onClick={() => setChoosing(true)}>Assign to a stay</Button>;
  if (!stays) return <span className="text-xs text-gray-400">Loading…</span>;
  if (stays.length === 0) {
    return <span className="text-xs text-gray-500">No stay of this company around that date.</span>;
  }
  return (
    <span className="flex items-center gap-2 flex-wrap max-md:w-full">
      <Select
        dense
        fluid
        className="w-full md:w-96"
        value={value}
        onChange={(e) => setPicked(e.target.value)}
        aria-label="Stay this payment belongs to"
      >
        <option value="">Choose the stay</option>
        {stays.map((s) => (
          <option key={s.booking_id} value={s.booking_id}>
            {s.label}{s.suggested ? " (named in the mail)" : ""}
          </option>
        ))}
      </Select>
      <Button size="sm" variant="primary" disabled={!value || saving} onClick={assign}>
        {saving ? "Saving…" : "Assign"}
      </Button>
      <Button size="sm" onClick={() => { setChoosing(false); setPicked(""); }}>Cancel</Button>
    </span>
  );
}

function TodoRow({ item, onDone }: { item: RentalPaymentTodo; onDone: () => void }) {
  const toast = useToast();
  async function call(url: string, body: unknown, ok: string) {
    try {
      await api.patch(url, body);
      toast(ok);
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not update."), "error");
    }
  }
  const k = KIND[item.kind];
  const dateWord = DATE_WORD[item.kind];
  return (
    <li className="py-3 space-y-1.5">
      <div className="flex items-center gap-2 flex-wrap">
        <Badge tone={k.tone}>{k.label}</Badge>
        <TenantBadge tenantId={item.tenant_id} short />
        {item.booking_id ? (
          <Link to={`/rentals/bookings/${item.booking_id}#payments`} className="text-sm text-accent-600 hover:underline">
            {item.label} <Icon name="external" inline />
          </Link>
        ) : (
          <span className="text-sm text-gray-900">{item.label}</span>
        )}
      </div>
      <p className="text-sm text-gray-700">
        {item.text}
        {item.amount != null && item.currency && <> · {formatWithSign(item.amount, item.currency)}</>}
        {item.on && <> · {dateWord ? `${dateWord} ` : ""}{formatDate(item.on)}</>}
      </p>
      {(item.kind === "check" || item.kind === "unreadable_mail" || item.mail_id || item.payment_id) && (
        <div className="flex items-center gap-2 flex-wrap">
          {item.mail_id && (
            <Link className="text-sm text-accent-600 hover:underline" to={`/mail?mail=${item.mail_id}`}>Mail <Icon name="external" inline /></Link>
          )}
          {item.payment_id && <AssignStay paymentId={item.payment_id} onDone={onDone} />}
          {item.kind === "check" && item.review_id && (
            <>
              <Button size="sm" onClick={() => call(`/rental-payments/review/${item.review_id}`, { action: "done" }, "Marked as done.")}>Done</Button>
              <Button size="sm" variant="ghost" onClick={() => call(`/rental-payments/review/${item.review_id}`, { action: "dismiss" }, "Dismissed.")}>Dismiss</Button>
            </>
          )}
          {item.kind === "unreadable_mail" && item.review_id && (
            <Button size="sm" variant="ghost" onClick={() => call(`/rental-payments/mail-reads/${item.review_id}`, {}, "Set aside.")}>Set aside</Button>
          )}
        </div>
      )}
    </li>
  );
}

export default function PaymentReviewPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [scanning, setScanning] = useState(false);
  const { data } = useQuery<RentalPaymentTodo[]>({
    queryKey: ["rental-payment-todo"],
    queryFn: () => api.get("/rental-payments/todo").then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["rental-payment-todo"] });
  }

  async function scan() {
    setScanning(true);
    try {
      const r = await api.post<{ read?: number }>("/rental-payments/scan");
      toast(`Payment mails read: ${r.data.read ?? 0} new.`);
      refresh();
    } catch (err) {
      toast(errorText(err, "Could not read the payment mails."), "error");
    } finally {
      setScanning(false);
    }
  }

  return (
    <RentalsShell actions={
      <Button variant="primary" onClick={scan} disabled={scanning}>
        {scanning ? "Reading…" : "Read payment mails now"}
      </Button>
    }>
      <Card>
        <CardBody className="space-y-2">
          <div>
            <h2 className="text-sm font-semibold text-gray-900">What to chase</h2>
            <p className="text-xs text-gray-500 mt-1">
              Guest balances overdue or due within two weeks, payouts the platforms owe, and anything the ERP
              could not settle on its own. Most urgent first.
            </p>
          </div>
          {!data ? (
            <SkeletonList rows={3} />
          ) : data.length === 0 ? (
            <EmptyState compact title="Nothing to chase" hint="Every balance is paid or not due yet, every payout arrived." />
          ) : (
            <ul className="divide-y divide-border">
              {data.map((i, n) => <TodoRow key={`${i.kind}-${i.booking_id ?? ""}-${i.review_id ?? ""}-${n}`} item={i} onDone={refresh} />)}
            </ul>
          )}
        </CardBody>
      </Card>
      <div className="mt-4 space-y-4">
        <RentalDocumentsCard />
        <RentalExportCard />
      </div>
    </RentalsShell>
  );
}
