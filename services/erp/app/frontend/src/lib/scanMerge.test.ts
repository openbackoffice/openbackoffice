import { describe, it, expect } from "vitest";
import { splitScanResult } from "./scanMerge";

// The promise under test: a scan fills what is empty and OFFERS what disagrees.
// If this ever starts returning a conflict as a fill, the symptom is not an
// error — it is a blurry photo quietly replacing a name the office typed, and
// nobody finding out until payroll or SARS.

describe("splitScanResult", () => {
  it("fills empty boxes and leaves the rest alone", () => {
    const { fills, conflicts } = splitScanResult(
      { id_number: "9102140001889", date_of_birth: "1991-02-14" },
      { first_name: "Nomsa" },
      { first_name: "office" },
    );
    expect(fills).toEqual({ id_number: "9102140001889", date_of_birth: "1991-02-14" });
    expect(conflicts).toEqual([]);
  });

  it("never overwrites what the office pre-filled — it offers", () => {
    const { fills, conflicts } = splitScanResult(
      { last_name: "Ndlovu" },
      { last_name: "Dlamini" },
      { last_name: "office" },
    );
    expect(fills).toEqual({});
    expect(conflicts).toEqual([
      { field: "last_name", existing: "Dlamini", scanned: "Ndlovu", existingOrigin: "office" },
    ]);
  });

  it("never overwrites what the person typed either", () => {
    const { conflicts } = splitScanResult(
      { first_name: "Nomusa" },
      { first_name: "Nomsa" },
      { first_name: "typed" },
    );
    expect(conflicts[0].existingOrigin).toBe("typed");
  });

  it("treats unknown provenance as the person's own", () => {
    // The safer thing to be wrong about: it produces "You entered", which never
    // wrongly attributes someone's own correction to the office.
    const { conflicts } = splitScanResult({ phone: "083 1" }, { phone: "083 2" }, {});
    expect(conflicts[0].existingOrigin).toBe("typed");
  });

  it("says nothing when the photo agrees with what is there", () => {
    const { fills, conflicts } = splitScanResult(
      { last_name: "Dlamini" },
      { last_name: "Dlamini" },
      { last_name: "office" },
    );
    expect(fills).toEqual({});
    expect(conflicts).toEqual([]);
  });

  it("ignores fields the model declined to read", () => {
    // `null` is how the scanner says "I could not read this" — it must never
    // clear a value that is already there.
    const { fills, conflicts } = splitScanResult(
      { id_number: null, nationality: "   " } as never,
      { id_number: "9102140001889" },
      { id_number: "typed" },
    );
    expect(fills).toEqual({});
    expect(conflicts).toEqual([]);
  });

  it("handles whitespace the way a phone keyboard produces it", () => {
    const { fills, conflicts } = splitScanResult(
      { last_name: "  Dlamini " },
      { last_name: "Dlamini" },
      { last_name: "office" },
    );
    expect(fills).toEqual({});
    expect(conflicts).toEqual([]);
  });
});
