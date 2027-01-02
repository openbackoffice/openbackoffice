import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, BookingMoney, RentalCollection, RentalPaymentLine, RentalPaymentSource } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Badge, Button, Field, Input, Select, TOUCH_TARGET, TableWrap, Td, Th, cx, TEXT_ACTION } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";
import { formatWithSign } from "@/lib/regional";
import { useIsMobile } from "@/lib/useIsMobile";

/** RENT-FIN-1: what was paid for this stay, row by row, and the status in
 *  words. The rows come from the payment mails (PayBridge, Airbnb), the
 *  tracking sheet and what a person records here; "paid" and "open" are
 *  computed, never typed. */

export const SOURCE_LABEL: Record<RentalPaymentSource, string> = {
  paybridge_card: "Card (PayBridge)",
  nb_transfer: "NightsBridge transfer",
  booking_payout: "Booking.com payout",
  airbnb_payout: "Airbnb payout",
  eft: "EFT",
  bitcoin: "Bitcoin (outside the pay page)",
  refund: "Refund",
  legacy: "Old 'Paid elsewhere' value",
};

const COLLECTION_LABEL: Record<RentalCollection, string> = {
  platform_collects: "The platform collects and pays out",
  we_collect: "We collect (card, EFT, Bitcoin)",
  own_invoice: "Own invoice (Finance)",
};

const STATUS_TONE: Record<string, "success" | "warning" | "danger" | "neutral" | "info"> = {
  paid: "success",
  deposit_paid: "info",
  payment_due: "info",
  payout_expected: "info",
  overdue: "danger",
  to_clarify: "warning",
  cancelled: "neutral",
};

const MANUAL_SOURCES: RentalPaymentSource[] = [
  "eft", "paybridge_card", "bitcoin", "refund", "booking_payout", "airbnb_payout", "nb_transfer",
];

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

export function PaymentStatusBadge({ money }: { money: Pick<BookingMoney, "status" | "status_text"> }) {
  if (!money.status_text) return null;
  return <Badge tone={STATUS_TONE[money.status] ?? "neutral"}>{money.status_text}</Badge>;
}

function today(): string {
  return new Date().toISOString().slice(0, 10);
}

function AddPaymentForm({ bookingId, currency, onDone }: {
  bookingId: number; currency: string; onDone: () => void;
}) {
  const toast = useToast();
  const [f, setF] = useState({
    source: "eft" as RentalPaymentSource, paid_on: today(), amount: "", fee: "", external_id: "", note: "",
    bank_confirmed: false,
  });
  const [saving, setSaving] = useState(false);
  const set = (k: keyof typeof f, v: string | boolean) => setF((s) => ({ ...s, [k]: v }));

  async function save() {
    setSaving(true);
    try {
      await api.post(`/bookings/${bookingId}/payments`, {
        source: f.source, paid_on: f.paid_on, amount: f.amount,
        fee: f.fee || null, external_id: f.external_id || null, note: f.note || null,
        bank_confirmed: f.bank_confirmed,
      });
      toast("Payment recorded.");
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not record the payment."), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3 rounded-lg border border-border bg-card-raised p-4">
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <Field label="Source">
          <Select value={f.source} onChange={(e) => set("source", e.target.value)}>
            {MANUAL_SOURCES.map((s) => <option key={s} value={s}>{SOURCE_LABEL[s]}</option>)}
          </Select>
        </Field>
        <Field label="Date">
          <Input type="date" value={f.paid_on} onChange={(e) => set("paid_on", e.target.value)} />
        </Field>
        <Field label={`Amount (${currency})`} hint={f.source === "refund" ? "Negative, e.g. -1200.00" : "Gross, what the guest paid"}>
          <Input type="number" step="0.01" value={f.amount} onChange={(e) => set("amount", e.target.value)} />
        </Field>
        <Field label="Fee (optional)">
          <Input type="number" step="0.01" min="0" value={f.fee} onChange={(e) => set("fee", e.target.value)} />
        </Field>
        <Field label="Reference (optional)" hint="Payment ID, payout ID or bank reference">
          <Input value={f.external_id} onChange={(e) => set("external_id", e.target.value)} />
        </Field>
        <Field label="Note (optional)">
          <Input value={f.note} onChange={(e) => set("note", e.target.value)} />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-sm text-gray-700">
        <input type="checkbox" checked={f.bank_confirmed} onChange={(e) => set("bank_confirmed", e.target.checked)} />
        Already on the bank statement
      </label>
      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onDone}>Cancel</Button>
        <Button variant="primary" onClick={save} disabled={saving || !f.amount || !f.paid_on}>
          {saving ? "Saving…" : "Record payment"}
        </Button>
      </div>
    </div>
  );
}

const FEE_BY_HAND: RentalPaymentSource[] = ["paybridge_card", "booking_payout", "airbnb_payout"];

/** The fee the ERP cannot learn by itself: no mail carries it, only the
 *  provider's statement does. */
function FeeEntry({ paymentId, onChanged }: { paymentId: number; onChanged: () => void }) {
  const toast = useToast();
  const [value, setValue] = useState<string | null>(null);

  async function save() {
    try {
      await api.patch(`/rental-payments/${paymentId}`, { fee: value });
      setValue(null);
      onChanged();
    } catch (err) {
      toast(errorText(err, "Could not save the fee."), "error");
    }
  }

  if (value === null) {
    return <Button size="sm" variant="ghost" onClick={() => setValue("")}>Enter fee</Button>;
  }
  return (
    <span className="inline-flex items-center gap-1.5">
      <Input
        dense fluid autoFocus type="number" step="0.01" min="0" className="w-24 text-right" value={value}
        aria-label="Fee" onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && value) void save();
          if (e.key === "Escape") setValue(null);
        }}
      />
      <Button size="sm" variant="primary" disabled={!value} onClick={() => void save()}>Save</Button>
    </span>
  );
}

/** What the banks on the way kept of a guest's transfer: a fee, not a debt. */
const setBankCharges = (paymentId: number, amount: string) =>
  api.put(`/rental-payments/${paymentId}/bank-charges`, { amount });

function PaymentRow({ line, currency, onChanged }: {
  line: RentalPaymentLine; currency: string; onChanged: () => void;
}) {
  const toast = useToast();
  const isMobile = useIsMobile();
  const confirmed = line.state === "bank_confirmed";

  async function toggleBank() {
    try {
      await api.patch(`/rental-payments/${line.id}`, { state: confirmed ? "announced" : "bank_confirmed" });
      onChanged();
    } catch (err) {
      toast(errorText(err, "Could not update the payment."), "error");
    }
  }

  async function remove() {
    try {
      await api.delete(`/rental-payments/${line.id}`);
      toast("Payment removed.");
      onChanged();
    } catch (err) {
      toast(errorText(err, "Could not remove the payment."), "error");
    }
  }

  async function noCharges() {
    try {
      await setBankCharges(line.id, "0");
      onChanged();
    } catch (err) {
      toast(errorText(err, "Could not update the payment."), "error");
    }
  }

  // A card payment learns its fee from the NightsBridge transfer that paid it
  // out; the fee lives on the payment, not on its share of this booking.
  const feeValue = line.fee ?? (line.source === "paybridge_card" ? line.payment_fee : null);
  const fee = feeValue != null ? formatWithSign(feeValue, currency) : null;
  const feeByHand = line.payment_fee === null && FEE_BY_HAND.includes(line.source);
  const chargesKept = line.source === "eft" && Number(line.payment_fee ?? 0) > 0;
  const details = (
      <>
        {line.external_id && <div className="text-xs text-gray-400">{line.external_id}</div>}
        {line.shared_with_booking_ids.length > 0 && (
          <div className="flex flex-wrap items-center gap-x-1.5 text-xs text-gray-400">
            Also covers
            {line.shared_with_booking_ids.map((id) => (
              <Link key={id} className={TEXT_ACTION} to={`/rentals/bookings/${id}`}>#{id}</Link>
            ))}
          </div>
        )}
        {line.settled_by_external_id && (
          <div className="text-xs text-gray-400">Paid out in NightsBridge transfer {line.settled_by_external_id}</div>
        )}
        {!line.counts_as_paid && line.source === "nb_transfer" && (
          <div className="text-xs text-gray-400">Settles card payments already counted; shows the fee</div>
        )}
        {line.bank_line_on && line.bank_line_amount && (
          <div className="text-xs text-gray-400">
            On the bank statement {formatDate(line.bank_line_on)}: {formatWithSign(line.bank_line_amount, currency)}
          </div>
        )}
        {chargesKept && line.bank_line_on && (
          <div className="text-xs text-gray-400">The fee is what the banks kept on the way</div>
        )}
        {line.note && <div className="text-xs text-gray-400">{line.note}</div>}
      </>
  );
  const badge = (
    <Badge tone={confirmed ? "success" : "neutral"}>{confirmed ? <>Bank <Icon name="check" inline /></> : "Announced"}</Badge>
  );
  // A tick the bank statement proves is a fact, not a switch.
  const bank = line.bank_line_on ? badge : (
    <button
      type="button"
      onClick={toggleBank}
      className={cx("text-left", TOUCH_TARGET)}
      title={confirmed ? "Found on the bank statement. Click to undo." : "Tick when it is on the bank statement"}
    >
      {badge}
    </button>
  );
  const actions = (
    <>
      {line.mail_id && (
        <Link className="inline-flex items-center gap-1 text-sm text-accent-600 hover:underline mr-3" to={`/mail?mail=${line.mail_id}`}>Mail <Icon name="external" inline /></Link>
      )}
      {chargesKept && (
        <Button size="sm" variant="ghost" onClick={() => void noCharges()}>Undo bank charges</Button>
      )}
      {line.editable && (
        <Button size="sm" variant="ghost" onClick={remove}>Remove</Button>
      )}
    </>
  );

  if (isMobile) {
    return (
      <PaymentItem source={SOURCE_LABEL[line.source]} amount={formatWithSign(line.amount, currency)} quiet={!line.counts_as_paid}>
        <p className="text-sm text-gray-500">
          {formatDate(line.paid_on)} · {fee ? `Fee ${fee}` : "Fee not known yet"}
        </p>
        {details}
        <div className="flex flex-wrap items-center gap-x-3">
          {bank}
          {!fee && feeByHand && <FeeEntry paymentId={line.id} onChanged={onChanged} />}
          {actions}
        </div>
      </PaymentItem>
    );
  }
  return (
    <tr className={line.counts_as_paid ? "" : "text-gray-500"}>
      <Td className="whitespace-nowrap">{formatDate(line.paid_on)}</Td>
      <Td className="min-w-40">
        <div>{SOURCE_LABEL[line.source]}</div>
        {details}
      </Td>
      <Td className="text-right whitespace-nowrap">{formatWithSign(line.amount, currency)}</Td>
      <Td className="text-right whitespace-nowrap">
        {fee ?? (feeByHand
          ? <FeeEntry paymentId={line.id} onChanged={onChanged} />
          : <span className="text-gray-400">not known yet</span>)}
      </Td>
      <Td>{bank}</Td>
      <Td className="whitespace-nowrap">{actions}</Td>
    </tr>
  );
}

/** A payment on a phone. In the table there, the amount was off the screen. */
function PaymentItem({ source, amount, quiet = false, children }: {
  source: string; amount: string | null; quiet?: boolean; children: ReactNode;
}) {
  return (
    <li className="py-2.5">
      <div className="flex items-baseline gap-3">
        <span className={cx("min-w-0 flex-1 text-base", quiet ? "text-gray-500" : "text-gray-900")}>{source}</span>
        <span className={cx("whitespace-nowrap font-medium tabular-nums", quiet ? "text-gray-500" : "text-gray-900")}>{amount}</span>
      </div>
      {children}
    </li>
  );
}

export default function PaymentsCard({ booking, tenantId }: { booking: Booking; tenantId: number | undefined }) {
  const qc = useQueryClient();
  const toast = useToast();
  const isMobile = useIsMobile();
  const [adding, setAdding] = useState(false);
  const key = ["booking-payments", booking.id];
  const { data: money } = useQuery<BookingMoney>({
    queryKey: key,
    queryFn: () => api.get(`/bookings/${booking.id}/payments`).then((r) => r.data),
  });
  const invoiceMode = money?.collection === "own_invoice";
  const { data: invoices, isError: invoicesHidden } = useQuery<{ id: number; invoice_number: string; total_amount: string }[]>({
    queryKey: ["invoices-for-booking", tenantId],
    queryFn: () => api.get("/invoices", { params: { tenant: tenantId } }).then((r) => r.data),
    enabled: invoiceMode && tenantId != null,
    retry: false,
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: key });
    qc.invalidateQueries({ queryKey: ["booking", String(booking.id)] });
    qc.invalidateQueries({ queryKey: ["booking-bitcoin", booking.id] });
  }

  async function setBooking(body: Record<string, unknown>) {
    try {
      await api.put(`/bookings/${booking.id}`, body);
      refresh();
    } catch (err) {
      toast(errorText(err, "Could not save."), "error");
    }
  }

  async function bankCharges(paymentId: number, amount: string) {
    try {
      await setBankCharges(paymentId, amount);
      toast("Booked as bank charges. Nothing is open any more.");
      refresh();
    } catch (err) {
      toast(errorText(err, "Could not update the payment."), "error");
    }
  }

  if (!money) return null;
  const cur = money.currency;
  const cancelled = money.status === "cancelled";
  const dateHint = money.due_on
    ? `Due ${formatDate(money.due_on)}${money.link_sent_at ? ` (NightsBridge link sent ${formatDate(money.link_sent_at)}, valid 3 days)` : ""}`
    : money.payout_expected_on
      ? `Payout expected ${formatDate(money.payout_expected_on)} (estimate from the platform's rhythm)`
      : null;

  return (
    <div id="payments" className="space-y-3 scroll-mt-4">
      <SectionHeading title="Payments" />
      <div className="flex items-center gap-2 flex-wrap">
        <PaymentStatusBadge money={money} />
        {dateHint && <span className="text-xs text-gray-500">{dateHint}</span>}
        {cancelled && (
          <span className="text-xs text-gray-500">
            Nothing is owed. What the guest paid minus what went back to them is what was kept.
          </span>
        )}
        {money.open_reviews > 0 && (
          <Link to="/rentals/payments" className="text-xs text-accent-600 hover:underline">
            {money.open_reviews} open on the check list <Icon name="external" inline />
          </Link>
        )}
      </div>

      <dl className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-x-6 gap-y-3">
        {[
          ["Booking value", money.value],
          [cancelled ? "Kept" : "Paid", money.paid],
          ...(cancelled ? [] : [["Open", money.open]]),
          ["Fees", money.fees],
          ["Net in the bank", money.net_received],
        ].map(([label, v]) => (
          <div key={label}>
            <dt className="text-xs text-gray-400 uppercase tracking-wide">{label}</dt>
            <dd className="text-sm text-gray-900 mt-0.5 whitespace-nowrap">{formatWithSign(v, cur) ?? "—"}</dd>
          </div>
        ))}
      </dl>

      {money.charges_payment_id && money.open && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <p className="text-sm text-gray-500">
            Did the guest send the full amount, and banks on the way kept {formatWithSign(money.open, cur)}?
          </p>
          <Button size="sm" onClick={() => void bankCharges(money.charges_payment_id!, money.open!)}>Book as bank charges</Button>
        </div>
      )}

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field
          label="Who takes the money"
          hint={money.collection_is_default ? "Taken from the channel; choose to confirm." : undefined}
        >
          <Select
            value={money.collection ?? ""}
            onChange={(e) => setBooking({ collection: e.target.value || null })}
          >
            <option value="">Not known</option>
            {(Object.keys(COLLECTION_LABEL) as RentalCollection[]).map((c) => (
              <option key={c} value={c}>{COLLECTION_LABEL[c]}</option>
            ))}
          </Select>
        </Field>
        {invoiceMode && (
          <Field
            label="Invoice"
            hint={invoicesHidden ? "Needs access to Finance to choose an invoice." : (
              money.invoice_paid != null ? `This stay's share of the invoice payments: ${formatWithSign(money.invoice_paid, cur)}` : undefined
            )}
          >
            <Select
              value={money.invoice_id ?? ""}
              disabled={invoicesHidden}
              onChange={(e) => setBooking({ invoice_id: e.target.value ? Number(e.target.value) : null })}
            >
              <option value="">{money.invoice_number ?? "Choose the invoice…"}</option>
              {(invoices ?? []).map((inv) => (
                <option key={inv.id} value={inv.id}>{inv.invoice_number} · {formatWithSign(inv.total_amount, cur)}</option>
              ))}
            </Select>
          </Field>
        )}
      </div>

      {money.payments.length > 0 || money.bitcoin.length > 0 ? (
        isMobile ? (
          <ul className="divide-y divide-border border-y border-border">
            {money.payments.map((l) => <PaymentRow key={l.id} line={l} currency={cur} onChanged={refresh} />)}
            {money.bitcoin.map((b) => (
              <PaymentItem key={`btc-${b.id}`} source="Bitcoin (pay page)" amount={formatWithSign(b.amount, cur)}>
                <p className="text-sm text-gray-500">{formatDate(b.paid_on)} · See the Bitcoin card</p>
              </PaymentItem>
            ))}
          </ul>
        ) : (
        <TableWrap>
            <thead>
              <tr>
                <Th>Date</Th><Th>Source</Th><Th className="text-right">Amount</Th>
                <Th className="text-right">Fee</Th><Th>Bank</Th><Th />
              </tr>
            </thead>
            <tbody>
              {money.payments.map((l) => <PaymentRow key={l.id} line={l} currency={cur} onChanged={refresh} />)}
              {money.bitcoin.map((b) => (
                <tr key={`btc-${b.id}`}>
                  <Td className="whitespace-nowrap">{formatDate(b.paid_on)}</Td>
                  <Td>Bitcoin (pay page)<div className="text-xs text-gray-400">See the Bitcoin card</div></Td>
                  <Td className="text-right whitespace-nowrap">{formatWithSign(b.amount, cur)}</Td>
                  <Td /><Td /><Td />
                </tr>
              ))}
            </tbody>
        </TableWrap>
        )
      ) : (
        <p className="text-sm text-gray-500">
          {money.collection === "platform_collects"
            ? "No payout yet. Payout mails from Airbnb are read automatically; Booking.com payouts come from its payout statement: drop it in on Rentals, Payments."
            : "No payment recorded. PayBridge card payments are read from the NightsBridge mails automatically."}
        </p>
      )}

      {adding ? (
        <AddPaymentForm bookingId={booking.id} currency={cur} onDone={() => { setAdding(false); refresh(); }} />
      ) : (
        <Button size="sm" onClick={() => setAdding(true)}>Record a payment</Button>
      )}
    </div>
  );
}
