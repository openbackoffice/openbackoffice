import { beforeEach, describe, expect, it } from "vitest";
import {
  apiToBusinessLocal,
  businessLocalToApi,
  businessTimeLabel,
  formatDate,
  formatDateTime,
  formatDayShort,
  parseApi,
} from "./datetime";
import { currencySymbol, formatAmount, setRegional } from "./regional";
import { formatMoney } from "./invoiceFormat";

/** the bot's values, which these numbers were written against (NI-2 b2: the
 *  zone is the installation's now, and the module default is neutral UTC). */
const INSTANCE_A = { timeZone: "Africa/Johannesburg", currency: "ZAR", locale: "en-ZA" };
const ZURICH = { timeZone: "Europe/Zurich", currency: "CHF", locale: "en-CH" };

beforeEach(() => setRegional(INSTANCE_A));

/** The timezone contract, in both directions and against stated numbers.
 *
 *  ⚠️ **The numbers are the test.** "Not silently shifted" allows three
 *  contradictory expectations, and a test written against that phrasing records
 *  whatever the code happens to do instead of checking it.
 *
 *  ⚠️ And the round trip alone is NOT enough, which is why each direction is
 *  pinned separately first: two conversions that cancel each other out look
 *  perfectly correct on screen and store the wrong instant. That is the failure
 *  this file exists to catch, and the reason the hand-run gate in SO-2 Teil A
 *  says to open the database rather than trust the form.
 */
describe("scheduling times (SO-2 Teil A)", () => {
  it("reads a business-time input as UTC two hours earlier", () => {
    // 09:00 at the farm is 07:00 UTC. SAST is UTC+2 all year — South Africa
    // keeps no daylight saving.
    expect(businessLocalToApi("2026-08-22T09:00")).toBe("2026-08-22T07:00:00");
    expect(businessLocalToApi("2026-12-24T18:30")).toBe("2026-12-24T16:30:00");
  });

  it("crosses midnight the right way", () => {
    // 00:30 SAST is 22:30 the PREVIOUS day in UTC — the case where an off-by-one
    // on the date is invisible in the time field.
    expect(businessLocalToApi("2026-08-22T00:30")).toBe("2026-08-21T22:30:00");
  });

  it("hands an empty field back empty rather than turning it into now", () => {
    expect(businessLocalToApi("")).toBe("");
    expect(apiToBusinessLocal(null)).toBe("");
    expect(apiToBusinessLocal(undefined)).toBe("");
  });

  it("renders a stored UTC instant back as the business time it was meant to be", () => {
    expect(apiToBusinessLocal("2026-08-22T07:00:00")).toBe("2026-08-22T09:00");
    expect(apiToBusinessLocal("2026-08-21T22:30:00")).toBe("2026-08-22T00:30");
  });

  it("round-trips, on top of each direction being pinned on its own", () => {
    for (const local of ["2026-08-22T09:00", "2027-01-01T00:00", "2026-06-30T23:59"]) {
      expect(apiToBusinessLocal(businessLocalToApi(local))).toBe(local);
    }
  });

  it("still reads an un-zoned API timestamp as UTC, not as local time", () => {
    // The bug SO-1's feedback round paid for: `new Date("2026-08-22T07:00:00")`
    // is LOCAL time per the ES spec, so a post made at 01:30 SAST would file
    // under the wrong day.
    expect(parseApi("2026-08-22T07:00:00").toISOString()).toBe("2026-08-22T07:00:00.000Z");
    expect(parseApi("2026-08-22T07:00:00Z").toISOString()).toBe("2026-08-22T07:00:00.000Z");
    expect(parseApi("2026-08-22T09:00:00+02:00").toISOString()).toBe(
      "2026-08-22T07:00:00.000Z",
    );
  });

  it("displays business time regardless of where the reader sits", () => {
    // Pinned to the zone rather than the viewer, so the same instant reads the
    // same from Riverbend and from Switzerland.
    expect(formatDateTime("2026-08-22T07:00:00")).toContain("09:00");
  });
});

describe("the installation's zone and format (NI-2 b2)", () => {
  it("falls back to neutral values when the installation never chose", () => {
    setRegional(null);
    expect(formatDateTime("2026-08-22T07:00:00")).toContain("07:00");
    expect(businessTimeLabel(new Date("2026-08-22T07:00:00Z"))).toBe("UTC");
  });

  it("labels the zone the way juniper always did", () => {
    expect(businessTimeLabel(new Date("2026-08-22T07:00:00Z"))).toBe("SAST");
  });

  it("reads a Zurich input across summer time, where the refinement pass matters", () => {
    setRegional(ZURICH);
    // Summer: CEST, UTC+2. Winter: CET, UTC+1.
    expect(businessLocalToApi("2026-08-22T09:00")).toBe("2026-08-22T07:00:00");
    expect(businessLocalToApi("2026-12-24T09:00")).toBe("2026-12-24T08:00:00");
    // The night the clocks go forward (29 March 2026, 02:00 -> 03:00): 03:30
    // exists only as CEST. A single pass using the offset at the naive guess
    // (still CET) would land an hour off.
    expect(businessLocalToApi("2026-03-29T03:30")).toBe("2026-03-29T01:30:00");
    expect(apiToBusinessLocal("2026-12-24T08:00:00")).toBe("2026-12-24T09:00");
    expect(businessTimeLabel(new Date("2026-08-22T07:00:00Z"))).toBe("CEST");
  });

  it("formats numbers and money in the chosen locale", () => {
    expect(formatMoney("1234.5", "ZAR")).toBe("ZAR 1 234,50");
    setRegional(ZURICH);
    // The apostrophe is ICU's: "'" in Node's data, "’" in current browsers.
    expect(formatAmount(1234.5)).toMatch(/^1['’]234\.50$/);
    expect(formatMoney("1234.5", "CHF")).toMatch(/^CHF 1['’]234\.50$/);
  });

  it("signs only what nobody misreads", () => {
    expect(currencySymbol("ZAR")).toBe("R");
    expect(currencySymbol("eur")).toBe("€");
    expect(currencySymbol("USD")).toBe("USD");
    expect(currencySymbol(null)).toBe("");
  });
});

describe("formatDate", () => {
  it("writes a stored day as that day, whatever zone the reader sits in", () => {
    expect(formatDate("2026-08-01")).toBe("01 Aug 2026");
    expect(formatDate("1982-03-21")).toBe("21 Mar 1982");
  });
  it("puts an instant on the day it fell on here", () => {
    expect(formatDate("2026-12-28T23:30:00")).toBe("29 Dec 2026");
  });
  it("has one sign for nothing", () => {
    expect(formatDate(null)).toBe("–");
    expect(formatDate(undefined, "never")).toBe("never");
  });
});

describe("formatDayShort", () => {
  it("leaves out the year only when it is this one", () => {
    const year = new Date().getUTCFullYear();
    expect(formatDayShort(`${year}-01-05`)).toBe("05 Jan");
    expect(formatDayShort("2019-01-05")).toBe("05 Jan 2019");
  });
});
