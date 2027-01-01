import { useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, ChecklistTemplate, Property, RentalChecklistItem } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Field, EditField, SectionHeading } from "@/components/DetailPrimitives";
import { BookingStatusBadge } from "@/components/rentals/BookingsTab";
import { ChecklistItemsList } from "@/components/rentals/ChecklistTab";
import { formatDate, formatDateTime } from "@/lib/staffFormat";
import { BOOKING_SOURCE_LABELS, channelLabel, hasPrepaidMeter, hhmm, meterCost, stayTimeLabel } from "@/lib/rentalsFormat";
import ChannelSelect from "@/components/rentals/ChannelSelect";
import GuestCommunicationCard from "@/components/rentals/GuestCommunicationCard";
import GuestSiteCard from "@/components/rentals/GuestSiteCard";
import BitcoinPaymentCard from "@/components/rentals/BitcoinPaymentCard";
import PaymentsCard from "@/components/rentals/PaymentsCard";
import BalanceReminderCard from "@/components/rentals/BalanceReminderCard";
import StayFollowupsCard from "@/components/rentals/StayFollowupsCard";
import HousekeepingLink from "@/components/rentals/HousekeepingLink";
import { Button, Card, FLAT_ON_PHONE, Input, PageHeader, PageState, Select, Textarea, buttonClass, cx, ROW_LEAD } from "@/components/ui";
import { useHashScroll } from "@/lib/useHashScroll";
import { useTenantCurrency } from "@/components/TenantBadge";
import { currencySymbol, formatWithSign } from "@/lib/regional";

type FormState = Record<string, string>;

function buildForm(b?: Booking): FormState {
  return {
    check_in: b?.check_in ?? "",
    check_out: b?.check_out ?? "",
    arrival_time: hhmm(b?.arrival_time),
    departure_time: hhmm(b?.departure_time),
    guest_name: b?.guest_name ?? "",
    guest_email: b?.guest_email ?? "",
    guest_phone: b?.guest_phone ?? "",
    guests_count: b?.guests_count != null ? String(b.guests_count) : "",
    channel: b?.channel ?? "",
    guest_chat_url: b?.guest_chat_url ?? "",
    booking_value: b?.booking_value ?? "",
    platform_ref: b?.platform_ref ?? "",
    channel_ref: b?.channel_ref ?? "",
    notes: b?.notes ?? "",
  };
}

/** Everyday case: typing in one meter reading after the fact — its own always-
 *  editable section, not hidden behind the edit mode. Electricity only since
 *  finetuning round 1 (water costs are manual ledger entries). */
function MeterSection({ booking, property, onSaved }: {
  booking: Booking; property: Property; onSaved: () => void;
}) {
  const toast = useToast();
  const [values, setValues] = useState({
    electricity_meter_start: booking.electricity_meter_start ?? "",
    electricity_meter_end: booking.electricity_meter_end ?? "",
  });
  const [saving, setSaving] = useState(false);

  const dirty = Object.entries(values).some(
    ([k, v]) => v !== ((booking[k as keyof Booking] as string | null) ?? ""),
  );

  const cost = meterCost(
    values.electricity_meter_start || null, values.electricity_meter_end || null,
    property.electricity_price_per_kwh,
  );
  const price = property.electricity_price_per_kwh;
  // The property's company's currency sign (NI-2 b2), "R" on the bot.
  const sign = currencySymbol(useTenantCurrency()(property.tenant_id));

  async function save() {
    setSaving(true);
    try {
      await api.put(`/bookings/${booking.id}`, Object.fromEntries(
        Object.entries(values).map(([k, v]) => [k, v || null]),
      ));
      toast("Meter readings saved.");
      onSaved();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save the readings.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="space-y-3">
      <SectionHeading title="Electricity meter readings" />
      {/* Four columns need about 430px; a 320px phone has 288, and the result
          was not overflow but COLLAPSE — the result column squeezed to 4px and
          "No tariff on the property" rendered at no width at all (23-D, found
          once the sweep covered detail pages). Two columns below `sm`, four
          from there: the label and the two meter fields stay side by side where
          they fit, and the computed cost gets its own row on a phone. */}
      <div className="grid grid-cols-2 sm:grid-cols-[110px_minmax(0,1fr)_minmax(0,1fr)_minmax(0,1.4fr)] items-center gap-3">
        <span className="text-xs text-gray-500">Electricity (kWh)</span>
        <Input
          fluid
          type="number"
          placeholder="Check-in credit"
          title="Prepaid meter reading at check-in (the meter counts down)"
          value={values.electricity_meter_start}
          onChange={(e) => setValues((v) => ({ ...v, electricity_meter_start: e.target.value }))}
        />
        <Input
          fluid
          type="number"
          placeholder="Check-out credit"
          title="Prepaid meter reading at check-out, lower than at check-in"
          value={values.electricity_meter_end}
          onChange={(e) => setValues((v) => ({ ...v, electricity_meter_end: e.target.value }))}
        />
        <span className="text-xs text-gray-400 truncate">
          {cost && price
            ? <>Δ {cost.delta} kWh × {sign} {price} = <span className="text-gray-700 font-medium">{sign} {cost.cost.toFixed(2)}</span></>
            : price ? `${sign} ${price}/kWh` : "No tariff on the property"}
        </span>
      </div>
      <div className="flex items-center gap-3">
        {dirty && (
          <Button variant="primary" size="sm" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save readings"}
          </Button>
        )}
        <p className="text-xs text-gray-400">
          With start, end and tariff present, the electricity expense lands in the property ledger
          automatically. Corrections go through these readings, never the ledger entry.
        </p>
      </div>
    </div>
  );
}

export default function BookingDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const location = useLocation();
  const qc = useQueryClient();
  const toast = useToast();
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const currencyOf = useTenantCurrency();

  // D70: a guest matched by NAME alone may be the wrong person — two guests
  // with the same name and no email merge silently. The save that did it
  // reports the basis; the warning shows once (router state from the create
  // form, or local state after an edit here) and disappears on reload.
  const [nameMatch, setNameMatch] = useState<{ personId: number | null } | null>(() => {
    const st = location.state as { guestMatch?: { basis: string; personId: number | null } } | null;
    return st?.guestMatch?.basis === "name" ? { personId: st.guestMatch.personId } : null;
  });

  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState<FormState>(buildForm());
  const [status, setStatus] = useState<string>("confirmed");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [newItemTitle, setNewItemTitle] = useState("");

  const { data: booking, isLoading, isError } = useQuery<Booking>({
    queryKey: ["booking", id],
    queryFn: () => api.get(`/bookings/${id}`).then((r) => r.data),
  });

  const { data: property } = useQuery<Property>({
    queryKey: ["property", booking ? String(booking.property_id) : "?"],
    queryFn: () => api.get(`/properties/${booking!.property_id}`).then((r) => r.data),
    enabled: Boolean(booking),
  });

  const { data: items = [] } = useQuery<RentalChecklistItem[]>({
    queryKey: ["booking-checklist", id],
    queryFn: () => api.get(`/bookings/${id}/checklist`).then((r) => r.data),
    enabled: Boolean(booking),
  });

  // Booking-flow lists that could still be attached to this stay (test round
  // #23/#25: lists created after the booking must be attachable by hand).
  const { data: templates = [] } = useQuery<ChecklistTemplate[]>({
    queryKey: ["checklist-templates"],
    queryFn: () => api.get("/checklists/templates").then((r) => r.data),
    enabled: Boolean(booking),
  });
  // The calendar links here with #checklist — scroll there once the checklist
  // itself has loaded, otherwise the anchor is not in the DOM yet.
  useHashScroll(Boolean(booking));

  const attachedGroups = new Set(items.map((i) => i.group_name));
  const attachable = templates.filter(
    (t) =>
      t.kind === "booking" &&
      // The unit's own lists, its BUILDING's and the global ones — the
      // building stage was missing here (found in GS-1 when lists stopped
      // arriving on their own and had to be attached by hand).
      (t.property_id === null || t.property_id === booking?.property_id
        || (property?.parent_id != null && t.property_id === property.parent_id)) &&
      !attachedGroups.has(t.name),
  );

  async function attachChecklist(templateId: number) {
    try {
      await api.post(`/bookings/${id}/checklists`, { template_id: templateId });
      toast("Checklist attached.");
      qc.invalidateQueries({ queryKey: ["booking-checklist", id] });
    } catch (err) {
      const status_ = (err as { response?: { status?: number } })?.response?.status;
      toast(
        status_ === 409 ? "This list is already attached." : "Could not attach the checklist.",
        "error",
      );
    }
  }


  function refresh() {
    qc.invalidateQueries({ queryKey: ["booking", id] });
    qc.invalidateQueries({ queryKey: ["booking-checklist", id] });
    qc.invalidateQueries({ queryKey: ["bookings"] });
    qc.invalidateQueries({ queryKey: ["property-ledger"] });
    qc.invalidateQueries({ queryKey: ["property-roi"] });
    qc.invalidateQueries({ queryKey: ["properties-roi-summary"] });
    // RENT-FIN-3: the off switch and the dates move the reminder steps and
    // whether the bed-question mail is listed.
    qc.invalidateQueries({ queryKey: ["balance-reminder"] });
    qc.invalidateQueries({ queryKey: ["booking-automation"] });
  }

  function startEdit() {
    if (!booking) return;
    setForm(buildForm(booking));
    setStatus(booking.status);
    setEditing(true);
  }

  function handleChange(name: string, value: string) {
    setForm((f) => ({ ...f, [name]: value }));
  }

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      const payload: Record<string, unknown> = Object.fromEntries(
        Object.entries(form).map(([k, v]) => [k, v || null]),
      );
      payload.guests_count = form.guests_count ? Number(form.guests_count) : null;
      payload.status = status;
      const res = await api.put<Booking>(`/bookings/${id}`, payload);
      refresh();
      setEditing(false);
      toast("Saved.");
      // D70: an edit can also be the save that first attaches a guest name.
      setNameMatch(res.data.guest_match_basis === "name" ? { personId: res.data.crm_person_id } : null);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setSaveError(typeof detail === "string" ? detail : "Could not save — check the fields and try again.");
    } finally {
      setSaving(false);
    }
  }

  async function cancelBooking() {
    try {
      await api.post(`/bookings/${id}/cancel`);
      refresh();
      setConfirmCancel(false);
      toast("Booking cancelled — open checklist items and derived utility costs were removed.");
    } catch {
      toast("Could not cancel the booking.", "error");
    }
  }

  async function deleteBooking() {
    if (!booking) return;
    try {
      await api.delete(`/bookings/${id}`);
      qc.invalidateQueries({ queryKey: ["bookings"] });
      toast("Booking deleted.");
      navigate(`/rentals/${booking.property_id}?tab=bookings`);
    } catch (err) {
      const status_ = (err as { response?: { status?: number } })?.response?.status;
      toast(
        status_ === 409
          ? "Manual ledger entries reference this booking — remove them first, or cancel instead."
          : "Could not delete this booking.",
        "error",
      );
      setConfirmDelete(false);
    }
  }

  async function addItem() {
    if (!booking || !newItemTitle.trim()) return;
    try {
      await api.post(`/properties/${booking.property_id}/checklist`, {
        title: newItemTitle.trim(),
        booking_id: booking.id,
      });
      setNewItemTitle("");
      qc.invalidateQueries({ queryKey: ["booking-checklist", id] });
    } catch {
      toast("Could not add the item.", "error");
    }
  }

  // See `PageState` — a page-replacing return keeps the bell and the `?`.
  if (isLoading) return <PageState title="Booking" state="loading" />;
  if (isError || !booking) {
    return (
      <PageState
        title="Booking"
        state="error"
        message="Could not load this booking."
        action={
          <Link to="/rentals">
            <Button>Back to Rentals</Button>
          </Link>
        }
      />
    );
  }

  const b = booking;
  const isCancelled = b.status === "cancelled";
  const isBlocked = b.status === "blocked";
  // GUEST-COMM-2: the guest's number beats a stored platform link.
  const chatHref = b.guest_whatsapp_url ?? b.guest_chat_url;
  const title = isBlocked ? (b.ical_summary || "Blocked") : (b.guest_name || "Guest unknown");

  return (
    <div className="max-w-3xl space-y-4">
      {/* D155: out of the card and into `PageHeader`. The everyday action on a
          live booking is still the guest chat down in the Guest section, so
          Edit stays secondary here and the screen keeps one filled action. */}
      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {title}
            <BookingStatusBadge status={b.status} />
            <span className="text-xs font-normal text-gray-400">{BOOKING_SOURCE_LABELS[b.source]}</span>
          </span>
        }
        actions={!editing && !isCancelled ? <Button onClick={startEdit}>Edit</Button> : undefined}
      />

      <nav className="flex items-center gap-2 text-sm text-gray-400 max-md:hidden">
        <Link to="/rentals" className="hover:text-gray-700 hover:underline">Rentals</Link>
        <span>/</span>
        <Link to={`/rentals/${b.property_id}?tab=bookings`} className="hover:text-gray-700 hover:underline">
          {b.property_name ?? "Property"}
        </Link>
        <span>/</span>
        <span className="text-gray-700">{title}</span>
      </nav>

      {/* Overlap is a WARN, never a block — a double booking across two
          platforms is exactly what must be seen (Session-5 semantics). */}
      {b.overlap_warning && !isCancelled && (
        <div className="bg-amber-50 border border-amber-200 rounded-xl px-4 py-3 text-sm text-amber-800">
          <Icon name="warning" inline /> This booking overlaps{" "}
          {b.overlapping_booking_ids.map((oid, i) => (
            <span key={oid}>
              {i > 0 && ", "}
              <Link to={`/rentals/bookings/${oid}`} className="underline font-medium">booking #{oid}</Link>
            </span>
          ))}
          {" "}on the same property. Decide with the guests which one stands.
        </div>
      )}

      {isCancelled && (
        <div className="bg-gray-100 border border-gray-200 rounded-xl px-4 py-3 text-sm text-gray-600">
          Cancelled {b.cancelled_at ? `on ${formatDateTime(b.cancelled_at)}` : ""}, kept for the record.
        </div>
      )}

      {/* D70: name-only guest match — shown once, right after the save that
          did it. Two same-named guests without an email would merge silently;
          this is the moment a human can still catch it. */}
      {nameMatch && !isCancelled && (
        <div className="bg-amber-50 border border-amber-200 rounded-xl px-4 py-3 text-sm text-amber-800 flex items-start gap-2 flex-wrap">
          <span className={ROW_LEAD}>
            <Icon name="warning" inline /> This guest was matched to an existing contact by NAME only (no email or phone to confirm it).
            If this is a different person with the same name, give one of them an email or phone number.
          </span>
          <span className="flex items-center gap-3 flex-shrink-0">
            {nameMatch.personId !== null && (
              <Link to={`/contacts/persons/${nameMatch.personId}`} className="underline font-medium">
                Check the contact <Icon name="external" inline />
              </Link>
            )}
            <button
              onClick={() => setNameMatch(null)}
              aria-label="Dismiss this warning"
              className="text-amber-800 hover:text-amber-900"
            >
              <Icon name="close" inline />
            </button>
          </span>
        </div>
      )}

      <Card className={cx("p-6 space-y-5", FLAT_ON_PHONE)}>

        {editing ? (
          <div className="space-y-5">
            <SectionHeading title="Dates & status" flush />
            <div className="grid grid-cols-2 gap-4">
              <EditField label="Check-in" name="check_in" value={form.check_in} onChange={handleChange} type="date" />
              <EditField label="Check-out (departure day)" name="check_out" value={form.check_out} onChange={handleChange} type="date" />
              {/* HK-1b: empty = the house rule, 15:00 in and 10:00 out. */}
              <EditField label="Arrival time (empty = 15:00)" name="arrival_time" value={form.arrival_time} onChange={handleChange} type="time" />
              <EditField label="Departure time (empty = 10:00)" name="departure_time" value={form.departure_time} onChange={handleChange} type="time" />
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1.5">Status</label>
                <Select value={status} onChange={(e) => setStatus(e.target.value)}>
                  <option value="confirmed">Confirmed</option>
                  <option value="blocked">Blocked (owner)</option>
                  <option value="completed">Completed</option>
                </Select>
              </div>
            </div>
            <p className="text-xs text-gray-400 -mt-2">
              Moving the dates re-anchors the open checklist items. Cancelling has its own button below —
              it also cleans up derived costs.
            </p>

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

            <SectionHeading title="Details" />
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="block text-xs text-gray-500 mb-1">Booked via</label>
                <ChannelSelect value={form.channel} onChange={(v) => handleChange("channel", v)} />
              </div>
              <div>
                <EditField label={`Booking value (${currencyOf(property?.tenant_id)})`} name="booking_value" value={form.booking_value} onChange={handleChange} type="number" />
                <p className="text-xs text-gray-400 mt-1">
                  Lands automatically as income in the property ledger (category from the channel).
                </p>
              </div>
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

            {/* Form footer: confirm on the right, like every other form. */}
            <div className="space-y-2 pt-3 border-t border-border">
              {saveError && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{saveError}</p>}
              <div className="flex items-center justify-end gap-2">
                <Button variant="ghost" onClick={() => { setEditing(false); setSaveError(null); }}>
                  Cancel
                </Button>
                <Button variant="primary" onClick={save} disabled={saving}>
                  {saving ? "Saving…" : "Save"}
                </Button>
              </div>
            </div>
          </div>
        ) : (
          <>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
              <Field label="Check-in" value={`${formatDate(b.check_in)}, ${stayTimeLabel(b.arrival_time_effective, b.arrival_time != null)}`} />
              <Field label="Check-out (departure)" value={`${formatDate(b.check_out)}, ${stayTimeLabel(b.departure_time_effective, b.departure_time != null)}`} />
              <Field label="Nights" value={String(b.nights)} />
              {!isBlocked && b.guests_count != null && <Field label="Guests" value={String(b.guests_count)} />}
              {b.channel && <Field label="Booked via" value={channelLabel(b.channel)} />}
              {!isBlocked && <Field label="Booking value" value={formatWithSign(b.booking_value, currencyOf(property?.tenant_id))} />}
              <Field label="Booking.com / Airbnb no." value={b.channel_ref} />
              <Field label="NightsBridge ID" value={b.platform_ref} />
              {b.source !== "manual" && <Field label="Feed summary" value={b.ical_summary} />}
            </dl>

            {!isBlocked && (b.guest_name || b.guest_email || b.guest_phone || b.guest_chat_url) && (
              <>
                <SectionHeading title="Guest" />
                <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
                  <Field label="Name" value={b.guest_name} />
                  <Field label="Email" value={b.guest_email} />
                  <Field label="Phone" value={b.guest_phone} />
                </dl>
                {/* GUEST-COMM-2: the guest's own number first — WhatsApp is
                    where the operator answers, and an old booking's platform link
                    can point at the wrong platform (Heyn: a direct booking
                    whose chat opened Booking.com). Then the platform chat,
                    else no button. Both actions are real buttons in one row,
                    so they read as a pair rather than a button and a stray
                    link. */}
                {(chatHref || b.crm_person_id !== null) && (
                  <div className="flex flex-wrap items-center gap-2">
                    {chatHref && (
                      <a
                        href={chatHref}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={buttonClass("primary")}
                        title={b.guest_whatsapp_url ? `WhatsApp ${b.guest_phone ?? ""}` : "The booking platform's message thread"}
                      >
                        <Icon name="mail" inline /> {b.guest_whatsapp_url ? "Open WhatsApp chat" : "Open guest chat"} <Icon name="external" inline />
                      </a>
                    )}
                    {b.crm_person_id !== null && (
                      <Link to={`/contacts/persons/${b.crm_person_id}`} className={buttonClass("secondary")}>
                        Open CRM contact card <Icon name="external" inline />
                      </Link>
                    )}
                  </div>
                )}
                {b.guest_phone && !b.guest_whatsapp_url && (
                  <p className="text-xs text-gray-400">
                    To open WhatsApp, write the phone number with its country code (+27 82 …).
                  </p>
                )}
                {b.crm_person_id === null && (
                  /* Since package (c) a NAME alone is enough — guests without
                     an email land in the CRM too (Airbnb stopped exposing
                     addresses). The old wording demanded an email. */
                  <p className="text-xs text-gray-400">
                    No CRM contact yet. Add a guest name and save, and the contact card is created automatically.
                  </p>
                )}
              </>
            )}

            {b.notes && (
              <div>
                <dt className="text-xs text-gray-400 uppercase tracking-wide">Notes</dt>
                <dd className="text-sm text-gray-900 mt-0.5 whitespace-pre-wrap">{b.notes}</dd>
              </div>
            )}

            {!isBlocked && !isCancelled && <GuestSiteCard booking={b} />}

            {/* RENT-FIN-1: payments as rows, status in words. Also on a
                cancelled stay: that is where a refund shows. */}
            {!isBlocked && <PaymentsCard booking={b} tenantId={property?.tenant_id} />}

            {!isBlocked && !isCancelled && <BalanceReminderCard booking={b} />}

            {!isBlocked && !isCancelled && <BitcoinPaymentCard booking={b} />}

            {!isBlocked && !isCancelled && (
              <StayFollowupsCard booking={b} onSaved={refresh} />
            )}

            {!isBlocked && !isCancelled && (
              <GuestCommunicationCard booking={b} />
            )}

            {/* Only where a prepaid meter is actually read per guest
                (OWN-ELEC): the units draw through our own connection now, so
                the section would ask for a number nobody walks out to read. */}
            {!isBlocked && !isCancelled && property && hasPrepaidMeter(property) && (
              <MeterSection booking={b} property={property} onSaved={refresh} />
            )}

            {!isBlocked && (
              // id + scroll-mt: the calendar links here with #checklist so a
              // click on a stay lands on its checklist, not on the top of the
              // page (the operator 2026-07-25). scroll-mt keeps the heading clear of
              // the scroll container's edge.
              <div id="checklist" className="space-y-3 scroll-mt-4">
                <SectionHeading title="Checklist" />
                {/* GS-1: no list arrives on its own any more; what every
                    check-out needs, the inventory sheet, is one click here. */}
                <Link
                  to={`/print/inventory/${b.property_id}?booking=${b.id}`}
                  target="_blank"
                  rel="noopener"
                  className="text-sm text-accent-600 hover:underline inline-block"
                >
                  Print the inventory sheet for this stay <Icon name="external" inline />
                </Link>
                {!isCancelled && <HousekeepingLink bookingId={b.id} />}
                {!isCancelled && (
                  <div className="flex items-center gap-2 flex-wrap">
                    <Input
                      fluid
                      value={newItemTitle}
                      onChange={(e) => setNewItemTitle(e.target.value)}
                      onKeyDown={(e) => { if (e.key === "Enter") addItem(); }}
                      placeholder="Add an item for this stay…"
                      className={ROW_LEAD}
                    />
                    <Button size="sm" onClick={addItem} disabled={!newItemTitle.trim()}>
                      Add
                    </Button>
                    {attachable.length > 0 && (
                      <Select
                        dense
                        value=""
                        onChange={(e) => { if (e.target.value) attachChecklist(Number(e.target.value)); }}
                        title="Attach a prepared booking-flow list to this stay"
                      >
                        <option value="">+ Attach checklist…</option>
                        {attachable.map((t) => (
                          <option key={t.id} value={t.id}>{t.name}</option>
                        ))}
                      </Select>
                    )}
                  </div>
                )}
                <ChecklistItemsList
                  items={items}
                  onChanged={refresh}
                  meterContext={property ? { booking: b, property } : undefined}
                  emptyText={isCancelled ? "Open items were removed on cancellation." : "No checklist items for this stay."}
                />
              </div>
            )}

            {!isCancelled && (
              /* Rare and destructive moves at the foot, away from everyday
                 controls — the shared "Other actions" rule. */
              <div className="pt-4 border-t border-border">
                <SectionHeading title="Other actions" flush />
                <div className="mt-3 flex items-center gap-2 flex-wrap">
                  {confirmCancel ? (
                    <span className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="min-w-0 grow basis-56 text-gray-500">
                        Cancel this {isBlocked ? "block" : "booking"}? Open checklist items and derived utility costs are removed.
                      </span>
                      <span className="flex gap-2">
                        <Button variant="danger" size="sm" onClick={cancelBooking}>Confirm cancel</Button>
                        <Button variant="ghost" size="sm" onClick={() => setConfirmCancel(false)}>Keep</Button>
                      </span>
                    </span>
                  ) : (
                    <Button size="sm" onClick={() => setConfirmCancel(true)}>
                      Cancel {isBlocked ? "block" : "booking"}…
                    </Button>
                  )}
                  {isAdmin && (
                    confirmDelete ? (
                      <span className="ml-auto flex flex-wrap items-center gap-2 text-xs">
                        <span className="min-w-0 grow basis-56 text-gray-500">Delete permanently (capture mistakes only)?</span>
                        <span className="flex gap-2">
                          <Button variant="danger" size="sm" onClick={deleteBooking}>Confirm delete</Button>
                          <Button variant="ghost" size="sm" onClick={() => setConfirmDelete(false)}>Cancel</Button>
                        </span>
                      </span>
                    ) : (
                      <Button variant="danger-ghost" size="sm" className="ml-auto" onClick={() => setConfirmDelete(true)}>
                        Delete…
                      </Button>
                    )
                  )}
                </div>
              </div>
            )}
          </>
        )}
      </Card>
    </div>
  );
}
