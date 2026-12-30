import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, ChecklistTemplate, Property, RentalChecklistItem } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Badge, Button, Eyebrow, Input } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";
import { hasPrepaidMeter, meterCost } from "@/lib/rentalsFormat";
import { useIndemnityOnline } from "@/lib/useIndemnityOnline";

// Shared completion is the point of these lists (Session 5 concept): every item
// is visible to all three users and completable exactly once — whoever gets
// there first closes it for everyone. Completed items stay visible, greyed out
// with "✓ Done by X · date" (scope-sync 2026-07-20), so nobody wonders why a
// point is missing.

const TODAY_ISO = new Date().toISOString().slice(0, 10);

/** The meter-reading reminders write their value onto the BOOKING (the item is
 *  just the reminder); when start+end+price are present the electricity cost
 *  derives automatically into the property ledger. */
function MeterReadingInline({ booking, property, phase, onSaved }: {
  booking: Booking; property: Property; phase: "start" | "end"; onSaved: () => void;
}) {
  const toast = useToast();
  const [elec, setElec] = useState(booking[`electricity_meter_${phase}`] ?? "");
  const [saving, setSaving] = useState(false);

  const dirty = elec !== (booking[`electricity_meter_${phase}`] ?? "");

  async function save() {
    setSaving(true);
    try {
      await api.put(`/bookings/${booking.id}`, {
        [`electricity_meter_${phase}`]: elec || null,
      });
      toast("Meter reading saved.");
      onSaved();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save the reading.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="mt-1.5 flex items-center gap-3 flex-wrap text-xs text-gray-500">
      <label className="flex items-center gap-1.5">
        Electricity
        <Input
          dense
          fluid
          type="number"
          value={elec}
          onChange={(e) => setElec(e.target.value)}
          className="w-28"
          placeholder="kWh"
        />
      </label>
      {dirty && (
        <button onClick={save} disabled={saving} className="text-accent-600 font-medium hover:underline disabled:opacity-40">
          {saving ? "Saving…" : "Save reading"}
        </button>
      )}
      {phase === "end" && property.electricity_price_per_kwh && (() => {
        const cost = meterCost(booking.electricity_meter_start, elec || null, property.electricity_price_per_kwh);
        return cost ? <span className="text-gray-400">Δ {cost.delta} kWh ≈ R {cost.cost.toFixed(2)}</span> : null;
      })()}
    </div>
  );
}

export function ChecklistItemsList({ items, onChanged, meterContext, emptyText }: {
  items: RentalChecklistItem[];
  onChanged: () => void;
  /** Present on booking checklists: enables the inline meter inputs and, per
   *  attached list, "Remove list". */
  meterContext?: { booking: Booking; property: Property };
  emptyText: string;
}) {
  if (items.length === 0) {
    return <p className="text-sm text-gray-400 py-4 text-center">{emptyText}</p>;
  }

  // Named lists (finetuning round 1): group by the list-name snapshot. With
  // only one group there is nothing to separate — render flat as before.
  // Except on a stay that carries a named list: its header holds "Remove
  // list" (GUEST-COMM-2), and a single list is exactly the old automatic one
  // that most needs it (booking 45: eight open items from before GS-1).
  const groups = new Map<string, RentalChecklistItem[]>();
  for (const item of items) {
    const key = item.group_name ?? GENERAL;
    groups.set(key, [...(groups.get(key) ?? []), item]);
  }
  const bookingId = meterContext?.booking.id;
  const hasNamedList = [...groups.keys()].some((k) => k !== GENERAL);

  if (groups.size > 1 || (bookingId !== undefined && hasNamedList)) {
    return (
      <div className="space-y-4">
        {[...groups.entries()].map(([name, groupItems]) => (
          <div key={name}>
            <div className="flex items-center gap-3 mb-0.5">
              <Eyebrow className="flex-1 min-w-0">
                {name}
                <span className="ml-1.5 font-normal normal-case">
                  {groupItems.filter((i) => i.completed_at).length}/{groupItems.length}
                </span>
              </Eyebrow>
              {bookingId !== undefined && name !== GENERAL
                && groupItems.some((i) => !i.completed_at) && (
                <RemoveListButton bookingId={bookingId} name={name} onRemoved={onChanged} />
              )}
            </div>
            <ItemRows items={groupItems} onChanged={onChanged} meterContext={meterContext} />
          </div>
        ))}
      </div>
    );
  }

  return <ItemRows items={items} onChanged={onChanged} meterContext={meterContext} />;
}

/** Ad-hoc items carry no list name; they group under this label. */
const GENERAL = "General";

/** Takes one attached list off a stay: its open items go, ticked ones stay as
 *  the record (GUEST-COMM-2). Two steps, because it removes several items at
 *  once and there is no undo short of attaching the list again. */
function RemoveListButton({ bookingId, name, onRemoved }: {
  bookingId: number; name: string; onRemoved: () => void;
}) {
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);

  async function remove() {
    setBusy(true);
    try {
      const { data } = await api.delete<{ removed: number; kept_done: number }>(
        `/bookings/${bookingId}/checklists`, { params: { name } },
      );
      toast(
        data.kept_done
          ? `Removed ${data.removed} open item(s); ${data.kept_done} done item(s) stay as the record.`
          : `Removed the list (${data.removed} item(s)).`,
      );
      setConfirming(false);
      onRemoved();
    } catch (err) {
      toast(errorDetail(err, "Could not remove the list."), "error");
    } finally {
      setBusy(false);
    }
  }

  if (!confirming) {
    return (
      <button
        onClick={() => setConfirming(true)}
        className="text-xs text-gray-500 hover:text-red-700 shrink-0"
        title="Remove this list's open items from the stay"
      >
        Remove list
      </button>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 shrink-0">
      <span className="text-xs text-gray-500">Remove its open items?</span>
      <Button size="sm" variant="danger-ghost" onClick={remove} disabled={busy}>
        {busy ? "Removing…" : "Remove"}
      </Button>
      <button
        onClick={() => setConfirming(false)}
        disabled={busy}
        className="text-xs text-gray-500 hover:text-gray-900 disabled:opacity-50"
      >
        Cancel
      </button>
    </span>
  );
}

/** The server's own reason, with the HTTP status when it gives none: "Could
 *  not delete the item." alone left nothing to go on (GUEST-COMM-2, the
 *  booking 45 report whose logs were gone by the time anyone looked). */
function errorDetail(err: unknown, fallback: string): string {
  const response = (err as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
  const detail = response?.data?.detail;
  if (typeof detail === "string") return `${fallback} ${detail}`;
  if (response?.status) return `${fallback} (HTTP ${response.status})`;
  return `${fallback} No answer from the server; check the connection.`;
}

function ItemRows({ items, onChanged, meterContext }: {
  items: RentalChecklistItem[];
  onChanged: () => void;
  meterContext?: { booking: Booking; property: Property };
}) {
  const toast = useToast();
  const [busyId, setBusyId] = useState<number | null>(null);
  const indemnityOnline = useIndemnityOnline();

  async function toggle(item: RentalChecklistItem) {
    setBusyId(item.id);
    try {
      await api.patch(`/checklists/items/${item.id}`, { completed: !item.completed_at });
      onChanged();
    } catch (err) {
      toast(errorDetail(err, "Could not update the item."), "error");
    } finally {
      setBusyId(null);
    }
  }

  async function remove(item: RentalChecklistItem) {
    setBusyId(item.id);
    try {
      await api.delete(`/checklists/items/${item.id}`);
      onChanged();
    } catch (err) {
      // Already gone (a second click, or a list removed in another tab): the
      // refresh shows the truth either way.
      onChanged();
      toast(errorDetail(err, "Could not delete the item."), "error");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <ul className="divide-y divide-gray-50">
      {items.map((item) => {
        const done = Boolean(item.completed_at);
        const overdue = !done && item.due_date !== null && item.due_date < TODAY_ISO;
        // Named kinds, not "anything but generic": GS-1 added two kinds that
        // are not meter readings, and the old test would have put an
        // electricity input on both.
        const isMeterItem = item.kind === "meter_reading_start" || item.kind === "meter_reading_end";
        // completed_by NULL on an indemnity item = the guest's online form
        // ticked it (GS-1), not an unknown user.
        const doneBy = item.kind === "indemnity" && !item.completed_by_user_id
          ? "the guest online"
          : (item.completed_by_name ?? "unknown");
        return (
          <li key={item.id} className={"py-2.5 flex items-start gap-3"}>
            <input
              type="checkbox"
              checked={done}
              disabled={busyId === item.id}
              onChange={() => toggle(item)}
              className="mt-0.5 cursor-pointer"
            />
            <div className="min-w-0 flex-1">
              <p className={`text-sm ${done ? "text-gray-500 line-through" : "text-gray-900"}`}>
                {item.title}
              </p>
              {done ? (
                <p className="text-xs text-emerald-700 mt-0.5">
                  <Icon name="check" inline /> Done by {doneBy} · {formatDate(item.completed_at)}
                </p>
              ) : (
                item.due_date && (
                  <p className={`text-xs mt-0.5 ${overdue ? "text-red-600 font-medium" : "text-gray-400"}`}>
                    Due {formatDate(item.due_date)}{overdue ? ", overdue" : ""}
                  </p>
                )
              )}
              {item.kind === "inventory_check" && (
                <Link
                  to={`/print/inventory/${item.property_id}${item.booking_id ? `?booking=${item.booking_id}` : ""}`}
                  target="_blank"
                  rel="noopener"
                  className="text-xs text-accent-600 hover:underline mt-0.5 inline-block"
                >
                  Print the inventory sheet <Icon name="external" inline />
                </Link>
              )}
              {item.kind === "indemnity" && !done && (
                <p className="text-xs text-gray-400 mt-0.5">
                  {indemnityOnline
                    ? "Ticks itself when the guest's online indemnity arrives. Tick by hand for a paper form."
                    : "Tick when the guest has signed the paper form at check-in."}
                </p>
              )}
              {/* An item from before OWN-ELEC keeps its title and its tick,
                  but asks for no reading once the unit has no meter. */}
              {isMeterItem && meterContext && hasPrepaidMeter(meterContext.property) && !done && (
                <MeterReadingInline
                  booking={meterContext.booking}
                  property={meterContext.property}
                  phase={item.kind === "meter_reading_start" ? "start" : "end"}
                  onSaved={onChanged}
                />
              )}
            </div>
            <button aria-label="Remove entry"
              onClick={() => remove(item)}
              disabled={busyId === item.id}
              className="text-gray-400 hover:text-red-500 text-sm flex-shrink-0"
              title="Delete item"
            >
              <Icon name="close" inline />
            </button>
          </li>
        );
      })}
    </ul>
  );
}

/** One standalone list of the property (maintenance, amenities): master items
 *  live in the template; a ROUND materialises them as tickable items. The round
 *  belongs to THIS property (propertyId), even for a "Default — all properties"
 *  template that runs on every property. */
function StandaloneListCard({ template, propertyId, hasOpenRound, onStarted }: {
  template: ChecklistTemplate; propertyId: number; hasOpenRound: boolean; onStarted: () => void;
}) {
  const toast = useToast();
  const [due, setDue] = useState("");
  const [starting, setStarting] = useState(false);

  async function startRound() {
    setStarting(true);
    try {
      await api.post(`/properties/${propertyId}/checklist/rounds`, {
        template_id: template.id,
        due_date: due || null,
      });
      setDue("");
      toast(`Round of "${template.name}" started.`);
      onStarted();
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status;
      toast(
        status === 409
          ? "A round of this list is still open; finish it first."
          : "Could not start the round.",
        "error",
      );
    } finally {
      setStarting(false);
    }
  }

  return (
    <div className="bg-gray-50 border border-gray-100 rounded-xl p-3 space-y-1.5">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-sm font-medium text-gray-800">{template.name}</span>
        {template.recurrence_months !== null && (
          <Badge tone="info">
            every {template.recurrence_months} month{template.recurrence_months !== 1 ? "s" : ""}
          </Badge>
        )}
        <span className="ml-auto flex items-center gap-2">
          {hasOpenRound ? (
            <span className="text-xs text-gray-400">Round open; see below</span>
          ) : (
            <>
              <Input
                dense
                type="date"
                value={due}
                onChange={(e) => setDue(e.target.value)}
                title="Due date of the round (optional)"
              />
              <button
                onClick={startRound}
                disabled={starting}
                className="text-xs text-accent-500 font-medium hover:underline disabled:opacity-40"
              >
                {starting ? "Starting…" : "Start round"}
              </button>
            </>
          )}
        </span>
      </div>
      <p className="text-xs text-gray-400">
        {template.items.length > 0
          ? template.items.map((i) => i.title).join(" · ")
          : "No items yet; edit the list under Checklist templates."}
      </p>
      {template.recurrence_months !== null && (
        <p className="text-xs text-gray-400">
          Once a round is fully completed, the next one starts automatically.
        </p>
      )}
    </div>
  );
}

/** Standalone property checklists (maintenance, amenities, ad-hoc) —
 *  booking-bound items live on their booking's detail page. */
export default function ChecklistTab({ propertyId }: { propertyId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [title, setTitle] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [adding, setAdding] = useState(false);

  // This GET also materialises due recurring rounds (lazy, backend-side).
  const { data: items = [], isLoading, isError } = useQuery<RentalChecklistItem[]>({
    queryKey: ["property-checklist", propertyId],
    queryFn: () =>
      api.get(`/properties/${propertyId}/checklist`, { params: { standalone_only: true } })
        .then((r) => r.data),
  });

  // Fetch ALL templates (no property filter): a "Default — all properties"
  // standalone list has property_id NULL and must show on every property —
  // filtering the query by property_id excluded them (the operator’s find 2026-07-23:
  // "Test Template" was a default standalone and appeared nowhere).
  const { data: templates = [] } = useQuery<ChecklistTemplate[]>({
    queryKey: ["checklist-templates"],
    queryFn: () => api.get("/checklists/templates").then((r) => r.data),
  });
  // Property-specific standalone lists + defaults, minus any default whose name
  // a property-specific list already shadows (same name → the specific one wins).
  const ownNames = new Set(
    templates.filter((t) => t.kind === "standalone" && t.property_id === propertyId).map((t) => t.name),
  );
  const standaloneLists = templates.filter(
    (t) =>
      t.kind === "standalone" &&
      (t.property_id === propertyId || (t.property_id === null && !ownNames.has(t.name))),
  );

  function refresh() {
    qc.invalidateQueries({ queryKey: ["property-checklist", propertyId] });
  }

  function hasOpenRound(listName: string): boolean {
    return items.some((i) => i.group_name === listName && !i.completed_at);
  }

  async function addItem() {
    if (!title.trim()) return;
    setAdding(true);
    try {
      await api.post(`/properties/${propertyId}/checklist`, {
        title: title.trim(),
        due_date: dueDate || null,
      });
      setTitle("");
      setDueDate("");
      refresh();
    } catch {
      toast("Could not add the item.", "error");
    } finally {
      setAdding(false);
    }
  }

  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <Eyebrow>Lists</Eyebrow>
          <Link to="/rentals/templates" className="text-xs text-accent-500 hover:underline">
            Manage lists →
          </Link>
        </div>
        {standaloneLists.length === 0 ? (
          <p className="text-sm text-gray-400">
            No standalone lists here yet; create one (maintenance, amenities, inventory) under{" "}
            <Link to="/rentals/templates" className="text-accent-500 underline">Checklist templates</Link>{" "}
            with type <span className="font-medium">Standalone list</span> (a booking-flow template
            attaches to each stay instead, not here). Pick this property or "Default" to show it here.
          </p>
        ) : (
          standaloneLists.map((t) => (
            <StandaloneListCard
              key={t.id}
              template={t}
              propertyId={propertyId}
              hasOpenRound={hasOpenRound(t.name)}
              onStarted={refresh}
            />
          ))
        )}
      </div>

      <div className="flex items-end gap-2 flex-wrap">
        <div className="flex-1 min-w-52">
          <label className="block text-xs text-gray-500 mb-1">New item</label>
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") addItem(); }}
            placeholder="e.g. Service the geyser"
          />
        </div>
        <div>
          <label className="block text-xs text-gray-500 mb-1">Due (optional)</label>
          <Input
            fluid
            type="date"
            value={dueDate}
            onChange={(e) => setDueDate(e.target.value)}
          />
        </div>
        <Button variant="primary" onClick={addItem} disabled={adding || !title.trim()}>
          Add
        </Button>
      </div>
      <p className="text-xs text-gray-400">
        Shared checklist; whoever completes an item first closes it for everyone. Items tied to a stay
        live on the booking itself.
      </p>

      {isLoading ? (
        <p className="text-sm text-gray-400 py-4 text-center">Loading…</p>
      ) : isError ? (
        <p className="text-sm text-red-500 py-4 text-center">Could not load the checklist.</p>
      ) : (
        <ChecklistItemsList
          items={items}
          onChanged={refresh}
          emptyText="No standalone items; add maintenance points above."
        />
      )}
    </div>
  );
}
