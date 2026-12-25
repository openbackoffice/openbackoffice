import { describe, expect, it } from "vitest";
import { buildPropertyForm, inheritedValue, propertyFormPayload } from "./propertyForm";
import type { Property } from "./types";

/* The bug these guard against (GS-2): a unit's response carries the BUILDING's
 * values in every field the unit left empty, the form copied them in, and Save
 * wrote them back as the unit's own. The unit then stopped inheriting, with no
 * error anywhere, until the building changed and the unit did not follow.
 *
 * The round trip below is the one a person makes: open a unit, change the
 * name, save. The backend half of the contract (null keeps the inheritance) is
 * `test_d_saving_the_form_keeps_the_inheritance` in test_property_units.py. */

function prop(overrides: Partial<Property>): Property {
  return {
    id: 1, tenant_id: 1, parent_id: null, child_ids: [], inherited_fields: [],
    name: "", type: null, description: null, address: null, google_maps_url: null,
    bedrooms: null, max_guests: null, guest_booklet_url: null, guest_slug: null,
    electricity_meter_number: null, electricity_price_per_kwh: null,
    ...overrides,
  } as Property;
}

const building = prop({
  id: 10, name: "Hilltop Studios", child_ids: [11],
  address: "1 Fynbos Lane", google_maps_url: "https://maps.example/b",
  guest_booklet_url: "https://booklet.example/b",
  electricity_meter_number: "B-0001", electricity_price_per_kwh: "3.50",
});

// As the API serves it: effective values in, `inherited_fields` naming them.
// The meter number is the unit's own.
const unit = prop({
  id: 11, parent_id: 10, name: "Lake Side Studio",
  address: "1 Fynbos Lane", google_maps_url: "https://maps.example/b",
  guest_booklet_url: "https://booklet.example/b",
  electricity_meter_number: "U-0042", electricity_price_per_kwh: "3.50",
  inherited_fields: ["address", "google_maps_url", "guest_booklet_url", "electricity_price_per_kwh"],
});

describe("buildPropertyForm", () => {
  it("leaves inherited fields empty and keeps the unit's own values", () => {
    const form = buildPropertyForm(unit);
    expect(form.address).toBe("");
    expect(form.google_maps_url).toBe("");
    expect(form.guest_booklet_url).toBe("");
    expect(form.electricity_price_per_kwh).toBe("");
    expect(form.electricity_meter_number).toBe("U-0042");
    expect(form.name).toBe("Lake Side Studio");
  });

  it("fills every field of a building, which inherits nothing", () => {
    const form = buildPropertyForm(building);
    expect(form.address).toBe("1 Fynbos Lane");
    expect(form.electricity_price_per_kwh).toBe("3.50");
  });
});

describe("renaming a unit and saving", () => {
  it("sends null for every inherited field, so the unit keeps inheriting", () => {
    const form = { ...buildPropertyForm(unit), name: "Lake Side Studio (renamed)" };
    const payload = propertyFormPayload(form);
    expect(payload.name).toBe("Lake Side Studio (renamed)");
    for (const field of unit.inherited_fields) {
      expect(payload[field], field).toBeNull();
    }
    expect(payload.electricity_meter_number).toBe("U-0042");
  });
});

describe("inheritedValue (the placeholder)", () => {
  const form = buildPropertyForm(unit);

  it("shows the building's value in an empty field", () => {
    expect(inheritedValue(form, "address", building)).toBe("1 Fynbos Lane");
  });

  it("shows nothing where the unit has its own value", () => {
    expect(inheritedValue(form, "electricity_meter_number", building)).toBeNull();
  });

  it("shows the building's value again once an own value is cleared", () => {
    const cleared = { ...form, electricity_meter_number: "  " };
    expect(inheritedValue(cleared, "electricity_meter_number", building)).toBe("B-0001");
  });

  it("shows nothing without a building, or when the building has no value", () => {
    expect(inheritedValue(form, "address", undefined)).toBeNull();
    expect(inheritedValue(form, "address", { ...building, address: "" })).toBeNull();
  });
});
