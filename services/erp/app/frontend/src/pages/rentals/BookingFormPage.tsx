import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, Property } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { useTenantCurrency } from "@/components/TenantBadge";
import { EditField, SectionHeading } from "@/components/DetailPrimitives";
import ChannelSelect from "@/components/rentals/ChannelSelect";
import { hasPrepaidMeter } from "@/lib/rentalsFormat";
import { Button, Card, FLAT_ON_PHONE, PageHeader, Segmented, Textarea, cx } from "@/components/ui";

// Manual capture — the only path to real guest details (iCal feeds carry none).

export default function BookingFormPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const currencyOf = useTenantCurrency();

  const { data: property } = useQuery<Property>({
    queryKey: ["property", id],
    queryFn: () => api.get(`/properties/${id}`).then((r) => r.data),
  });

  const [form, setForm] = useState<Record<string, string>>({
    check_in: "",
    check_out: "",
    arrival_time: "",
    departure_time: "",
    guest_name: "",
    guest_email: "",
    guest_phone: "",
    guests_count: "",
    channel: "",
    guest_chat_url: "",
    booking_value: "",
    platform_ref: "",
    channel_ref: "",
    notes: "",
    electricity_meter_start: "",
  });
  const [status, setStatus] = useState<"confirmed" | "blocked">("confirmed");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  function handleChange(name: string, value: string) {
    setForm((f) => ({ ...f, [name]: value }));
  }

  const datesValid = form.check_in !== "" && form.check_out !== "" && form.check_out > form.check_in;
  const nights = datesValid
    ? Math.round((Date.parse(form.check_out) - Date.parse(form.check_in)) / 86_400_000)
    : null;

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      const payload: Record<string, unknown> = Object.fromEntries(
        Object.entries(form).map(([k, v]) => [k, v || null]),
      );
      payload.property_id = Number(id);
      payload.status = status;
      payload.guests_count = form.guests_count ? Number(form.guests_count) : null;
      if (status === "blocked") {
        // An owner/maintenance block has no guest — don't send half-typed fields.
        payload.guest_name = null;
        payload.guest_email = null;
        payload.guest_phone = null;
        payload.guests_count = null;
        payload.channel = null;
        payload.guest_chat_url = null;
        payload.booking_value = null;
      }
      const res = await api.post<Booking>("/bookings", payload);
      qc.invalidateQueries({ queryKey: ["bookings"] });
      if (res.data.overlap_warning) {
        toast("Heads-up: this booking overlaps another one. Check the calendar.", "error");
      } else {
        toast(status === "blocked" ? "Block saved." : "Booking created.");
      }
      // D70: the save reports HOW the guest was matched to a CRM person. A
      // name-only match can silently merge two same-named guests, so the
      // booking page surfaces a warning once — passed via router state so it
      // survives the redirect but not a reload.
      navigate(`/rentals/bookings/${res.data.id}`, {
        replace: true,
        state: res.data.guest_match_basis === "name"
          ? { guestMatch: { basis: "name", personId: res.data.crm_person_id } }
          : undefined,
      });
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setSaveError(typeof detail === "string" ? detail : "Could not save. Check the fields and try again.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="max-w-3xl space-y-4">
      {/* D155: the title lives in `PageHeader` now — it is the only bar that
          carries the bell and the `?`. */}
      <PageHeader title={`New booking, ${property?.name ?? "…"}`} />

      <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
        <Link to="/rentals" className="hover:text-gray-700 hover:underline">Rentals</Link>
        <span>/</span>
        <Link to={`/rentals/${id}?tab=bookings`} className="hover:text-gray-700 hover:underline">
          {property?.name ?? "…"}
        </Link>
        <span>/</span>
        <span className="text-gray-700">New booking</span>
      </nav>

      <Card className={cx("p-6 space-y-5", FLAT_ON_PHONE)}>
        <Segmented
          value={status}
          options={[
            { value: "confirmed", label: "Guest stay" },
            { value: "blocked", label: "Owner block" },
          ]}
          onChange={setStatus}
          ariaLabel="Booking kind"
        />
        {status === "blocked" && (
          <p className="text-xs text-gray-400 -mt-3">
            A block occupies the calendar (maintenance, personal use); no guest, no checklists.
          </p>
        )}

        <SectionHeading title="Dates" flush />
        <div className="grid grid-cols-2 gap-4">
          <EditField label="Check-in *" name="check_in" value={form.check_in} onChange={handleChange} type="date" />
          <EditField label="Check-out (departure day) *" name="check_out" value={form.check_out} onChange={handleChange} type="date" />
          {/* HK-1b: empty = the house rule. */}
          <EditField label="Arrival time (empty = 15:00)" name="arrival_time" value={form.arrival_time} onChange={handleChange} type="time" />
          <EditField label="Departure time (empty = 10:00)" name="departure_time" value={form.departure_time} onChange={handleChange} type="time" />
        </div>
        {nights !== null ? (
          <p className="text-xs text-gray-400 -mt-2">
            {nights} night{nights !== 1 ? "s" : ""}; the departure day itself stays free for the next check-in.
          </p>
        ) : form.check_in && form.check_out ? (
          <p className="text-xs text-red-600 -mt-2">Check-out must be after check-in (at least one night).</p>
        ) : null}

        {status === "confirmed" && (
          <>
            <SectionHeading title="Guest" />
            <div className="grid grid-cols-2 gap-4">
              <EditField label="Name" name="guest_name" value={form.guest_name} onChange={handleChange} />
              <EditField label="Email" name="guest_email" value={form.guest_email} onChange={handleChange} type="email" />
              <EditField label="Phone" name="guest_phone" value={form.guest_phone} onChange={handleChange} type="tel" />
              <EditField label="Number of guests" name="guests_count" value={form.guests_count} onChange={handleChange} type="number" />
              <div className="col-span-2">
                <EditField label="Guest chat link (platform thread, WhatsApp, …)" name="guest_chat_url" value={form.guest_chat_url} onChange={handleChange} type="url" />
              </div>
            </div>
            {/* Since package (c) a name alone is enough — Airbnb no longer
                hands out guest emails. Recognition runs email → phone → name. */}
            <p className="text-xs text-gray-400 -mt-2">
              With a guest name the stay lands in the CRM automatically. Returning guests are recognised
              by email first, then phone, then name.
            </p>
          </>
        )}

        <SectionHeading title="Details" />
        <div className="grid grid-cols-2 gap-4">
          {status === "confirmed" && (
            <>
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1.5">Booked via</label>
                <ChannelSelect value={form.channel} onChange={(v) => handleChange("channel", v)} />
              </div>
              <div>
                <EditField label={`Booking value (${currencyOf(property?.tenant_id)})`} name="booking_value" value={form.booking_value} onChange={handleChange} type="number" />
                <p className="text-xs text-gray-400 mt-1">
                  What the guest pays; lands automatically as income in the property ledger (ROI).
                </p>
              </div>
            </>
          )}
          <EditField label="Booking.com / Airbnb no." name="channel_ref" value={form.channel_ref} onChange={handleChange} />
          <EditField label="NightsBridge ID" name="platform_ref" value={form.platform_ref} onChange={handleChange} />
          <div className="col-span-2">
            <label className="block text-xs font-medium text-gray-500 mb-1.5">Notes</label>
            <Textarea
              value={form.notes}
              onChange={(ev) => handleChange("notes", ev.target.value)}
              rows={2}
            />
          </div>
        </div>

        {/* Only where a prepaid meter is read per guest (OWN-ELEC) — the unit
            carries no meter number otherwise, so there is nothing to read. */}
        {status === "confirmed" && hasPrepaidMeter(property) && (
          <>
            <SectionHeading title="Electricity meter at check-in (optional)" />
            <div className="grid grid-cols-2 gap-4">
              <EditField label="Start reading (kWh)" name="electricity_meter_start" value={form.electricity_meter_start} onChange={handleChange} type="number" />
            </div>
            <p className="text-xs text-gray-400 -mt-2">
              Can also be captured later via the booking's checklist; the prep item reminds you.
            </p>
          </>
        )}

        {/* Form footer: confirm on the right, like every other form. */}
        <div className="space-y-2 pt-3 border-t border-border">
          {saveError && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{saveError}</p>}
          <div className="flex items-center justify-end gap-2">
            <Link to={`/rentals/${id}?tab=bookings`}>
              <Button variant="ghost">Cancel</Button>
            </Link>
            <Button variant="primary" onClick={save} disabled={saving || !datesValid}>
              {saving ? "Saving…" : status === "blocked" ? "Save block" : "Create booking"}
            </Button>
          </div>
        </div>
      </Card>
    </div>
  );
}
