import type React from "react";
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Property } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { CALENDAR_COLORS, CALENDAR_COLOR_STYLE, isCalendarColor } from "@/lib/calendarColors";
import ColorSwatch from "@/components/calendar/ColorSwatch";
import { useToast } from "@/components/Toast";
import { Field, EditField, SectionHeading } from "@/components/DetailPrimitives";
import TenantBadge, { useTenantCurrency, useTenants } from "@/components/TenantBadge";
import { currencySymbol } from "@/lib/regional";
import BookingAdminLinks from "@/components/rentals/BookingAdminLinks";
import BookingsTab from "@/components/rentals/BookingsTab";
import ChecklistTab from "@/components/rentals/ChecklistTab";
import FilesTab from "@/components/rentals/FilesTab";
import FinanceTab from "@/components/rentals/FinanceTab";
import InventoryTab from "@/components/rentals/InventoryTab";
import NightsBridgeNames from "@/components/rentals/NightsBridgeNames";
import { Badge, Button, Card, Input, PageHeader, PageState, Select, TOUCH_TARGET, Textarea, cx } from "@/components/ui";
import { unitLabel } from "@/lib/rentalsFormat";
import { useIndemnityOnline } from "@/lib/useIndemnityOnline";
import {
  type InheritedField,
  type PropertyFormState,
  buildPropertyForm,
  inheritedValue,
  propertyFormPayload,
} from "@/lib/propertyForm";

type TabId = "master" | "units" | "bookings" | "checklist" | "inventory" | "files" | "finance";

/** The tab strip depends on what the property IS (Session RS, A.7). Three
 *  cases, and the third is the important one because it is every property
 *  today:
 *
 *  - **building** (has units): master data, its units, files, finance. It is
 *    never booked, so no bookings and no checklists.
 *  - **unit** (has a parent): everything operational, but no finance tab of its
 *    own — money is kept per building, and the tab is replaced by a pointer to
 *    it. Erfassung stays possible from there via "Booked on".
 *  - **standalone** (no parent, no units): unchanged, finance tab included.
 *    Without this third branch every existing rental would lose its finance tab
 *    on merge and gain a link to a building that does not exist. */
type TreeRole = "building" | "unit" | "standalone";

const TABS_BY_ROLE: Record<TreeRole, { id: TabId; label: string }[]> = {
  building: [
    { id: "master", label: "Master Data" },
    { id: "units", label: "Units" },
    { id: "files", label: "Files" },
    { id: "finance", label: "Finance" },
  ],
  unit: [
    { id: "master", label: "Master Data" },
    { id: "bookings", label: "Bookings" },
    { id: "checklist", label: "Checklist" },
    { id: "inventory", label: "Inventory" },
    { id: "files", label: "Files" },
  ],
  standalone: [
    { id: "master", label: "Master Data" },
    { id: "bookings", label: "Bookings" },
    { id: "checklist", label: "Checklist" },
    { id: "inventory", label: "Inventory" },
    { id: "files", label: "Files" },
    { id: "finance", label: "Finance" },
  ],
};

function roleOf(p?: Property): TreeRole {
  if (!p) return "standalone";
  if (p.child_ids.length > 0) return "building";
  return p.parent_id !== null ? "unit" : "standalone";
}

function LinkField({ label, url, suffix }: {
  label: string;
  url?: string | null;
  suffix?: React.ReactNode;
}) {
  if (!url) return null;
  return (
    <div className="min-w-0">
      <dt className="text-xs text-gray-400 uppercase tracking-wide">{label}{suffix}</dt>
      {/* The listing URLs are the longest strings on this page — one Booking.com
          link measures 3567px — so the value truncates and the full URL stays in
          `title`. What the truncation cannot fix is the HEIGHT: four of these
          stacked at 21px each are four tap targets a couple of pixels apart, and
          opening the wrong listing is a silent mistake. `block` plus the floor
          gives each one a row of its own to be hit in. */}
      <dd className="text-sm mt-0.5 truncate">
        <a
          href={url}
          target="_blank"
          rel="noopener noreferrer"
          title={url}
          className={cx("text-accent-600 hover:underline block truncate", TOUCH_TARGET, "max-md:py-3")}
        >
          {url.replace(/^https?:\/\//, "")}
        </a>
      </dd>
    </div>
  );
}

/** "Inherited from <building>" — the marker on a unit's master data.
 *
 *  Without it the building's address reads as the unit's own, and the next
 *  person to edit the unit would type it in again, at which point the two can
 *  drift apart with nothing to say which is right. */
function InheritedNote({ building, plain = false }: { building?: Property; plain?: boolean }) {
  return (
    /* `normal-case` is load-bearing: this sits inside a `<dt>` that is
       `uppercase tracking-wide`, and without it the note shouted
       "· INHERITED FROM ZZ TEST BUILDING" at the same weight as the label it
       qualifies (browser check, Session RS). */
    <span className="ml-1.5 text-xs text-gray-400 normal-case tracking-normal">
      · inherited from{" "}
      {/* `plain` in the edit form: a link there would leave the page and drop
          whatever was typed. */}
      {building && plain ? (
        building.name
      ) : building ? (
        <Link to={`/rentals/${building.id}`} className="text-accent-600 hover:underline">
          {building.name}
        </Link>
      ) : (
        "the building"
      )}
    </span>
  );
}

function MasterDataView({ p, building }: { p: Property; building?: Property }) {
  const sign = currencySymbol(useTenantCurrency()(p.tenant_id));
  // GS-IND-OFF: the online indemnity link is only offered while it is in use.
  const indemnityOnline = useIndemnityOnline();
  const hasMeters = p.electricity_meter_number || p.electricity_price_per_kwh;
  const isBuilding = p.child_ids.length > 0;
  const inherited = new Set(p.inherited_fields);
  const mark = (field: string) =>
    inherited.has(field) ? <InheritedNote building={building} /> : null;
  return (
    <div className="space-y-5">
      <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
        <Field label="Type" value={p.type} />
        <Field label="Bedrooms" value={p.bedrooms != null ? String(p.bedrooms) : null} />
        <Field label="Max guests" value={p.max_guests != null ? String(p.max_guests) : null} />
        {p.bed_can_be_split && <Field label="Bed" value="Double or two singles, guests are asked" />}
        <div className="min-w-0">
          <dt className="text-xs text-gray-400 uppercase tracking-wide">
            Calendar colour
            {!p.calendar_color && (
              <span className="ml-1.5 text-xs text-gray-400 normal-case tracking-normal">
                · {p.parent_id && building?.calendar_color ? <>inherited from {building.name}</> : "automatic"}
              </span>
            )}
          </dt>
          <dd className="text-sm text-gray-900 mt-0.5 flex items-center gap-2">
            <ColorSwatch token={p.calendar_color_effective} />
            {isCalendarColor(p.calendar_color_effective) ? CALENDAR_COLOR_STYLE[p.calendar_color_effective].label : "—"}
          </dd>
        </div>
      </dl>

      {/* Reservation-management links are a LISTING thing, and there is one
          listing per rentable unit — a building has none (browser check,
          Session RS: the panel offered "links for this unit" on a container
          that is never booked). */}
      {!isBuilding && <BookingAdminLinks propertyId={p.id} />}
      {p.description && (
        <div>
          <dt className="text-xs text-gray-400 uppercase tracking-wide">Description</dt>
          <dd className="text-sm text-gray-900 mt-0.5 whitespace-pre-wrap">{p.description}</dd>
        </div>
      )}

      {(p.address || p.google_maps_url) && (
        <>
          <SectionHeading title="Location" />
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
            <div className="min-w-0">
              <dt className="text-xs text-gray-400 uppercase tracking-wide">
                Address{mark("address")}
              </dt>
              <dd className="text-sm text-gray-900 mt-0.5">{p.address || "—"}</dd>
            </div>
            {p.google_maps_url && (
              <div>
                <dt className="text-xs text-gray-400 uppercase tracking-wide">
                  Map{mark("google_maps_url")}
                </dt>
                <dd className="text-sm mt-0.5">
                  <a
                    href={p.google_maps_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    /* Same touch floor `LinkField` two components down has
                       carried since 23-B: 17px tall was the audit's `tight`
                       bucket at 375 (Session RS). TOUCH_TARGET relaxes above
                       md, so the desktop layout is unchanged. */
                    className={cx("text-accent-600 hover:underline inline-flex items-center", TOUCH_TARGET, "max-md:py-3")}
                  >
                    Open in Google Maps ↗
                  </a>
                </dd>
              </div>
            )}
          </dl>
        </>
      )}

      {(p.guest_booklet_url || p.guest_links) && (
        <>
          <SectionHeading title="Guest information" />
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
            {/* GS-1: with a guest slug the website's guest folder IS the booklet
                ({{booklet_url}}); the stored PDF link only stays as fallback. */}
            {p.guest_links ? (
              <>
                <LinkField label="Guest folder (EN)" url={p.guest_links.guest_folder} />
                {indemnityOnline && <LinkField label="Online indemnity (EN)" url={p.guest_links.indemnity} />}
                <div className="min-w-0">
                  <dt className="text-xs text-gray-400 uppercase tracking-wide">Guest site slug</dt>
                  <dd className="text-sm text-gray-900 mt-0.5"><code>{p.guest_slug}</code></dd>
                </div>
              </>
            ) : (
              <LinkField
                label="Guest booklet"
                url={p.guest_booklet_url}
                suffix={mark("guest_booklet_url")}
              />
            )}
          </dl>
          {p.guest_links && (
            <p className="text-xs text-gray-400 mt-2">
              Not public: the guest folder carries the wifi password. These links belong in guest
              emails and booking documents only. German guests get the /de version automatically.
            </p>
          )}
        </>
      )}

      {hasMeters && (
        <>
          <SectionHeading title="Prepaid electricity meter" />
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4">
            <div className="min-w-0">
              <dt className="text-xs text-gray-400 uppercase tracking-wide">
                Meter no.{mark("electricity_meter_number")}
              </dt>
              <dd className="text-sm text-gray-900 mt-0.5">{p.electricity_meter_number || "—"}</dd>
            </div>
            <div className="min-w-0">
              <dt className="text-xs text-gray-400 uppercase tracking-wide">
                Price / kWh{mark("electricity_price_per_kwh")}
              </dt>
              <dd className="text-sm text-gray-900 mt-0.5">
                {p.electricity_price_per_kwh ? `${sign} ${p.electricity_price_per_kwh}` : "—"}
              </dd>
            </div>
          </dl>
          <p className="text-xs text-gray-400 -mt-2">
            The electricity cost is derived automatically: meter readings per guest (on the booking) ×
            this fixed price. Water costs, if any, are recorded manually
            {/* A unit has no Finance tab of its own since Session RS — pointing
                at one would send the reader looking for something that is not
                there (browser check). */}
            {building ? <> in the Finance tab of {building.name}</> : <> in the Finance tab</>}.
          </p>
        </>
      )}
    </div>
  );
}

export default function RentalDetailPage() {
  const { id } = useParams<{ id: string }>();
  const isNew = id === "new";
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const currencyOf = useTenantCurrency();
  const { user } = useAuth();
  const tenants = useTenants();
  const isAdmin = user?.role === "admin";

  const [params, setParams] = useSearchParams();
  const rawTab = (params.get("tab") as TabId) ?? "master";
  function setTab(t: TabId) {
    setParams((p) => { if (t === "master") p.delete("tab"); else p.set("tab", t); return p; });
  }

  const [editing, setEditing] = useState(isNew);
  const [form, setForm] = useState<PropertyFormState>(buildPropertyForm());
  const [tenantId, setTenantId] = useState<number | null>(null);
  // "" = standalone. Kept out of `form` because it is a number, not text.
  const [parentId, setParentId] = useState<string>("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const { data: property, isLoading, isError } = useQuery<Property>({
    queryKey: ["property", id],
    queryFn: () => api.get(`/properties/${id}`).then((r) => r.data),
    enabled: !isNew,
  });

  const { data: typeSuggestions = [] } = useQuery<string[]>({
    queryKey: ["property-types"],
    queryFn: () => api.get("/properties/types").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  // Every property, for three things: the units of a building, the name of the
  // building above a unit, and the "Belongs to building" picker. One request,
  // shared with the list screen's cache.
  const { data: allProperties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", true],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });

  const role = roleOf(property);
  const building = property?.parent_id != null
    ? allProperties.find((x) => x.id === property.parent_id)
    : undefined;
  const units = property
    ? allProperties.filter((x) => x.parent_id === property.id)
    : [];
  // A tab from the URL that this role does not have (a bookmark from before the
  // property became a building, say) falls back to master rather than rendering
  // nothing.
  const tabs = TABS_BY_ROLE[role];
  const tab: TabId = tabs.some((t) => t.id === rawTab) ? rawTab : "master";

  function startEdit() {
    if (property) {
      setForm(buildPropertyForm(property));
      setTenantId(property.tenant_id);
      setParentId(property.parent_id != null ? String(property.parent_id) : "");
    }
    setEditing(true);
  }

  function handleChange(name: string, value: string) {
    setForm((f) => ({ ...f, [name]: value }));
  }

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      const payload = propertyFormPayload(form);
      // Badge is editable on create AND edit (CRM pattern — cross-tenant module).
      payload.tenant_id = tenantId ?? user?.default_tenant_id ?? null;
      // Explicit null detaches a unit from its building — unlike tenant_id,
      // where null means "field not set" and the badge stays.
      payload.parent_id = parentId ? Number(parentId) : null;
      if (isNew) {
        const res = await api.post("/properties", payload);
        qc.invalidateQueries({ queryKey: ["properties"] });
        qc.invalidateQueries({ queryKey: ["properties-roi-summary"] });
        toast("Property created.");
        navigate(`/rentals/${res.data.id}`, { replace: true });
      } else {
        await api.put(`/properties/${id}`, payload);
        qc.invalidateQueries({ queryKey: ["property", id] });
        qc.invalidateQueries({ queryKey: ["properties"] });
        setEditing(false);
        toast("Saved.");
      }
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setSaveError(typeof detail === "string" ? detail : "Could not save — check the fields and try again.");
    } finally {
      setSaving(false);
    }
  }

  async function toggleActive() {
    if (!property) return;
    try {
      await api.put(`/properties/${property.id}`, { is_active: !property.is_active });
      qc.invalidateQueries({ queryKey: ["property", id] });
      qc.invalidateQueries({ queryKey: ["properties"] });
      toast(property.is_active ? "Property deactivated." : "Property reactivated.");
    } catch {
      toast("Could not update.", "error");
    }
  }

  async function deleteProperty() {
    if (!property) return;
    try {
      await api.delete(`/properties/${property.id}`);
      qc.invalidateQueries({ queryKey: ["properties"] });
      toast("Property deleted.");
      navigate("/rentals");
    } catch (err) {
      // 409 now has two causes, and telling the user the wrong one sends them
      // looking for bookings that are not there. The backend's sentence is the
      // precise one — show it and keep the generic text as the fallback.
      const res = (err as { response?: { status?: number; data?: { detail?: string } } })?.response;
      const detail = res?.data?.detail;
      toast(
        res?.status === 409 && typeof detail === "string"
          ? detail
          : "Could not delete this property.",
        "error",
      );
      setConfirmDelete(false);
    }
  }

  // See `PageState` — a page-replacing return keeps the bell and the `?`.
  if (!isNew && isLoading) {
    return <PageState title="Property" state="loading" />;
  }
  if (!isNew && isError) {
    return (
      <PageState
        title="Property"
        state="error"
        message="Could not load this property."
        action={
          <Link to="/rentals">
            <Button>Back to Rentals</Button>
          </Link>
        }
      />
    );
  }

  const p = property;
  const name = p ? p.name : "New property";

  // The building as picked IN THE FORM, not as stored — so detaching a unit
  // drops the placeholders and choosing a building shows what it brings.
  const formBuilding = parentId
    ? allProperties.find((x) => x.id === Number(parentId))
    : undefined;
  // An empty building field on a unit shows the building's value greyed out,
  // with the same marker as the read view. Typing overrides it; clearing it
  // makes the unit inherit again.
  function inheritProps(field: InheritedField) {
    const value = inheritedValue(form, field, formBuilding);
    return value === null
      ? {}
      : { placeholder: value, labelSuffix: <InheritedNote building={formBuilding} plain /> };
  }

  const editForm = (
    <div className="space-y-5">
      <SectionHeading title="Property" flush />
      <div className="grid grid-cols-2 gap-4">
        <EditField label="Name *" name="name" value={form.name} onChange={handleChange} />
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Type</label>
          <Input
            list="property-type-suggestions"
            value={form.type}
            onChange={(ev) => handleChange("type", ev.target.value)}
            placeholder="house, apartment, …"
          />
          {/* Free text with suggestions — the inventory will grow beyond today's values. */}
          <datalist id="property-type-suggestions">
            {typeSuggestions.map((t) => <option key={t} value={t} />)}
          </datalist>
        </div>
        <EditField label="Bedrooms" name="bedrooms" value={form.bedrooms} onChange={handleChange} type="number" />
        <EditField label="Max guests" name="max_guests" value={form.max_guests} onChange={handleChange} type="number" />
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Company badge</label>
          <Select
            value={tenantId ?? user?.default_tenant_id ?? ""}
            onChange={(ev) => setTenantId(Number(ev.target.value))}
          >
            {tenants.map((t) => <option key={t.id} value={t.id}>{t.display_name}</option>)}
          </Select>
          <p className="text-xs text-gray-400 mt-1">
            Badge only — rentals are maintained across both companies.
          </p>
        </div>
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">Belongs to building</label>
          <Select value={parentId} onChange={(ev) => setParentId(ev.target.value)}>
            <option value="">— Standalone —</option>
            {/* Only roots of the SAME company: units live exactly one level
                deep, and a unit and its building must share a company. The
                backend refuses either violation with its own 422; this list
                keeps the picker from offering the mistake in the first place. */}
            {allProperties
              .filter((x) => x.parent_id === null && x.id !== property?.id
                && x.tenant_id === (tenantId ?? user?.default_tenant_id))
              .map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </Select>
          <p className="text-xs text-gray-400 mt-1">
            Leave empty for a property that is rented out as a whole. A building
            is never booked; its units are.
          </p>
        </div>
      </div>
      <div>
        <label className="block text-xs font-medium text-gray-500 mb-1.5">Description</label>
        <Textarea
          value={form.description}
          onChange={(ev) => handleChange("description", ev.target.value)}
          rows={3}
        />
      </div>

      <CalendarColorField
        value={form.calendar_color}
        onChange={(v) => handleChange("calendar_color", v)}
        fallback={p?.calendar_color ? null : p?.calendar_color_effective ?? null}
        inBuilding={Boolean(parentId)}
      />

      {/* RENT-FIN-3: what the unit can do, not a name in the code. */}
      <div>
        <label className="flex items-center gap-2 text-sm text-gray-700 cursor-pointer select-none">
          <input
            type="checkbox"
            checked={form.bed_can_be_split === "true"}
            onChange={(ev) => handleChange("bed_can_be_split", ev.target.checked ? "true" : "")}
          />
          The bed can be a double or two singles
        </label>
        <p className="text-xs text-gray-400 mt-1">
          Guests of this unit get the pre-arrival mail with the bed question automatically,
          7 days before arrival. Their answer goes on the booking and the week sheet.
        </p>
      </div>

      <SectionHeading title="Location" />
      <div className="grid grid-cols-2 gap-4">
        <div className="col-span-2">
          <EditField label="Address" name="address" value={form.address} onChange={handleChange} {...inheritProps("address")} />
        </div>
        <div className="col-span-2">
          <EditField label="Google Maps link" name="google_maps_url" value={form.google_maps_url} onChange={handleChange} type="url" {...inheritProps("google_maps_url")} />
          <p className="text-xs text-gray-400 mt-1">
            Open the place in Google Maps, hit Share → Copy link, paste it here.
          </p>
        </div>
      </div>

      <SectionHeading title="Guest information" />
      <div className="grid grid-cols-2 gap-4">
        <div className="col-span-2">
          <EditField label="Guest site slug" name="guest_slug" value={form.guest_slug} onChange={handleChange} />
          <p className="text-xs text-gray-400 mt-1">
            The unit's address on the guest site, e.g. mountain-view-studio. From it the
            ERP builds the guest folder, "before booking" and indemnity links for every booking, in
            the guest's language, and matches incoming online indemnities to this unit.
          </p>
        </div>
        <div className="col-span-2">
          <EditField label="Guest booklet URL" name="guest_booklet_url" value={form.guest_booklet_url} onChange={handleChange} type="url" {...inheritProps("guest_booklet_url")} />
          <p className="text-xs text-gray-400 mt-1">
            Fallback for units without a guest site slug. Available in email templates as
            {" "}<code className="bg-gray-100 rounded px-1 py-0.5">{"{{booklet_url}}"}</code>, used by
            the booking confirmation and the arrival emails.
          </p>
        </div>
      </div>

      <SectionHeading title="Prepaid electricity meter" />
      <div className="grid grid-cols-2 gap-4">
        <EditField label="Meter no." name="electricity_meter_number" value={form.electricity_meter_number} onChange={handleChange} {...inheritProps("electricity_meter_number")} />
        <EditField label={`Price per kWh (${currencyOf(tenantId ?? property?.tenant_id)})`} name="electricity_price_per_kwh" value={form.electricity_price_per_kwh} onChange={handleChange} type="number" {...inheritProps("electricity_price_per_kwh")} />
      </div>
      <p className="text-xs text-gray-400 -mt-2">
        Fixed tariff — the electricity cost is derived from the meter readings on each booking × this
        price, never typed in by hand. Water costs, if any, go into the ledger manually.
      </p>

      {/* Form footer: confirm on the right, like every other form (14-B). */}
      <div className="space-y-2 pt-3 border-t border-border">
        {saveError && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{saveError}</p>}
        <div className="flex items-center justify-end gap-2">
          {isNew ? (
            <Link to="/rentals">
              <Button variant="ghost">Cancel</Button>
            </Link>
          ) : (
            <Button variant="ghost" onClick={() => { setEditing(false); setSaveError(null); }}>
              Cancel
            </Button>
          )}
          <Button variant="primary" onClick={save} disabled={saving || !form.name}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="max-w-5xl space-y-4">
      {/* D155: title, badges and the one filled action moved out of the card
          into `PageHeader` — the only bar carrying the bell and the `?`. */}
      <PageHeader
        title={
          <span className="flex items-center gap-2 flex-wrap">
            {isNew ? "New property" : editing ? `Edit ${name}` : name}
            {!editing && p && (
              <>
                <TenantBadge tenantId={p.tenant_id} short />
                {!p.is_active && <Badge tone="neutral">Inactive</Badge>}
              </>
            )}
          </span>
        }
        actions={
          !editing && !isNew && tab === "master" ? (
            <Button variant="primary" onClick={startEdit}>Edit</Button>
          ) : undefined
        }
      />

      {/* Breadcrumb — Rentals › Building › Unit (Session RS). The middle step
          only appears for a unit; for everything else the trail is what it was. */}
      <nav className="flex items-center gap-2 text-sm text-gray-400 flex-wrap">
        <Link to="/rentals" className="hover:text-gray-700 hover:underline">Rentals</Link>
        {building && (
          <>
            <span>/</span>
            <Link to={`/rentals/${building.id}`} className="hover:text-gray-700 hover:underline">
              {building.name}
            </Link>
          </>
        )}
        <span>/</span>
        <span className="text-gray-700">{name}</span>
      </nav>

      <Card className="p-6 space-y-5">

        {/* Tabs (hidden while creating; flex-wrap, no overflow-x — see the
            EmployeeDetailPage note on the 1px-scrollbar trap). */}
        {!isNew && !editing && (
          <div className="flex flex-wrap border-b border-border gap-1 -mb-1">
            {tabs.map((t) => (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={cx(
                  "px-3.5 py-2 text-sm whitespace-nowrap border-b-2 -mb-px transition-colors",
                  // 38px, 4px apart — the audit's `tight` bucket, and this strip
                  // is how you move around a property on a phone (23-D). Found
                  // only once the sweep covered DETAIL pages, not just the
                  // top-level routes.
                  TOUCH_TARGET,
                  "inline-flex items-center",
                  tab === t.id
                    ? "border-accent-500 text-accent-700 font-medium"
                    : "border-transparent text-gray-500 hover:text-gray-800",
                )}
              >
                {t.label}
              </button>
            ))}
          </div>
        )}

        {/* Content */}
        {isNew || editing ? (
          editForm
        ) : p ? (
          <>
            {tab === "master" && (
              <>
                {role === "unit" && (
                  <p className="text-xs text-gray-500 bg-card-raised border border-border rounded-lg px-3 py-2">
                    This is a unit of{" "}
                    <Link to={`/rentals/${building?.id}`} className="text-accent-600 hover:underline">
                      {building?.name ?? "its building"}
                    </Link>
                    . Address, map link, guest booklet and the electricity meter come from the
                    building unless this unit sets its own. Finances are kept per building —{" "}
                    <Link to={`/rentals/${building?.id}?tab=finance`} className="text-accent-600 hover:underline">
                      open its Finance tab ↗
                    </Link>
                    , where this unit can be picked under “Booked on”.
                  </p>
                )}
                {role === "building" && (
                  <p className="text-xs text-gray-500 bg-card-raised border border-border rounded-lg px-3 py-2">
                    This is a building with {p.child_ids.length} unit
                    {p.child_ids.length !== 1 ? "s" : ""}. A building is never booked — guests book
                    a unit. Bookings, calendar feeds and checklists therefore live on the units;
                    the money is kept here.
                  </p>
                )}
                <MasterDataView p={p} building={building} />
                {role !== "building" && (
                  <div className="pt-4 border-t border-border">
                    <NightsBridgeNames propertyId={p.id} unitName={p.name} />
                  </div>
                )}
                {/* Rare and destructive moves at the foot, away from everyday
                    controls — the shared "Other actions" rule. */}
                <div className="pt-4 border-t border-border">
                  <SectionHeading title="Other actions" flush />
                  <div className="mt-3 flex items-center gap-2 flex-wrap">
                    <Button size="sm" onClick={toggleActive}>
                      {p.is_active ? "Deactivate property" : "Reactivate property"}
                    </Button>
                    {isAdmin && (
                      confirmDelete ? (
                        <span className="ml-auto flex items-center gap-2 text-xs">
                          <span className="text-gray-500">Delete permanently? Only possible without booking or ledger history.</span>
                          <Button variant="danger" size="sm" onClick={deleteProperty}>Confirm delete</Button>
                          <Button variant="ghost" size="sm" onClick={() => setConfirmDelete(false)}>Cancel</Button>
                        </span>
                      ) : (
                        <Button variant="danger-ghost" size="sm" className="ml-auto" onClick={() => setConfirmDelete(true)}>
                          Delete…
                        </Button>
                      )
                    )}
                  </div>
                </div>
              </>
            )}
            {tab === "units" && (
              <div className="space-y-3">
                <SectionHeading title="Units" flush />
                {units.length === 0 ? (
                  <p className="text-sm text-gray-400">No units yet.</p>
                ) : (
                  <ul className="divide-y divide-border">
                    {units.map((u) => (
                      <li key={u.id}>
                        <Link
                          to={`/rentals/${u.id}`}
                          className={cx(
                            "flex items-center gap-3 -mx-1 px-1 rounded hover:bg-card-raised transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                            TOUCH_TARGET,
                          )}
                        >
                          <span className="flex-1 min-w-0 truncate text-sm text-gray-900">
                            {unitLabel(u)}
                          </span>
                          <span className="text-xs text-gray-400 whitespace-nowrap">
                            {[u.type, u.bedrooms != null ? `${u.bedrooms} bed${u.bedrooms !== 1 ? "s" : ""}` : null]
                              .filter(Boolean).join(" · ") || "—"}
                          </span>
                          {!u.is_active && <Badge tone="neutral">Inactive</Badge>}
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-xs text-gray-400">
                  Add a unit from Rentals → New property and pick this building under
                  “Belongs to building”.
                </p>
              </div>
            )}
            {tab === "bookings" && <BookingsTab property={p} />}
            {tab === "checklist" && <ChecklistTab propertyId={p.id} />}
            {tab === "inventory" && <InventoryTab property={p} />}
            {tab === "files" && <FilesTab propertyId={p.id} />}
            {tab === "finance" && (
              <FinanceTab propertyId={p.id} currency={currencyOf(p.tenant_id)} bookableProperties={[p, ...units]} />
            )}
          </>
        ) : null}
      </Card>
    </div>
  );
}


/** GS-2: the unit's colour in both calendars, like the colour of its key.
 *  Empty = the building's colour, else an automatic one, so only the units
 *  that need a fixed colour have to be touched. */
function CalendarColorField({ value, onChange, fallback, inBuilding }: {
  value: string;
  onChange: (value: string) => void;
  fallback: string | null;
  inBuilding: boolean;
}) {
  const shown = value || fallback;
  return (
    <div>
      <label htmlFor="calendar-color" className="block text-xs font-medium text-gray-500 mb-1.5">
        Calendar colour
      </label>
      <div className="flex items-center gap-2">
        <Select id="calendar-color" value={value} onChange={(ev) => onChange(ev.target.value)}>
          <option value="">{inBuilding ? "Same as the building" : "Automatic"}</option>
          {CALENDAR_COLORS.map((c) => (
            <option key={c} value={c}>{CALENDAR_COLOR_STYLE[c].label}</option>
          ))}
        </Select>
        <ColorSwatch token={shown} />
      </div>
      <p className="text-xs text-gray-400 mt-1">
        Bookings of this unit wear this colour in the booking calendar and the main calendar, e.g. the
        colour of its key. Empty takes the building's colour, or an automatic one.
      </p>
    </div>
  );
}
