import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InventoryLine, Property, PropertyInventory } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Button, Card, CardBody, CardHeader, EmptyState, Input, Select } from "@/components/ui";

/** A unit's inventory list (GS-1): master data, grouped by topic, printed as
 *  an A4 checklist at every check-out. Edited here as one list and saved as a
 *  whole; the ORDER on screen is the order on paper. */

type Row = InventoryLine & { key: string };

let keySeq = 0;
const nextKey = () => `row-${++keySeq}`;

function toRows(lines: InventoryLine[]): Row[] {
  return lines.map((l) => ({ ...l, quantity: l.quantity ?? "", key: nextKey() }));
}

/** Sections in the order of their first row. */
function groupRows(rows: Row[]): { section: string; rows: Row[] }[] {
  const order: string[] = [];
  const map = new Map<string, Row[]>();
  for (const r of rows) {
    if (!map.has(r.section)) {
      map.set(r.section, []);
      order.push(r.section);
    }
    map.get(r.section)!.push(r);
  }
  return order.map((section) => ({ section, rows: map.get(section)! }));
}

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

export default function InventoryTab({ property }: { property: Property }) {
  const qc = useQueryClient();
  const toast = useToast();
  const key = ["property-inventory", property.id];
  const { data } = useQuery<PropertyInventory>({
    queryKey: key,
    queryFn: () => api.get(`/properties/${property.id}/inventory`).then((r) => r.data),
  });
  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });

  const [rows, setRows] = useState<Row[] | null>(null);
  const [saving, setSaving] = useState(false);
  const [copyFrom, setCopyFrom] = useState("");
  const [newSection, setNewSection] = useState("");

  useEffect(() => {
    if (data) setRows(toRows(data.items));
  }, [data]);

  const savedJson = useMemo(
    () => JSON.stringify((data?.items ?? []).map((i) => [i.section, i.name, i.quantity ?? ""])),
    [data],
  );
  const dirty = rows !== null
    && JSON.stringify(rows.map((r) => [r.section, r.name, r.quantity ?? ""])) !== savedJson;

  // Only bookable units carry a list; a building has none.
  const otherUnits = properties.filter((p) => p.id !== property.id && p.child_ids.length === 0);

  if (!data || rows === null) return <p className="text-sm text-gray-400">Loading…</p>;

  function update(rowKey: string, patch: Partial<InventoryLine>) {
    setRows((rs) => (rs ?? []).map((r) => (r.key === rowKey ? { ...r, ...patch } : r)));
  }
  function remove(rowKey: string) {
    setRows((rs) => (rs ?? []).filter((r) => r.key !== rowKey));
  }
  function move(rowKey: string, delta: -1 | 1) {
    setRows((rs) => {
      const list = [...(rs ?? [])];
      const i = list.findIndex((r) => r.key === rowKey);
      const section = list[i].section;
      // Step to the next row of the SAME section; sections keep their place.
      let j = i + delta;
      while (j >= 0 && j < list.length && list[j].section !== section) j += delta;
      if (j < 0 || j >= list.length) return list;
      [list[i], list[j]] = [list[j], list[i]];
      return list;
    });
  }
  function addItem(section: string) {
    setRows((rs) => {
      const list = [...(rs ?? [])];
      let last = -1;
      list.forEach((r, i) => { if (r.section === section) last = i; });
      const row: Row = { section, name: "", quantity: "", key: nextKey() };
      list.splice(last + 1, 0, row);
      return list;
    });
  }
  function renameSection(from: string, to: string) {
    setRows((rs) => (rs ?? []).map((r) => (r.section === from ? { ...r, section: to } : r)));
  }
  function addSection() {
    const name = newSection.trim();
    if (!name) return;
    setRows((rs) => [...(rs ?? []), { section: name, name: "", quantity: "", key: nextKey() }]);
    setNewSection("");
  }

  async function save() {
    const items = (rows ?? [])
      .filter((r) => r.name.trim())
      .map((r) => ({ section: r.section.trim() || "General", name: r.name.trim(), quantity: r.quantity?.trim() || null }));
    setSaving(true);
    try {
      const res = await api.put(`/properties/${property.id}/inventory`, { items });
      qc.setQueryData(key, res.data);
      toast("Inventory saved.");
    } catch (err) {
      toast(errorText(err, "Could not save the inventory."), "error");
    } finally {
      setSaving(false);
    }
  }

  async function copy() {
    if (!copyFrom) return;
    try {
      const res = await api.post(`/properties/${property.id}/inventory/copy`, {
        from_property_id: Number(copyFrom),
      });
      qc.setQueryData(key, res.data);
      toast("Inventory copied. Adjust it to this unit and save.");
    } catch (err) {
      toast(errorText(err, "Could not copy."), "error");
    }
  }

  const groups = groupRows(rows);
  const savedCount = data.items.length;

  if (rows.length === 0) {
    return (
      <Card>
        <CardBody>
          <EmptyState
            title="No inventory list for this unit yet"
            hint="The list is printed as an A4 checklist at every check-out. Start from an existing list and adjust it."
          />
          <div className="flex flex-wrap justify-center gap-3">
            <Button variant="primary" onClick={() => setRows(toRows(data.suggestion))}>
              Start from the {data.suggestion_label}
            </Button>
            {otherUnits.length > 0 && (
              <div className="flex items-center gap-2">
                <Select dense value={copyFrom} onChange={(e) => setCopyFrom(e.target.value)} aria-label="Copy from unit">
                  <option value="">Copy from unit…</option>
                  {otherUnits.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                </Select>
                <Button size="sm" onClick={copy} disabled={!copyFrom}>Copy</Button>
              </div>
            )}
            <Button variant="ghost" onClick={() => setRows([{ section: "Kitchen", name: "", quantity: "", key: nextKey() }])}>
              Start empty
            </Button>
          </div>
        </CardBody>
      </Card>
    );
  }

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader
          title="Inventory"
          subtitle={
            savedCount
              ? `${savedCount} items in ${groupRows(toRows(data.items)).length} sections. Printed at every check-out.`
              : "Not saved yet."
          }
          actions={
            <>
              {savedCount > 0 && (
                <Link
                  to={`/print/inventory/${property.id}`}
                  className="text-sm text-accent-600 hover:underline"
                  target="_blank"
                  rel="noopener"
                >
                  Print sheet <Icon name="external" inline />
                </Link>
              )}
              <Button variant="primary" size="sm" onClick={save} disabled={!dirty || saving}>
                {saving ? "Saving…" : "Save inventory"}
              </Button>
            </>
          }
        />
        {dirty && (
          <CardBody>
            <p className="text-xs text-amber-700">Unsaved changes. The print sheet shows the saved list.</p>
          </CardBody>
        )}
      </Card>

      {groups.map((g, idx) => (
        // Keyed by position, not by name: renaming would remount the card
        // on every keystroke and the field would lose focus.
        <Card key={`section-${idx}`}>
          <CardBody>
            <div className="flex items-center gap-2 mb-3">
              <Input
                value={g.section}
                onChange={(e) => renameSection(g.section, e.target.value)}
                aria-label="Section name"
                className="font-medium"
              />
            </div>
            <ul className="space-y-2">
              {g.rows.map((r) => (
                <li key={r.key} className="flex flex-wrap sm:flex-nowrap items-center gap-2">
                  <Input
                    fluid
                    // Full row on a phone: five controls in 340px left the name two
                    // letters wide (measured in the browser; the audit does not see it).
                    className="basis-full sm:basis-auto sm:flex-1 min-w-0"
                    value={r.name}
                    placeholder="Item"
                    aria-label="Item"
                    onChange={(e) => update(r.key, { name: e.target.value })}
                  />
                  <Input
                    fluid
                    className="w-20 sm:w-28"
                    value={r.quantity ?? ""}
                    placeholder="Qty"
                    aria-label="Quantity"
                    onChange={(e) => update(r.key, { quantity: e.target.value })}
                  />
                  <Button variant="ghost" size="sm" onClick={() => move(r.key, -1)} aria-label="Move up"><Icon name="up" inline /></Button>
                  <Button variant="ghost" size="sm" onClick={() => move(r.key, 1)} aria-label="Move down"><Icon name="down" inline /></Button>
                  <Button variant="danger-ghost" size="sm" onClick={() => remove(r.key)} aria-label="Remove item"><Icon name="close" inline /></Button>
                </li>
              ))}
            </ul>
            <Button icon="plus" variant="ghost" size="sm" className="mt-2" onClick={() => addItem(g.section)}>
              Add item
            </Button>
          </CardBody>
        </Card>
      ))}

      <Card>
        <CardBody>
          <div className="flex items-center gap-2">
            <Input
              fluid
              className="flex-1 min-w-0"
              value={newSection}
              placeholder="New section, e.g. Laundry"
              aria-label="New section"
              onChange={(e) => setNewSection(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") addSection(); }}
            />
            <Button size="sm" onClick={addSection} disabled={!newSection.trim()}>Add section</Button>
          </div>
        </CardBody>
      </Card>
    </div>
  );
}
