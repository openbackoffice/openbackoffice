import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, LedgerEntry, LedgerEntryType, Property, PropertyRoiScope, Roi } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Button, EmptyState, Eyebrow, Input, Select, Stat, TableWrap, Td, Th, cx } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";
import { formatWithSign } from "@/lib/regional";
import { useIsMobile } from "@/lib/useIsMobile";
import { LEDGER_CATEGORIES, LEDGER_CATEGORY_LABELS, LEDGER_TYPE_LABELS, formatPct, unitLabel } from "@/lib/rentalsFormat";

// Asset-local ledger, deliberately decoupled from Finance (Session 5): payouts
// are uninvoiced and land here. Auto entries derive from meter readings and are
// locked — corrections go through the readings on the booking.

const TYPE_AMOUNT_STYLE: Record<LedgerEntryType, string> = {
  income: "text-emerald-700",
  expense: "text-red-700",
  investment: "text-sky-700",
};

const TYPE_SIGN: Record<LedgerEntryType, string> = { income: "+", expense: "−", investment: "" };

/** "3 months" / "11 months" — the holding period, for when it is too short to
 *  annualize. Months rather than the raw decimal years, because "0.04 yrs"
 *  reads as a rounding artefact and "13 days" reads as the answer. */
function heldFor(yearsElapsed: string): string {
  const months = Math.round(Number(yearsElapsed) * 12);
  if (months < 1) return "under a month";
  return `${months} month${months === 1 ? "" : "s"}`;
}

function RoiTiles({ roi, currency }: { roi: Roi; currency: string }) {
  const [showDerivation, setShowDerivation] = useState(false);
  const hasInvestment = Number(roi.total_investment) > 0;
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {[
          { label: "Invested", value: formatWithSign(roi.total_investment, currency) },
          { label: "Net result", value: formatWithSign(roi.net_result, currency) },
          { label: "ROI", value: formatPct(roi.roi_pct) },
          // Below a year the backend returns null on purpose (FB3): the tile
          // then names the holding period, which is the fact that actually
          // answers "is this figure meaningful yet".
          {
            label: "Annualized",
            value:
              roi.annualized_roi_pct !== null
                ? formatPct(roi.annualized_roi_pct)
                : roi.years_elapsed !== null
                  ? `held ${heldFor(roi.years_elapsed)}`
                  : "—",
          },
        ].map((t) => (
          <div key={t.label} className="bg-gray-50 border border-gray-100 rounded-xl px-4 py-3">
            <Stat label={t.label} value={t.value} size="xs" />
          </div>
        ))}
      </div>
      {/* Transparency pattern from the leave tiles (4d): every number shows its derivation. */}
      <button onClick={() => setShowDerivation(!showDerivation)} className="text-xs text-gray-400 hover:text-accent-600">
        {showDerivation ? "Hide calculation" : "How is this calculated?"}
      </button>
      {showDerivation && (
        <div className="text-xs text-gray-500 bg-gray-50 border border-gray-100 rounded-lg p-3 space-y-1">
          <p>
            Net result = income − expenses = {formatWithSign(roi.total_income, currency)} − {formatWithSign(roi.total_expense, currency)} ={" "}
            <span className="font-medium">{formatWithSign(roi.net_result, currency)}</span>
          </p>
          {hasInvestment ? (
            <>
              <p>
                ROI = net ÷ investment × 100 = {formatWithSign(roi.net_result, currency)} ÷ {formatWithSign(roi.total_investment, currency)} × 100 ={" "}
                <span className="font-medium">{formatPct(roi.roi_pct)}</span>
              </p>
              {roi.first_investment_date && roi.years_elapsed && (
                roi.annualized_roi_pct !== null ? (
                  <p>
                    Annualized (linear) = ROI ÷ years since first investment ({formatDate(roi.first_investment_date)},{" "}
                    {Number(roi.years_elapsed).toFixed(2)} yrs) = <span className="font-medium">{formatPct(roi.annualized_roi_pct)}</span>
                  </p>
                ) : (
                  <p>
                    Annualized is not shown under a year. First investment{" "}
                    {formatDate(roi.first_investment_date)} — {heldFor(roi.years_elapsed)} ago. Dividing a
                    return by a fraction of a year magnifies it: one more booking would move the
                    figure by hundreds of points, so it would say more about the arithmetic than
                    about the property.
                  </p>
                )
              )}
            </>
          ) : (
            <p>ROI needs at least one investment entry (the capital base).</p>
          )}
        </div>
      )}
    </div>
  );
}

function EntryForm({ propertyId, currency, bookings, bookableProperties, entry, onDone }: {
  currency: string;
  propertyId: number;
  bookings: Booking[];
  /** The building plus its units (Session RS). One entry means the property is
   *  standalone, and then the picker below shows a single option and is simply
   *  unremarkable. */
  bookableProperties: Property[];
  /** Present = edit (entry_type immutable — CapEx vs. OpEx changes the ROI math). */
  entry?: LedgerEntry;
  onDone: () => void;
}) {
  const toast = useToast();
  const [entryType, setEntryType] = useState<LedgerEntryType>(entry?.entry_type ?? "expense");
  // Which property the entry is BOOKED ON. The ledger view aggregates the whole
  // building, but a row still belongs to exactly one property — so the POST
  // path is the chosen id, not the tab's (Session RS, A.4).
  const [bookedOn, setBookedOn] = useState<string>(String(entry?.property_id ?? propertyId));
  const [category, setCategory] = useState(entry?.category ?? "maintenance");
  const [amount, setAmount] = useState(entry?.amount ?? "");
  const [date, setDate] = useState(entry?.entry_date ?? new Date().toISOString().slice(0, 10));
  const [bookingId, setBookingId] = useState<string>(entry?.booking_id != null ? String(entry.booking_id) : "");
  const [note, setNote] = useState(entry?.note ?? "");
  const [saving, setSaving] = useState(false);

  function switchType(t: LedgerEntryType) {
    setEntryType(t);
    setCategory(LEDGER_CATEGORIES[t][0]);
  }

  async function save() {
    setSaving(true);
    try {
      const payload = {
        category,
        amount,
        entry_date: date,
        booking_id: bookingId ? Number(bookingId) : null,
        note: note || null,
      };
      if (entry) {
        await api.patch(`/properties/ledger/${entry.id}`, payload);
        toast("Entry updated.");
      } else {
        await api.post(`/properties/${bookedOn}/ledger`, { ...payload, entry_type: entryType });
        toast("Entry added.");
      }
      onDone();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save the entry.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="bg-gray-50 border border-gray-100 rounded-xl p-3 space-y-2">
      <div className="flex items-end gap-2 flex-wrap">
        <div>
          <label className="block text-xs text-gray-500 mb-1">Type</label>
          {entry ? (
            <span className="inline-block text-sm text-gray-700 px-2 py-1.5">{LEDGER_TYPE_LABELS[entry.entry_type]}</span>
          ) : (
            <Select fluid value={entryType} onChange={(e) => switchType(e.target.value as LedgerEntryType)}>
              {(Object.keys(LEDGER_CATEGORIES) as LedgerEntryType[]).map((t) => (
                <option key={t} value={t}>{LEDGER_TYPE_LABELS[t]}</option>
              ))}
            </Select>
          )}
        </div>
        <div>
          <label className="block text-xs text-gray-500 mb-1">Category</label>
          <Select fluid value={category} onChange={(e) => setCategory(e.target.value)}>
            {LEDGER_CATEGORIES[entryType].map((c) => (
              <option key={c} value={c}>{LEDGER_CATEGORY_LABELS[c] ?? c}</option>
            ))}
          </Select>
        </div>
        <div>
          <label className="block text-xs text-gray-500 mb-1">Amount ({currency})</label>
          <Input fluid type="number" min="0" value={amount} onChange={(e) => setAmount(e.target.value)} className="w-28" />
        </div>
        <div>
          <label className="block text-xs text-gray-500 mb-1">Date</label>
          <Input fluid type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </div>
        {!entry && bookableProperties.length > 1 && (
          <div>
            <label className="block text-xs text-gray-500 mb-1">Booked on</label>
            <Select fluid value={bookedOn} onChange={(e) => setBookedOn(e.target.value)} className="max-w-44">
              {bookableProperties.map((bp) => (
                <option key={bp.id} value={bp.id}>{unitLabel(bp)}</option>
              ))}
            </Select>
          </div>
        )}
        <div>
          <label className="block text-xs text-gray-500 mb-1">Booking (optional)</label>
          <Select fluid value={bookingId} onChange={(e) => setBookingId(e.target.value)} className="max-w-44">
            <option value="">None</option>
            {bookings.map((b) => (
              <option key={b.id} value={b.id}>
                {formatDate(b.check_in)} · {b.guest_name ?? b.status}
              </option>
            ))}
          </Select>
        </div>
      </div>
      <div className="flex items-end gap-2">
        <div className="flex-1">
          <label className="block text-xs text-gray-500 mb-1">Note</label>
          <Input value={note} onChange={(e) => setNote(e.target.value)} />
        </div>
        <Button variant="ghost" onClick={onDone}>Cancel</Button>
        <Button
          variant="primary"
          onClick={save}
          disabled={saving || !amount || Number(amount) <= 0}
        >
          {saving ? "Saving…" : entry ? "Save" : "Add entry"}
        </Button>
      </div>
    </div>
  );
}

export default function FinanceTab({ propertyId, currency, bookableProperties = [] }: {
  /** The property's company's currency (NI-4, formerly Rand throughout). */
  currency: string;
  propertyId: number;
  /** The building and its units (Session RS). Feeds the "Booked on" picker and
   *  the unit label on rows that belong to a child. Defaults to empty so any
   *  caller that has not been updated still renders a working tab for a
   *  standalone property. */
  bookableProperties?: Property[];
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const isMobile = useIsMobile();
  const [showAdd, setShowAdd] = useState(false);
  const [editId, setEditId] = useState<number | null>(null);
  const scope = bookableProperties;
  const nameById = new Map(scope.map((p) => [p.id, unitLabel(p)]));

  // Typed as the scoped shape since Session RS: the endpoint answers with the
  // BUILDING's figures and names whose they are. This tab only ever renders on
  // a building or a standalone property, so the scope is itself — but the type
  // is what says the endpoint could answer for someone else.
  const { data: roi } = useQuery<PropertyRoiScope>({
    queryKey: ["property-roi", propertyId],
    queryFn: () => api.get(`/properties/${propertyId}/roi`).then((r) => r.data),
  });

  const { data: entries = [], isLoading, isError } = useQuery<LedgerEntry[]>({
    queryKey: ["property-ledger", propertyId],
    queryFn: () => api.get(`/properties/${propertyId}/ledger`).then((r) => r.data),
  });

  const { data: bookings = [] } = useQuery<Booking[]>({
    queryKey: ["bookings", propertyId],
    queryFn: () => api.get("/bookings", { params: { property_id: propertyId } }).then((r) => r.data),
  });

  function refresh() {
    setShowAdd(false);
    setEditId(null);
    qc.invalidateQueries({ queryKey: ["property-roi", propertyId] });
    qc.invalidateQueries({ queryKey: ["property-ledger", propertyId] });
    qc.invalidateQueries({ queryKey: ["properties-roi-summary"] });
  }

  async function remove(entry: LedgerEntry) {
    try {
      await api.delete(`/properties/ledger/${entry.id}`);
      toast("Entry deleted.");
      refresh();
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      toast(
        status === 409
          ? "Derived automatically from meter readings; correct the readings on the booking instead."
          : "Could not delete the entry.",
        "error",
      );
    }
  }

  const form = (e: LedgerEntry) => (
    <EntryForm
      currency={currency}
      propertyId={propertyId}
      bookings={bookings}
      bookableProperties={scope}
      entry={e}
      onDone={refresh}
    />
  );

  /** What an entry is about, and where the figure comes from. */
  const what = (e: LedgerEntry) => (
    <>
      {LEDGER_CATEGORY_LABELS[e.category] ?? e.category}
      {/* Whose row this is, when it is not the building's own. Without it a
          unit's entries disappear into a total and the reader has no way to
          tell which apartment earned or cost the money (Session RS, A.4). */}
      {e.property_id !== propertyId && nameById.has(e.property_id) && (
        <span className="ml-1.5 text-xs text-gray-400">· {nameById.get(e.property_id)}</span>
      )}
      {e.booking_id !== null && (
        <Link to={`/rentals/bookings/${e.booking_id}`} className="ml-1.5 whitespace-nowrap text-xs text-accent-500 hover:underline">
          booking →
        </Link>
      )}
      {/* The receipt behind the figure (FB10, IMP3). Same shape as the booking
          link above: an amount in this table used to be a number somebody typed,
          with nothing to check it against. */}
      {e.incoming_invoice_id !== null && (
        <Link
          to={`/finance/incoming/${e.incoming_invoice_id}`}
          className="ml-1.5 whitespace-nowrap text-xs text-accent-500 hover:underline"
        >
          invoice →
        </Link>
      )}
    </>
  );

  const amount = (e: LedgerEntry) => (
    <span className={cx("font-medium whitespace-nowrap", TYPE_AMOUNT_STYLE[e.entry_type])}>
      {TYPE_SIGN[e.entry_type]}{formatWithSign(e.amount, currency)}
    </span>
  );

  const actions = (e: LedgerEntry) =>
    e.is_auto ? (
      <span
        className="text-xs text-gray-400 cursor-help"
        title="Derived from meter readings; correct the readings on the booking instead."
      >
        <Icon name="lock" inline /> auto
      </span>
    ) : (
      <>
        <Button variant="ghost" size="sm" onClick={() => { setEditId(e.id); setShowAdd(false); }}>Edit</Button>
        <Button variant="danger-ghost" size="sm" onClick={() => remove(e)}>Delete</Button>
      </>
    );

  return (
    <div className="space-y-5">
      {roi && <RoiTiles roi={roi} currency={currency} />}

      <div className="flex items-center justify-between">
        <Eyebrow>Ledger</Eyebrow>
        {!showAdd && editId === null && (
          <Button type="button" variant="ghost" size="sm" icon="plus" onClick={() => setShowAdd(true)}>
            Add entry
          </Button>
        )}
      </div>

      {showAdd && (
        <EntryForm
          currency={currency}
          propertyId={propertyId}
          bookings={bookings}
          bookableProperties={scope}
          onDone={refresh}
        />
      )}

      {isLoading ? (
        <p className="text-sm text-gray-400 py-4 text-center">Loading…</p>
      ) : isError ? (
        <p className="text-sm text-red-500 py-4 text-center">Could not load the ledger.</p>
      ) : entries.length === 0 ? (
        <EmptyState
          title="No entries yet"
          hint="Record the acquisition as an investment to start the ROI clock."
        />
      ) : isMobile ? (
        // On a phone the table ended before the amount, the one thing it is for.
        <ul className="divide-y divide-border border-y border-border">
          {entries.map((e) => (
            <li key={e.id} className="py-2.5">
              {editId === e.id ? form(e) : (
                <>
                  <div className="flex items-baseline gap-3">
                    <p className="min-w-0 flex-1 text-base text-gray-900">{what(e)}</p>
                    {amount(e)}
                  </div>
                  <div className="flex flex-wrap items-center gap-x-3">
                    <p className="min-w-0 grow basis-40 text-sm text-gray-500">
                      {formatDate(e.entry_date)} · {LEDGER_TYPE_LABELS[e.entry_type]}
                      {e.note && ` · ${e.note}`}
                    </p>
                    <div className="flex items-center">{actions(e)}</div>
                  </div>
                </>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <TableWrap>
          <thead>
            <tr>
              {["Date", "Type", "Category", "Amount", "Note", ""].map((h, i) => (
                <Th key={i}>{h}</Th>
              ))}
            </tr>
          </thead>
          <tbody>
            {entries.map((e) => (
              editId === e.id ? (
                <tr key={e.id}>
                  <td colSpan={6} className="px-3 py-2 border-b border-border">{form(e)}</td>
                </tr>
              ) : (
                <tr key={e.id} className="hover:bg-gray-50">
                  <Td className="text-gray-500 whitespace-nowrap">{formatDate(e.entry_date)}</Td>
                  <Td>{LEDGER_TYPE_LABELS[e.entry_type]}</Td>
                  <Td>{what(e)}</Td>
                  <Td>{amount(e)}</Td>
                  <Td className="text-gray-400 max-w-52 truncate" title={e.note ?? undefined}>
                    {e.note ?? ""}
                  </Td>
                  <Td className="text-right whitespace-nowrap">{actions(e)}</Td>
                </tr>
              )
            ))}
          </tbody>
        </TableWrap>
      )}
    </div>
  );
}
