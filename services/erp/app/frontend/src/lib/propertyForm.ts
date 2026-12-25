import type { Property } from "./types";

/* The edit form of a property, out of `RentalDetailPage` so the inheritance
 * rule can be tested without rendering the page.
 *
 * The rule: `PropertyOut` carries a unit's EFFECTIVE values — wherever the unit
 * left one of the five building fields empty, the response already holds the
 * building's value, and `inherited_fields` names those fields. Copying the
 * effective value into the form and saving it wrote the building's address in
 * as the unit's own, and from then on a change on the building no longer
 * reached the unit (found in GS-2). So an inherited field starts EMPTY here,
 * goes out as null, and the backend keeps inheriting; the building's value is
 * only shown as the placeholder. */

export type PropertyFormState = Record<string, string>;

/** Mirrors `INHERITED_FIELDS` in `backend/app/services/property_tree.py`. Only
 *  used to type the placeholder lookup; WHICH fields a unit currently inherits
 *  always comes from the server's `inherited_fields`, never from this list. */
export type InheritedField =
  | "address"
  | "google_maps_url"
  | "guest_booklet_url"
  | "electricity_meter_number"
  | "electricity_price_per_kwh";

export function buildPropertyForm(p?: Property): PropertyFormState {
  const inherited = new Set(p?.inherited_fields ?? []);
  // An inherited value is the building's, not this property's: leave it out.
  const own = (field: InheritedField) => (inherited.has(field) ? "" : p?.[field] ?? "");
  return {
    name: p?.name ?? "",
    type: p?.type ?? "",
    description: p?.description ?? "",
    address: own("address"),
    google_maps_url: own("google_maps_url"),
    bedrooms: p?.bedrooms != null ? String(p.bedrooms) : "",
    max_guests: p?.max_guests != null ? String(p.max_guests) : "",
    // Listing and iCal feed URLs are gone from the form (the operator, GS-1 review
    // round 2, 2026-10-08: "die braucht es nicht mehr" — bookings arrive from
    // the NightsBridge mails). Left out here rather than sent as null, so a
    // save never clears what is stored; the columns stay for an installation
    // that still syncs feeds (ICAL_SYNC_ENABLED).
    guest_booklet_url: own("guest_booklet_url"),
    guest_slug: p?.guest_slug ?? "",
    // GS-2: deliberately NOT an inherited field. Own and effective colour
    // travel separately (`calendar_color` / `calendar_color_effective`), so
    // the own value is safe to put in the form as it is.
    calendar_color: p?.calendar_color ?? "",
    electricity_meter_number: own("electricity_meter_number"),
    electricity_price_per_kwh: own("electricity_price_per_kwh"),
    // RENT-FIN-3: a tick, kept as "true" / "" like every field of this form.
    bed_can_be_split: p?.bed_can_be_split ? "true" : "",
  };
}

/** The form's own fields as a PUT/POST body. "" becomes null — for the five
 *  building fields that is what "inherit from the building" means (the
 *  backend's `_is_empty`). Tenant and parent are added by the caller. */
export function propertyFormPayload(form: PropertyFormState): Record<string, unknown> {
  const payload: Record<string, unknown> = Object.fromEntries(
    Object.entries(form).map(([k, v]) => [k, v || null]),
  );
  // Ints, not strings — "" already became null above, values become numbers.
  payload.bedrooms = form.bedrooms ? Number(form.bedrooms) : null;
  payload.max_guests = form.max_guests ? Number(form.max_guests) : null;
  // A boolean, never null: the column is NOT NULL.
  payload.bed_can_be_split = form.bed_can_be_split === "true";
  return payload;
}

/** The building's value for an empty field, i.e. what the unit will inherit
 *  if it is saved like this — or null when nothing would be inherited. Read
 *  live from the form, so clearing an own value shows at once what takes its
 *  place, and picking a building in the form shows what it brings. */
export function inheritedValue(
  form: PropertyFormState, field: InheritedField, building?: Property,
): string | null {
  if (!building || (form[field] ?? "").trim()) return null;
  const value = building[field];
  return value && value.trim() ? value : null;
}
