import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { ChecklistAnchor, ChecklistItemKind, ChecklistTemplate, ChecklistTemplateKind, Property } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import { Badge, Button, Card, EmptyState, Input, Select, TEXT_ACTION } from "@/components/ui";
import { CHECKLIST_ANCHOR_LABELS, CHECKLIST_KIND_LABELS } from "@/lib/rentalsFormat";

// Admin-only (matching the backend gates): templates describe the recurring
// flow around a guest stay — items carry a relative due point (anchor + offset)
// so the operator maintains the schedule himself. Instances are snapshots: changing a
// template never rewrites already-created checklists.

interface ItemDraft {
  title: string;
  kind: ChecklistItemKind;
  anchor: "" | ChecklistAnchor;
  offset_days: string;
  sort_order: number;
}

function toDrafts(t: ChecklistTemplate): ItemDraft[] {
  return t.items.map((i) => ({
    title: i.title,
    kind: i.kind,
    anchor: i.anchor ?? "",
    offset_days: String(i.offset_days),
    sort_order: i.sort_order,
  }));
}

function describeDue(anchor: "" | ChecklistAnchor, offsetDays: string): string {
  if (!anchor) return "no due date";
  const n = Number(offsetDays) || 0;
  const base = CHECKLIST_ANCHOR_LABELS[anchor];
  if (n === 0) return `on ${base}`;
  const days = `${Math.abs(n)} day${Math.abs(n) !== 1 ? "s" : ""}`;
  return n < 0 ? `${days} before ${base}` : `${days} after ${base}`;
}

function TemplateEditor({ template, properties, onDone }: {
  /** null = create a new template */
  template: ChecklistTemplate | null;
  properties: Property[];
  onDone: () => void;
}) {
  const toast = useToast();
  const [name, setName] = useState(template?.name ?? "");
  const [propertyId, setPropertyId] = useState<string>(
    template?.property_id != null ? String(template.property_id) : "",
  );
  const [kind, setKind] = useState<ChecklistTemplateKind>(template?.kind ?? "booking");
  const [recurrence, setRecurrence] = useState(
    template?.recurrence_months != null ? String(template.recurrence_months) : "",
  );
  const [items, setItems] = useState<ItemDraft[]>(template ? toDrafts(template) : []);
  const [saving, setSaving] = useState(false);

  function patchItem(idx: number, patch: Partial<ItemDraft>) {
    setItems((list) => list.map((it, i) => (i === idx ? { ...it, ...patch } : it)));
  }

  function addItem() {
    setItems((list) => [
      ...list,
      { title: "", kind: "generic", anchor: "", offset_days: "0", sort_order: list.length * 10 },
    ]);
  }

  async function save() {
    setSaving(true);
    try {
      const payload = {
        name: name.trim(),
        property_id: propertyId ? Number(propertyId) : null,
        kind,
        recurrence_months: kind === "standalone" && recurrence ? Number(recurrence) : null,
        items: items
          .filter((i) => i.title.trim())
          .map((i) => ({
            title: i.title.trim(),
            kind: i.kind,
            // Anchors are a booking concept — never sent for standalone lists.
            anchor: kind === "booking" ? (i.anchor || null) : null,
            offset_days: kind === "booking" ? Number(i.offset_days) || 0 : 0,
            sort_order: i.sort_order,
          })),
      };
      if (template) {
        await api.put(`/checklists/templates/${template.id}`, payload);
        toast("Template saved; existing checklists stay as they are.");
      } else {
        await api.post("/checklists/templates", payload);
        toast("Template created.");
      }
      onDone();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save the template.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="bg-gray-50 border border-gray-100 rounded-xl p-4 space-y-3">
      <div className="flex items-end gap-3 flex-wrap">
        <div className="flex-1 min-w-52">
          <label className="block text-xs text-gray-500 mb-1">Template name *</label>
          <Input value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="max-w-full">
          <label className="block text-xs text-gray-500 mb-1">Applies to</label>
          {/* Both kinds support a default: a "Default — all properties"
              standalone list shows on every property's Checklist tab (fix
              2026-07-23 — before, defaults appeared nowhere). */}
          <Select fluid className="max-w-full" value={propertyId} onChange={(e) => setPropertyId(e.target.value)}>
            <option value="">
              {kind === "booking"
                ? "Default (all properties without their own)"
                : "Default (all properties)"}
            </option>
            {properties.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
        </div>
        <div className="max-w-full">
          <label className="block text-xs text-gray-500 mb-1">Type</label>
          <Select fluid className="max-w-full" value={kind} onChange={(e) => setKind(e.target.value as ChecklistTemplateKind)}>
            <option value="booking">Booking flow (runs per stay)</option>
            <option value="standalone">Standalone list (rounds)</option>
          </Select>
        </div>
        {kind === "standalone" && (
          <div>
            <label className="block text-xs text-gray-500 mb-1">Repeat every (months)</label>
            <Input
              fluid
              type="number"
              min="1"
              value={recurrence}
              onChange={(e) => setRecurrence(e.target.value)}
              placeholder="none"
              className="w-28"
              title="Empty = no recurrence (e.g. an amenities list started on demand)"
            />
          </div>
        )}
      </div>
      {kind === "standalone" && (
        <p className="text-xs text-gray-400">
          A standalone list (maintenance, amenities, inventory) shows on the property's Checklist tab,
          where you start a round to tick it off; "Default" shows it on every property. A booking flow
          instead attaches to each guest stay. With an interval set, the next round starts automatically
          once the previous one is fully completed.
        </p>
      )}

      <div className="space-y-2">
        {items.map((item, idx) => (
          <div key={idx} className="flex items-center gap-2 flex-wrap">
            <Input
              fluid
              value={item.title}
              onChange={(e) => patchItem(idx, { title: e.target.value })}
              placeholder="Item title"
              className="flex-1 min-w-44"
            />
            <Select
              fluid
              className="max-w-full"
              value={item.kind}
              onChange={(e) => patchItem(idx, { kind: e.target.value as ChecklistItemKind })}
              title="Meter-reading items offer the reading input right on the checklist"
            >
              {(Object.keys(CHECKLIST_KIND_LABELS) as ChecklistItemKind[]).map((k) => (
                <option key={k} value={k}>{CHECKLIST_KIND_LABELS[k]}</option>
              ))}
            </Select>
            {kind === "booking" && (
              <>
                <Select
                  fluid
                  value={item.anchor}
                  onChange={(e) => patchItem(idx, { anchor: e.target.value as "" | ChecklistAnchor })}
                >
                  <option value="">No due date</option>
                  <option value="check_in">Relative to check-in</option>
                  <option value="check_out">Relative to check-out</option>
                </Select>
                {item.anchor && (
                  <Input
                    fluid
                    type="number"
                    value={item.offset_days}
                    onChange={(e) => patchItem(idx, { offset_days: e.target.value })}
                    className="w-20"
                    title="Days offset; negative means before the anchor day"
                  />
                )}
                <span className="text-xs text-gray-400 min-w-32">{describeDue(item.anchor, item.offset_days)}</span>
              </>
            )}
            <button aria-label="Remove item"
              onClick={() => setItems((list) => list.filter((_, i) => i !== idx))}
              className="text-gray-400 hover:text-red-500 text-sm"
              title="Remove item"
            >
              <Icon name="close" inline />
            </button>
          </div>
        ))}
        <Button type="button" variant="ghost" size="sm" icon="plus" onClick={addItem}>Add item</Button>
      </div>

      <div className="flex justify-end gap-2 pt-2 border-t border-gray-100">
        <Button variant="ghost" onClick={onDone}>Cancel</Button>
        <Button variant="primary" onClick={save} disabled={saving || !name.trim()}>
          {saving ? "Saving…" : "Save template"}
        </Button>
      </div>
    </div>
  );
}

export default function TemplatesPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [editingId, setEditingId] = useState<number | "new" | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null);

  // Open to all users since the test round 2026-07-23 (#31) — a colleague and
  // a colleague maintain checklists too.
  const { data: templates = [], isLoading, isError } = useQuery<ChecklistTemplate[]>({
    queryKey: ["checklist-templates"],
    queryFn: () => api.get("/checklists/templates").then((r) => r.data),
  });

  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });

  const propertyName = (id: number | null) =>
    id === null ? null : properties.find((p) => p.id === id)?.name ?? `#${id}`;

  function refresh() {
    setEditingId(null);
    qc.invalidateQueries({ queryKey: ["checklist-templates"] });
  }

  async function seedDefaults() {
    try {
      await api.post("/checklists/templates/seed-defaults");
      toast("Default template seeded.");
      refresh();
    } catch {
      toast("Could not seed the defaults.", "error");
    }
  }

  async function removeTemplate(id: number) {
    try {
      await api.delete(`/checklists/templates/${id}`);
      toast("Template deleted; existing checklists stay as they are.");
      setConfirmDeleteId(null);
      refresh();
    } catch {
      toast("Could not delete the template.", "error");
    }
  }

  return (
    <RentalsShell
      actions={
        <>
          {templates.length === 0 && !isLoading && (
            <Button onClick={seedDefaults}>Seed default template</Button>
          )}
          {editingId === null && (
            <Button icon="plus" variant="primary" onClick={() => setEditingId("new")}>New template</Button>
          )}
        </>
      }
    >
      <p className="text-xs text-gray-400">
        Templates generate each booking's checklist at creation; items get due dates from their anchor
        (e.g. −2 = two days before check-in). A property-specific template wins over the default. Changing
        a template never rewrites checklists that already exist.
      </p>

      {editingId === "new" && (
        <TemplateEditor template={null} properties={properties} onDone={refresh} />
      )}

      {isLoading ? (
        <p className="text-sm text-gray-400 py-8 text-center">Loading…</p>
      ) : isError ? (
        <p className="text-sm text-red-500 py-8 text-center">Could not load templates.</p>
      ) : templates.length === 0 && editingId !== "new" ? (
        <EmptyState title="No templates yet" hint="Seed the default or create one." />
      ) : (
        <div className="space-y-3">
          {templates.map((t) =>
            editingId === t.id ? (
              <TemplateEditor key={t.id} template={t} properties={properties} onDone={refresh} />
            ) : (
              <Card key={t.id} className="p-4 space-y-2">
                <div className="flex items-center gap-2 flex-wrap">
                  <h2 className="text-sm font-semibold text-gray-900">{t.name}</h2>
                  <Badge tone="neutral">
                    {propertyName(t.property_id) ?? "Default (all properties)"}
                  </Badge>
                  {t.kind === "standalone" ? (
                    /* Violet says "standalone" here; it is not one of the Badge
                       tones, so the chip mirrors Badge's base classes by hand. */
                    <span className="inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs font-medium text-violet-700 bg-violet-50 border-violet-200">
                      {`Standalone list${t.recurrence_months != null ? ` · every ${t.recurrence_months} mo` : ""}`}
                    </span>
                  ) : (
                    <Badge tone="success">Booking flow</Badge>
                  )}
                  <span className="ml-auto flex items-center gap-3">
                    <button onClick={() => setEditingId(t.id)} className={TEXT_ACTION}>Edit</button>
                    {confirmDeleteId === t.id ? (
                      <span className="flex gap-1">
                        <Button size="sm" variant="danger" onClick={() => removeTemplate(t.id)}>Confirm delete</Button>
                        <Button size="sm" variant="ghost" onClick={() => setConfirmDeleteId(null)}>Cancel</Button>
                      </span>
                    ) : (
                      <Button size="sm" variant="ghost" onClick={() => setConfirmDeleteId(t.id)}>Delete…</Button>
                    )}
                  </span>
                </div>
                {t.items.length === 0 ? (
                  <EmptyState compact title="No items on this list yet." />
                ) : (
                  <ul className="text-sm text-gray-600 space-y-1">
                    {t.items.map((i) => (
                      <li key={i.id} className="flex gap-2">
                        <span className="mt-2 h-1 w-1 flex-shrink-0 rounded-full bg-gray-300" />
                        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2">
                          <span className="min-w-0 break-words">{i.title}</span>
                          {i.kind !== "generic" && (
                            <Badge tone="info">{CHECKLIST_KIND_LABELS[i.kind]}</Badge>
                          )}
                          {t.kind === "booking" && (
                            <span className="text-xs text-gray-400 md:ml-auto">
                              {describeDue(i.anchor ?? "", String(i.offset_days))}
                            </span>
                          )}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            ),
          )}
        </div>
      )}
    </RentalsShell>
  );
}
