import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { BookingImport, BookingImportStatus, Property } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import { Badge, Button, Card, CardBody, EmptyState, Segmented, Select } from "@/components/ui";
import { formatDate, formatDateTime } from "@/lib/staffFormat";

/** NightsBridge booking mails (GS-1 review round, 2026-10-08).
 *
 *  Every "Booking for tenant B …" and "Cancellation of Booking ID …" mail in
 *  info@tenant B becomes a booking change on its own. This page shows what
 *  became of each mail, and the few the ERP could not settle: a unit name it
 *  does not know, or a cancellation of a stay it never saw. */

type View = "review" | "all";

const STATUS_TONE: Record<BookingImportStatus, "success" | "warning" | "danger" | "neutral" | "info"> = {
  created: "success",
  merged: "success",
  updated: "info",
  cancelled: "neutral",
  unmatched: "warning",
  unreadable: "danger",
  dismissed: "neutral",
};

const STATUS_LABEL: Record<BookingImportStatus, string> = {
  created: "Booking created",
  merged: "Completed existing entry",
  updated: "Booking updated",
  cancelled: "Booking cancelled",
  unmatched: "Needs you",
  unreadable: "Unreadable",
  dismissed: "Dismissed",
};

function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

function ResolveControl({ row, units, onDone }: {
  row: BookingImport; units: Property[]; onDone: () => void;
}) {
  const toast = useToast();
  const [unit, setUnit] = useState("");

  async function patch(body: Record<string, unknown>, okText: string) {
    try {
      await api.patch(`/booking-imports/${row.id}`, body);
      toast(okText);
      onDone();
    } catch (err) {
      toast(errorText(err, "Could not update."), "error");
    }
  }

  return (
    <div className="flex items-center gap-2 flex-wrap">
      {row.kind === "new" && row.status === "unmatched" && (
        <>
          <Select dense value={unit} onChange={(e) => setUnit(e.target.value)} aria-label="Unit">
            <option value="">Choose the unit…</option>
            {units.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </Select>
          <Button size="sm" variant="primary" disabled={!unit}
            onClick={() => patch(
              { property_id: Number(unit) },
              row.room_name
                ? `Booking saved. Mails for “${row.room_name}” now find this unit on their own.`
                : "Booking saved.",
            )}>
            Save to this unit
          </Button>
        </>
      )}
      {row.status === "dismissed" ? (
        <Button size="sm" onClick={() => patch({ reopen: true }, "Reopened and applied again.")}>
          Reopen
        </Button>
      ) : (
        <Button size="sm" variant="ghost" onClick={() => patch({ dismiss: true }, "Dismissed.")}>
          Dismiss
        </Button>
      )}
    </div>
  );
}

export default function BookingMailsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const view = (params.get("view") as View) ?? "review";
  const { data, isLoading } = useQuery<BookingImport[]>({
    queryKey: ["booking-imports", view],
    queryFn: () => api.get("/booking-imports", { params: { status: view } }).then((r) => r.data),
  });
  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });
  const units = properties.filter((p) => p.child_ids.length === 0 && p.is_active);

  function refresh() {
    qc.invalidateQueries({ queryKey: ["booking-imports"] });
    qc.invalidateQueries({ queryKey: ["bookings"] });
  }

  async function scan() {
    try {
      const res = await api.post("/booking-imports/scan");
      toast(res.data.new ? `${res.data.new} new booking mail(s) read.` : "No new booking mails.");
      refresh();
    } catch (err) {
      toast(errorText(err, "Could not read the mailbox."), "error");
    }
  }

  return (
    <RentalsShell actions={<Button size="sm" onClick={scan}>Check mailbox now</Button>}>
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <Segmented<View>
          value={view}
          onChange={(v) => setParams((p) => { if (v === "review") p.delete("view"); else p.set("view", v); return p; })}
          options={[
            { value: "review", label: "Needs you" },
            { value: "all", label: "All" },
          ]}
        />
        <p className="text-xs text-gray-400">
          NightsBridge booking and cancellation mails in the synced company mailboxes, read every ten minutes.
        </p>
      </div>
      <Card>
        <CardBody>
          <p className="text-xs text-gray-500">
            A new booking mail creates the booking, or completes an existing entry with the same unit and
            dates. A cancellation mail cancels the booking with the same NightsBridge ID. The unit is found
            by the room name in the mail: the unit's own name, or a NightsBridge name saved on the unit.
            Choosing the unit here saves that name. Anything the ERP cannot settle on its own waits here,
            and the team gets one mail about it.
          </p>
        </CardBody>
      </Card>

      {isLoading || !data ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : data.length === 0 ? (
        <Card>
          <CardBody>
            <EmptyState
              title={view === "review" ? "Nothing waiting" : "No booking mails yet"}
              hint={view === "review" ? "Every booking mail has been turned into its booking." : undefined}
            />
          </CardBody>
        </Card>
      ) : (
        <div className="space-y-3">
          {data.map((r) => (
            <Card key={r.id}>
              <CardBody>
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-sm font-medium text-gray-900">
                        {r.kind === "cancel" ? "Cancellation" : "Booking"} · {r.guest_name ?? "Unknown guest"}
                      </span>
                      <Badge tone={STATUS_TONE[r.status]}>{STATUS_LABEL[r.status]}</Badge>
                    </div>
                    <p className="text-xs text-gray-500 mt-1">
                      {r.property_name ?? r.room_name ?? "Unknown unit"}
                      {r.arrival && <> · {formatDate(r.arrival)}</>}
                      {r.departure && <> to {formatDate(r.departure)}</>}
                      {r.adults != null && <> · {r.adults} adult(s)</>}
                      {r.total_amount && <> · R {r.total_amount}</>}
                    </p>
                    <p className="text-xs text-gray-400 mt-0.5">
                      {r.nb_ref ?? "no NightsBridge ID"}
                      {r.source_label && <> · {r.source_label}</>}
                      {r.ota_ref && <> {r.ota_ref}</>}
                      {" · read "}{formatDateTime(r.created_at)}
                    </p>
                    {r.error && <p className="text-xs text-amber-700 mt-1">{r.error}</p>}
                  </div>
                  <div className="flex items-center gap-3 flex-wrap">
                    {r.booking_id && (
                      <Link to={`/rentals/bookings/${r.booking_id}`} className="text-xs text-accent-600 hover:underline">
                        Booking <Icon name="external" inline />
                      </Link>
                    )}
                    {r.mail_id && (
                      <Link to={`/mail?mail=${r.mail_id}`} className="text-xs text-accent-600 hover:underline">
                        Mail <Icon name="external" inline />
                      </Link>
                    )}
                  </div>
                </div>
                {(r.status === "unmatched" || r.status === "unreadable"
                  || (r.status === "dismissed" && r.booking_id === null)) && (
                  <div className="mt-3">
                    <ResolveControl row={r} units={units} onDone={refresh} />
                  </div>
                )}
              </CardBody>
            </Card>
          ))}
        </div>
      )}
    </RentalsShell>
  );
}
