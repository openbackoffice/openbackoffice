import { addDays, differenceInCalendarDays, getDay } from "date-fns";

/** Where a stay's bar sits inside one week row of the booking calendar.
 *
 *  the operator, 2026-11-11: a stay belongs in the SECOND half of its check-in day
 *  and the FIRST half of its check-out day. Until then a bar filled whole day
 *  cells from check-in up to the night before departure, so a guest leaving
 *  on the 25th read as leaving on the 24th, and a free night between two
 *  stays was hard to tell from a turnover.
 *
 *  react-big-calendar only places all-day events on whole cells. The bar
 *  keeps that placement (so the library still packs rows, opens popups and
 *  handles clicks) and is then pulled in or pushed out by a margin, in percent
 *  of its own segment: a half cell on a segment of n cells is 50/n percent.
 *
 *  The library sees each stay as its NIGHTS (check-in up to, not including,
 *  check-out). Two stays back to back on one unit therefore don't overlap for
 *  the packer and share a line, touching at noon on the turnover day. The
 *  checkout morning is drawn by letting the last night's bar run half a cell
 *  past its segment. */

/** The end date the calendar library gets for a stay.
 *
 *  Normally the check-out date itself (exclusive). When check-out is a Monday,
 *  the first column of a week row, the checkout morning sits in a row the
 *  stay would otherwise not reach, so the stay is given that day too. */
export function calendarEnd(checkOut: Date): Date {
  return getDay(checkOut) === 1 ? addDays(checkOut, 1) : checkOut;
}

export interface Insets {
  /** Margin on the left, in percent of the segment width. */
  left: number;
  /** Margin on the right, in percent of the segment width. Negative runs past. */
  right: number;
  /** True where the bar ends inside a cell (a real arrival or departure),
   *  so the caller can leave a hairline gap to the next stay. */
  startsInside: boolean;
  endsInside: boolean;
}

/** The insets of one stay in the row starting at `rowStart` (`rowDays` wide).
 *
 *  `end` is what the library was given (see `calendarEnd`). Returns null when
 *  the stay has no cell in this row. */
export function stayInsets(
  checkIn: Date,
  checkOut: Date,
  end: Date,
  rowStart: Date,
  rowDays = 7,
): Insets | null {
  const ci = differenceInCalendarDays(checkIn, rowStart);
  const co = differenceInCalendarDays(checkOut, rowStart);
  const lastCell = differenceInCalendarDays(end, rowStart) - 1;
  const segStart = Math.max(ci, 0);
  const segEnd = Math.min(lastCell, rowDays - 1);
  const cells = segEnd - segStart + 1;
  if (cells <= 0) return null;

  // In cell units: cell d spans [d, d + 1]. Occupied from noon of check-in to
  // noon of check-out, clipped to this row.
  const drawStart = Math.max(ci + 0.5, 0);
  const drawEnd = Math.min(co + 0.5, rowDays);
  return {
    left: ((drawStart - segStart) / cells) * 100,
    right: ((segEnd + 1 - drawEnd) / cells) * 100,
    startsInside: ci + 0.5 >= 0,
    endsInside: co + 0.5 <= rowDays,
  };
}
