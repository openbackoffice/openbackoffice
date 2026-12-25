import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RoomAlias } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Badge, Button, Input } from "@/components/ui";

/** RENT-MAIL-1 (2026-10-14): the names NightsBridge uses for this unit.
 *
 *  A booking mail names the room, never an id ("allocated to: Double Storey
 *  Cottage"). When the unit is renamed here, the mail no longer finds it; an
 *  alias keeps it found. Learned automatically when somebody chooses the unit
 *  for a waiting booking mail, and editable here so a wrong choice can be
 *  undone. */
export default function NightsBridgeNames({ propertyId, unitName }: { propertyId: number; unitName: string }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const key = ["room-aliases", propertyId];
  const { data: aliases = [] } = useQuery<RoomAlias[]>({
    queryKey: key,
    queryFn: () => api.get("/booking-imports/aliases", { params: { property_id: propertyId } }).then((r) => r.data),
  });

  function errorText(err: unknown, fallback: string): string {
    const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
    return typeof detail === "string" ? detail : fallback;
  }

  async function add() {
    if (!name.trim() || busy) return;
    setBusy(true);
    try {
      await api.post("/booking-imports/aliases", { property_id: propertyId, name: name.trim() });
      setName("");
      await qc.invalidateQueries({ queryKey: key });
      toast("Saved. Booking mails with this room name now land on this unit.", "success");
    } catch (err) {
      toast(errorText(err, "Could not save the name."), "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove(alias: RoomAlias) {
    try {
      await api.delete(`/booking-imports/aliases/${alias.id}`);
      await qc.invalidateQueries({ queryKey: key });
      toast(`Removed "${alias.name}".`, "success");
    } catch (err) {
      toast(errorText(err, "Could not remove the name."), "error");
    }
  }

  return (
    <div className="space-y-3">
      <SectionHeading title="NightsBridge names" />
      <p className="text-xs text-gray-500">
        Booking mails name the room as NightsBridge calls it. They find this unit by “{unitName}”
        and by any name listed here. Choosing this unit for a waiting booking mail adds its name
        automatically.
      </p>
      {aliases.length === 0 ? (
        <p className="text-sm text-gray-400">No other names yet.</p>
      ) : (
        <ul className="flex flex-wrap gap-2">
          {aliases.map((a) => (
            <li
              key={a.id}
              className="flex items-center gap-2 rounded-lg border border-border bg-card-raised pl-3 pr-1 py-1"
            >
              <span className="text-sm text-gray-900">{a.name}</span>
              {a.origin === "learned" && <Badge tone="neutral">learned</Badge>}
              <Button size="sm" variant="ghost" onClick={() => remove(a)} aria-label={`Remove ${a.name}`}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex items-center gap-2 flex-wrap">
        <Input
          dense
          fluid
          className="w-64 max-w-full"
          value={name}
          placeholder="Room name in NightsBridge"
          aria-label="Room name in NightsBridge"
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") add(); }}
        />
        <Button size="sm" onClick={add} disabled={!name.trim() || busy}>
          Add name
        </Button>
      </div>
    </div>
  );
}
