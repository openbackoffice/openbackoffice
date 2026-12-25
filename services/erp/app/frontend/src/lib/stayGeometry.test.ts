import { describe, expect, it } from "vitest";
import { calendarEnd, stayInsets } from "./stayGeometry";

// Week row of the December 2026 screenshot: Mon 14 … Sun 20, then Mon 21 … Sun 27.
const d = (day: number) => new Date(2026, 11, day);
const ROW_14 = d(14);
const ROW_21 = d(21);

/** Absolute cell coordinates of the drawn bar, to compare two stays. */
function span(checkIn: Date, checkOut: Date, rowStart: Date) {
  const end = calendarEnd(checkOut);
  const i = stayInsets(checkIn, checkOut, end, rowStart)!;
  const ci = Math.round((checkIn.getTime() - rowStart.getTime()) / 864e5);
  const lastCell = Math.round((end.getTime() - rowStart.getTime()) / 864e5) - 1;
  const segStart = Math.max(ci, 0);
  const cells = Math.min(lastCell, 6) - segStart + 1;
  return { from: segStart + (i.left / 100) * cells, to: segStart + cells - (i.right / 100) * cells };
}

describe("calendarEnd", () => {
  it("is the check-out date itself, except on a Monday", () => {
    expect(calendarEnd(d(23))).toEqual(d(23)); // Wednesday
    expect(calendarEnd(d(21))).toEqual(d(22)); // Monday: the morning lives in the next row
  });
});

describe("stayInsets", () => {
  it("starts at noon on check-in and ends at noon on check-out", () => {
    // Julian Birkwood, Wed 16 → Wed 23: across a row edge.
    expect(span(d(16), d(23), ROW_14)).toEqual({ from: 2.5, to: 7 });
    expect(span(d(16), d(23), ROW_21)).toEqual({ from: 0, to: 2.5 });
  });

  it("one night is the right half of one cell and the left half of the next", () => {
    expect(span(d(15), d(16), ROW_14)).toEqual({ from: 1.5, to: 2.5 });
  });

  it("back to back on one unit: the two bars meet at noon of the turnover day", () => {
    const leaving = span(d(14), d(17), ROW_14);
    const arriving = span(d(17), d(19), ROW_14);
    expect(leaving.to).toBe(3.5);
    expect(arriving.from).toBe(3.5);
  });

  it("a free night between two stays is a visible gap of one full cell", () => {
    const first = span(d(14), d(16), ROW_14);
    const second = span(d(17), d(19), ROW_14);
    expect(second.from - first.to).toBe(1);
  });

  it("a Monday check-out still shows its morning in the next row", () => {
    // Fri 18 → Mon 21: the row of the 14th ends at Sunday's edge, the row of
    // the 21st carries the half day the guest is still there.
    expect(span(d(18), d(21), ROW_14)).toEqual({ from: 4.5, to: 7 });
    expect(span(d(18), d(21), ROW_21)).toEqual({ from: 0, to: 0.5 });
  });

  it("a Sunday check-in ends its row at the edge and continues on Monday", () => {
    expect(span(d(20), d(23), ROW_14)).toEqual({ from: 6.5, to: 7 });
    expect(span(d(20), d(23), ROW_21)).toEqual({ from: 0, to: 2.5 });
  });

  it("reports which edges are real arrivals and departures", () => {
    const end = calendarEnd(d(23));
    expect(stayInsets(d(16), d(23), end, ROW_14)).toMatchObject({ startsInside: true, endsInside: false });
    expect(stayInsets(d(16), d(23), end, ROW_21)).toMatchObject({ startsInside: false, endsInside: true });
  });

  it("is null for a row the stay does not reach", () => {
    expect(stayInsets(d(1), d(3), d(3), ROW_14)).toBeNull();
  });
});
