import { useState } from "react";
import { api } from "@/lib/api";
import type { BedSetup, Booking } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Segmented } from "@/components/ui";

/** RENT-FIN-3: what the ERP does on its own for this stay, and the bed answer.
 *
 *  Bed setup: only on a unit whose bed can be split (the tick on the unit).
 *  The guest answers the pre-arrival mail; whoever reads the answer notes it
 *  here, and it is printed on the week sheet. Saved on click, like the meter
 *  readings: noting one answer is the everyday case, not an edit of the booking.
 *
 *  The off switch covers the automatic bed-question mail and the payment
 *  follow-ups (reminder prompt, personal contact, release the unit). the operator,
 *  scope sync 2026-12-03: for a guest he looks after personally. */
const BED_OPTIONS: { value: "" | BedSetup; label: string }[] = [
  { value: "", label: "Not confirmed" },
  { value: "double", label: "Double" },
  { value: "two_singles", label: "Two singles" },
];

export default function StayFollowupsCard({ booking, onSaved }: {
  booking: Booking;
  onSaved: () => void;
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function save(body: Partial<Pick<Booking, "bed_setup" | "auto_followups_off">>, done: string) {
    setBusy(true);
    try {
      await api.put(`/bookings/${booking.id}`, body);
      onSaved();
      toast(done);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <SectionHeading title="Beds and follow-ups" />

      {booking.bed_can_be_split && (
        <div className="space-y-1.5">
          <div className="flex items-center gap-3 flex-wrap">
            <span className="text-sm text-gray-700">Bed setup</span>
            <Segmented<"" | BedSetup>
              value={booking.bed_setup ?? ""}
              options={BED_OPTIONS}
              ariaLabel="Bed setup"
              size="sm"
              onChange={(v) => {
                if (busy || v === (booking.bed_setup ?? "")) return;
                void save({ bed_setup: v || null }, "Bed setup saved.");
              }}
            />
          </div>
          <p className="text-xs text-gray-400">
            The guest is asked in the pre-arrival mail. Not confirmed means the unit is made up
            as a double. The answer is printed on the week sheet.
          </p>
        </div>
      )}

      <label className="flex items-start gap-2 text-sm text-gray-700 cursor-pointer select-none">
        <input
          type="checkbox"
          className="mt-1"
          checked={booking.auto_followups_off}
          disabled={busy}
          onChange={(e) => void save(
            { auto_followups_off: e.target.checked },
            e.target.checked ? "Automatic follow-ups switched off for this stay." : "Automatic follow-ups switched on.",
          )}
        />
        <span>
          Switch off automatic follow-ups for this stay
          <span className="block text-xs text-gray-400">
            {booking.bed_can_be_split
              ? "No automatic mail with the bed question, and no payment reminder tasks. "
              : "No payment reminder tasks. "}
            For a guest you look after personally.
          </span>
        </span>
      </label>
    </div>
  );
}
