import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RentalPaymentTodo, RentalStayChoice } from "@/lib/types";
import { formatDayShort } from "@/lib/datetime";
import { formatAmount, formatWithSign } from "@/lib/regional";
import { useIsMobile } from "@/lib/useIsMobile";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import TenantBadge from "@/components/TenantBadge";
import {
  Button, Input, OverflowMenu, ROW, ROW_LEAD, RowList, RowText, Select, SkeletonList, TEXT_ACTION, cx,
} from "@/components/ui";
import { useDocumentDrop } from "@/components/rentals/DocumentDrop";
import { MonthDocuments } from "@/components/rentals/MonthDocuments";
import { RentalExportDialog } from "@/components/rentals/RentalExport";
import { WhatIsIt } from "@/components/rentals/WhatIsIt";
import { errorText, MONEY_KEYS } from "@/components/rentals/paymentsShared";

/** Rentals → Payments (RENT-FIN-1, rebuilt with RENT-FIN-5). Three questions in
 *  the order they matter: what needs me, which documents does the month still
 *  miss, and what is simply not due yet. Nothing stands twice: a missing document
 *  is only in its month, a payment that only waits is not among the work. */

/** Say which stay money belongs to. The mail named a booking the ERP does not
 *  have, or the bank names nobody it knows, so only a person can tell; the
 *  likeliest stays come first. `from` is the payment or the bank line. */
function AssignStay({ from, onDone }: { from: { payment: number } | { bankLine: number }; onDone: () => void }) {
  const payment = "payment" in from ? from.payment : null;
  const line = "bankLine" in from ? from.bankLine : null;
  const toast = useToast();
  const [choosing, setChoosing] = useState(false);
  const [picked, setPicked] = useState("");
  const [saving, setSaving] = useState(false);
  const { data: stays } = useQuery<RentalStayChoice[]>({
    queryKey: ["rental-payment-stays", payment, line],
    // Written out: the screen audit finds the answer's type by the address.
    queryFn: () => (payment !== null
      ? api.get(`/rental-payments/${payment}/stays`)
      : api.get(`/rental-payments/review/${line}/stays`)).then((r) => r.data),
    enabled: choosing,
  });
  const suggested = stays?.filter((s) => s.suggested) ?? [];
  // Filled in only when the mail names exactly one guest we know.
  const value = picked || (suggested.length === 1 ? String(suggested[0].booking_id) : "");

  async function assign() {
    setSaving(true);
    try {
      await api.post(
        payment !== null ? `/rental-payments/${payment}/attach` : `/rental-payments/review/${line}/assign`,
        { booking_id: Number(value) },
      );
      toast("The payment is on the stay now.");
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not assign the payment."), "error");
      setSaving(false);
    }
  }

  if (!choosing) return <Button size="sm" onClick={() => setChoosing(true)}>Assign to a stay</Button>;
  if (!stays) return <span className="text-sm text-gray-500">Loading…</span>;
  if (stays.length === 0) {
    return <span className="text-sm text-gray-500">No stay of this company around that date.</span>;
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
            {s.label}{s.suggested ? " (named with the payment)" : ""}
          </option>
        ))}
      </Select>
      <Button size="sm" disabled={!value || saving} onClick={assign}>
        {saving ? "Saving…" : "Assign"}
      </Button>
      <Button size="sm" variant="ghost" onClick={() => { setChoosing(false); setPicked(""); }}>Cancel</Button>
    </span>
  );
}

/** A difference the ERP found: take the proposal, or keep what is recorded and
 *  say why. Kept means settled, the same question does not come back. */
function CheckActions({ item, reviewId, call }: {
  item: RentalPaymentTodo; reviewId: number; call: (url: string, body: unknown, ok: string) => Promise<void>;
}) {
  const [note, setNote] = useState<string | null>(null);
  const url = `/rental-payments/review/${reviewId}`;
  const keep = () => call(url, { action: "keep", note: note?.trim() || null }, "Kept as it is.");
  const applies = item.proposed_value !== null
    && (item.check_kind === "value_differs" || item.check_kind === "bank_amount_differs");
  if (note !== null) {
    return (
      <span className="flex items-center gap-2 flex-wrap max-md:w-full">
        <Input
          dense fluid autoFocus className="w-full md:w-72" value={note} maxLength={500} placeholder="Why it is right"
          aria-label="Why it is right" onChange={(e) => setNote(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void keep();
            if (e.key === "Escape") setNote(null);
          }}
        />
        <Button size="sm" onClick={() => void keep()}>Keep</Button>
        <Button size="sm" variant="ghost" onClick={() => setNote(null)}>Cancel</Button>
      </span>
    );
  }
  return (
    <>
      {applies && (
        <Button size="sm" onClick={() => call(url, { action: "apply" }, "Changed.")}>
          {item.check_kind === "bank_amount_differs" ? "Use bank amount" : `Use ${formatAmount(item.proposed_value!)}`}
        </Button>
      )}
      {!applies && (
        <Button size="sm" onClick={() => call(url, { action: "done" }, "Marked as done.")}>Done</Button>
      )}
      <Button size="sm" variant="ghost" onClick={() => setNote("")}>Keep as is</Button>
    </>
  );
}

function NeedsYouRow({ item, onDone }: { item: RentalPaymentTodo; onDone: () => void }) {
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
  async function bankCharges() {
    try {
      await api.put(`/rental-payments/${item.charges_payment_id}/bank-charges`, { amount: item.amount });
      toast("Booked as bank charges. Nothing is open any more.");
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not update."), "error");
    }
  }
  const late = item.kind === "overdue" || item.kind === "payout_late";
  const facts = [
    item.amount !== null && item.currency && formatWithSign(item.amount, item.currency),
    item.on && `${late ? "due " : ""}${formatDayShort(item.on)}`,
  ].filter(Boolean).join(", ");
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      <div className={cx(ROW_LEAD, "space-y-0.5 [overflow-wrap:anywhere]")}>
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-base md:text-sm font-medium text-gray-900">
          {item.booking_id ? (
            <Link to={`/rentals/bookings/${item.booking_id}#payments`} className="hover:underline">{item.label}</Link>
          ) : item.label}
          <TenantBadge tenantId={item.tenant_id} short />
        </p>
        <p className={cx("text-sm", late ? "text-red-700" : "text-gray-700")}>
          {item.text}{facts && ` · ${facts}`}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2 max-md:w-full empty:hidden">
        {item.kind === "inbox_file" && item.inbox_file_id && (
          <WhatIsIt
            tenantId={item.tenant_id}
            onPick={async (documentId) => {
              await api.post(`/rental-documents/inbox/${item.inbox_file_id}`, { document_id: documentId });
              toast("Filed.");
            }}
            onNothing={async () => {
              await api.post(`/rental-documents/inbox/${item.inbox_file_id}`, {});
              toast("Set aside in the inbox's own folder for done files.");
            }}
          />
        )}
        {item.charges_payment_id && (
          <Button size="sm" onClick={() => void bankCharges()}>Book as bank charges</Button>
        )}
        {item.payment_id && <AssignStay from={{ payment: item.payment_id }} onDone={onDone} />}
        {item.kind === "check" && item.review_id && (item.check_kind === "bank_in_unknown" ? (
          <>
            <AssignStay from={{ bankLine: item.review_id }} onDone={onDone} />
            <Button size="sm" variant="ghost" onClick={() => call(`/rental-payments/review/${item.review_id}`, { action: "dismiss" }, "Noted. The same payer is not asked about again.")}>Not a stay</Button>
          </>
        ) : <CheckActions item={item} reviewId={item.review_id} call={call} />)}
        {item.kind === "unreadable_mail" && item.review_id && (
          <Button size="sm" onClick={() => call(`/rental-payments/mail-reads/${item.review_id}`, {}, "Set aside.")}>Set aside</Button>
        )}
        {item.mail_id && (
          <Link className={cx(TEXT_ACTION, "!text-sm")} to={`/mail?mail=${item.mail_id}`}>Open the mail</Link>
        )}
      </div>
    </li>
  );
}

const keyOf = (i: RentalPaymentTodo) =>
  [i.kind, i.booking_id, i.review_id, i.payment_id, i.inbox_file_id, i.tenant_id].join("-");

function NeedsYou({ items, onDone }: { items: RentalPaymentTodo[]; onDone: () => void }) {
  if (items.length === 0) {
    return (
      <p className="flex items-center gap-2 text-sm text-gray-500">
        <Icon name="check" className="h-4 w-4" /> Nothing needs you. Every amount that is due has arrived.
      </p>
    );
  }
  return (
    <section aria-label="Needs you">
      <h2 className="pb-2 text-base font-semibold text-gray-900">Needs you · {items.length}</h2>
      <RowList className="border-y border-border">
        {items.map((i) => <NeedsYouRow key={keyOf(i)} item={i} onDone={onDone} />)}
      </RowList>
    </section>
  );
}

/** Folded away: money that is not due is good to know and nothing to do. */
function Waiting({ items }: { items: RentalPaymentTodo[] }) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) return null;
  return (
    <section aria-label="Waiting">
      <div className="flex pb-1">
        <Button variant="ghost" className="-ml-4" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          Waiting, nothing to do · {items.length} <Icon name={open ? "up" : "down"} className="ml-1 h-4 w-4" />
        </Button>
      </div>
      {open && (
        <RowList className="border-y border-border">
          {items.map((i) => (
            <li key={keyOf(i)}>
              <Link to={`/rentals/bookings/${i.booking_id}#payments`} className={ROW}>
                <RowText
                  title={i.label}
                  aside={i.amount !== null && i.currency ? formatWithSign(i.amount, i.currency) : undefined}
                  sub={i.text}
                  subAside={formatDayShort(i.on)}
                />
              </Link>
            </li>
          ))}
        </RowList>
      )}
    </section>
  );
}

export default function PaymentReviewPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const isMobile = useIsMobile();
  const drop = useDocumentDrop();
  const [exporting, setExporting] = useState(false);
  const { data } = useQuery<RentalPaymentTodo[]>({
    queryKey: ["rental-payment-todo"],
    queryFn: () => api.get("/rental-payments/todo").then((r) => r.data),
  });

  function refresh() {
    for (const key of MONEY_KEYS) void qc.invalidateQueries({ queryKey: [key] });
  }

  async function scan() {
    toast("Reading the payment mails…");
    try {
      const r = await api.post<{ read?: number }>("/rental-payments/scan");
      toast(`Payment mails read: ${r.data.read ?? 0} new.`);
      refresh();
    } catch (err) {
      toast(errorText(err, "Could not read the payment mails."), "error");
    }
  }

  const more = [
    { label: "Read payment mails now", onSelect: () => void scan() },
    { label: "Export", onSelect: () => setExporting(true) },
  ];
  return (
    <RentalsShell actions={
      <>
        <Button variant="primary" icon="plus" onClick={drop.choose} disabled={drop.busy}>
          {drop.busy ? "Reading…" : "Add documents"}
        </Button>
        {/* A phone's header folds these behind its own dots. */}
        {isMobile
          ? more.map((m) => <Button key={m.label} onClick={m.onSelect}>{m.label}</Button>)
          : <OverflowMenu items={more} />}
      </>
    }>
      {drop.view}
      {data ? <NeedsYou items={data.filter((i) => !i.waiting)} onDone={refresh} /> : <SkeletonList rows={3} />}
      <MonthDocuments />
      <Waiting items={data?.filter((i) => i.waiting) ?? []} />
      {exporting && <RentalExportDialog onClose={() => setExporting(false)} />}
    </RentalsShell>
  );
}
