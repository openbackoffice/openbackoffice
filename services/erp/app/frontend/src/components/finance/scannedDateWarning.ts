/* Does the date the scanner read deserve a second look? (EXP-1 follow-up)
 *
 * WHY THE CONFIRMATION STEP WAS NOT ENOUGH. The dialog already showed the
 * date, and a person already pressed Save. On 2026-12-11 a Jonsson Workwear
 * slip of 1 December 2026 was recorded, filed and paid as 12 January 2026:
 * the till prints `Print Date 12/1/2026` in M/D, the reader applied the South
 * African D/M convention, and the Nedbank card slip in the same photo —
 * `2026/12/01 10:12`, the same minute, year first — was never consulted. The
 * amount, R727, landed in the January column of Expenses_2026.xlsx.
 *
 * On a phone the date is one small field below the amount, prefilled and
 * looking correct, in a dialog whose whole promise is "photo, two taps, Save".
 * A field that is right nine times in ten is a field nobody reads the tenth
 * time. So the warning is not another field to check: it is a sentence that
 * appears only when the reading is doubtful, and it says what it would mean.
 *
 * ⚠️ WHAT THIS DELIBERATELY DOES NOT WARN ABOUT: a receipt from another
 * month. That was the first design and it is wrong here. Slips are handed in
 * late as a matter of course — three November receipts (63, 64, 65) were
 * filed in December — so a warning on every out-of-month date would fire most
 * of the time, and a warning that fires most of the time is a warning that
 * gets clicked past. The one that caught nobody's eye is the one that must
 * fire rarely.
 *
 * THE SIGNAL INSTEAD: the date reads both ways round (day <= 12), the two
 * readings fall in different months, and THE OTHER READING IS NEARER TO
 * TODAY. That is the shape of the actual damage: a misread pushes the receipt
 * away from the day it was photographed, into a month that is usually closed.
 *
 *   12 Jan vs 1 Dec, on 11 December   → the other reading is 10 days away
 *                                       instead of 333. Warn. (The real case.)
 *   5 Nov vs 11 May, on 11 December   → 5 November is already the nearer
 *                                       reading. A legitimately late slip,
 *                                       and the screen stays quiet.
 *   28 Nov, on 11 December            → no second reading at all. Quiet.
 *
 * Plus `ambiguous`, the backend's own flag: digits only, both numbers 12 or
 * lower, and nothing anywhere in the image settling which is the day. By
 * construction that is rare, and when the reader itself says it could not
 * tell, a person should look even if the distance test is calm.
 */

export interface ScannedDateWarningInput {
  /** The date as the form holds it, `yyyy-mm-dd`. */
  value: string;
  /** `issue_date_ambiguous` from the scan: the reader could not decide. */
  ambiguous?: boolean;
  /** Today, injected so the test does not depend on the clock. */
  today: Date;
}

const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

/** Reads `yyyy-mm-dd` as plain numbers. `new Date("2026-12-01")` is UTC
 *  midnight, which west of Greenwich is the day before — and this is about
 *  which date a person is looking at, not about an instant. */
function parts(value: string): { year: number; month: number; day: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
  if (!match) return null;
  const [year, month, day] = match.slice(1).map(Number);
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  return { year, month, day };
}

function daysApart(a: { year: number; month: number; day: number }, today: Date): number {
  const one = Date.UTC(a.year, a.month - 1, a.day);
  const other = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
  return Math.abs(one - other) / 86_400_000;
}

/** The sentence to show under the date field, or null for the usual case. */
export function scannedDateWarning({
  value,
  ambiguous,
  today,
}: ScannedDateWarningInput): string | null {
  const read = parts(value);
  if (!read) return null;
  // Day and month the other way round. Only a day of 12 or less has one, and
  // only a different month is worth saying: 3/3 reads the same either way.
  if (read.day > 12 || read.day === read.month) return null;
  const other = { year: read.year, month: read.day, day: read.month };

  const nearer = daysApart(other, today) < daysApart(read, today);
  if (!nearer && !ambiguous) return null;

  const taken = `${MONTHS[read.month - 1]} ${read.day}`;
  const instead = `${MONTHS[other.month - 1]} ${other.day}`;
  return nearer
    ? `This was read as ${taken} ${read.year}. If the slip prints the day and the month as digits it may be ${instead}, which is the one near today.`
    : `The date on this slip reads two ways. ${taken} was taken, check it is not ${instead}.`;
}
