import { useState } from "react";
import { api } from "@/lib/api";
import { saveBlob } from "@/lib/blobFile";
import { useToast } from "@/components/Toast";
import { Button, Field, Input, Modal, Segmented } from "@/components/ui";
import { errorText } from "@/components/rentals/paymentsShared";

function isoDay(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Last month by default: the export is mostly for a month the accountants close. */
function lastMonth(): { from: string; to: string } {
  const now = new Date();
  return {
    from: isoDay(new Date(now.getFullYear(), now.getMonth() - 1, 1)),
    to: isoDay(new Date(now.getFullYear(), now.getMonth(), 0)),
  };
}

const HINT = {
  payments: "Every payout, card payment and transfer dated in the range, one row per stay it covers.",
  bookings: "Every stay arriving in the range, with value, paid, open and status.",
};

export function RentalExportDialog({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const [kind, setKind] = useState<"payments" | "bookings">("payments");
  const [range, setRange] = useState(lastMonth);
  const [busy, setBusy] = useState<"xlsx" | "csv" | null>(null);
  const blocked = busy !== null || !range.from || !range.to;

  async function download(format: "xlsx" | "csv") {
    setBusy(format);
    try {
      const r = await api.get<Blob>("/rental-payments/export", {
        params: { kind, date_from: range.from, date_to: range.to, format },
        responseType: "blob",
      });
      saveBlob(r.data, `rental-${kind}_${range.from}_${range.to}.${format}`);
    } catch (err) {
      toast(errorText(err, "Could not export."), "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <Modal
      title="Export"
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" onClick={() => download("csv")} disabled={blocked}>
            {busy === "csv" ? "Exporting…" : "Download CSV"}
          </Button>
          <Button variant="primary" onClick={() => download("xlsx")} disabled={blocked}>
            {busy === "xlsx" ? "Exporting…" : "Download Excel"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Segmented
          value={kind}
          onChange={setKind}
          ariaLabel="What to export"
          options={[{ value: "payments", label: "Payments" }, { value: "bookings", label: "Bookings" }]}
        />
        <p className="text-sm text-gray-500">{HINT[kind]}</p>
        <div className="grid grid-cols-2 gap-3">
          <Field label="From" htmlFor="rental-export-from">
            <Input id="rental-export-from" type="date" value={range.from}
              onChange={(e) => setRange((r) => ({ ...r, from: e.target.value }))} />
          </Field>
          <Field label="To" htmlFor="rental-export-to">
            <Input id="rental-export-to" type="date" value={range.to}
              onChange={(e) => setRange((r) => ({ ...r, to: e.target.value }))} />
          </Field>
        </div>
      </div>
    </Modal>
  );
}
