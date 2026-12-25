import { describe, expect, it } from "vitest";
import { hasPrepaidMeter, shortName, unitShort } from "./rentalsFormat";

// CAL-DENSE-1: the labels a one-night bar wears, where the full
// "Meadow Side Studio, Julian Birkwood" showed one letter.
describe("short calendar labels", () => {
  it("abbreviates a unit to its initials and drops the qualifier", () => {
    expect(unitShort("Meadow Side Studio")).toBe("MSS");
    expect(unitShort("Lake Side Studio")).toBe("LSS");
    expect(unitShort("Garden Retreat (Cottage)")).toBe("GR");
    expect(unitShort("Hilltop Studios")).toBe("HS");
  });

  it("keeps a one-word unit readable instead of reducing it to a letter", () => {
    expect(unitShort("Cottage")).toBe("Cott");
  });

  it("survives a missing name", () => {
    expect(unitShort(null)).toBe("?");
    expect(unitShort("")).toBe("?");
  });

  it("shortens a guest to first name and initial", () => {
    expect(shortName("Julian Birkwood")).toBe("Julian B.");
    expect(shortName("Paula Dora Elmwood")).toBe("Paula E.");
    expect(shortName("Madonna")).toBe("Madonna");
    expect(shortName(null)).toBe("");
  });
});

// OWN-ELEC (2026-12-21): the units draw their electricity through our own
// connection now, so nothing is read per stay. The meter NUMBER is the switch.
describe("hasPrepaidMeter", () => {
  it("is off without a number, on with one", () => {
    expect(hasPrepaidMeter({ electricity_meter_number: null })).toBe(false);
    expect(hasPrepaidMeter({ electricity_meter_number: "U-0042" })).toBe(true);
  });

  it("treats a blank number as none, like the backend's inheritance does", () => {
    expect(hasPrepaidMeter({ electricity_meter_number: "   " })).toBe(false);
  });

  it("says no while the property is still loading", () => {
    expect(hasPrepaidMeter(undefined)).toBe(false);
    expect(hasPrepaidMeter(null)).toBe(false);
  });
});
