/* The release step before an expense is written (EXP-1 follow-up).
 *
 * WHAT the operator ASKED FOR, in his words on 2026-12-11: "so wie bei einer bitcoin
 * transaktion: beleg-info ablegen für firma am datum, über betrag für
 * kategorie, so richtig? ja, freigeben". A wallet does not ask you to fill the
 * form again. It reads back what it is about to do, in one sentence, and waits
 * for yes.
 *
 * WHY IT DOES NOT ALWAYS APPEAR, which was the one real decision here. Always
 * is the tempting answer: a step that is always there is a step you can learn.
 * But the expense dialog exists to be used standing at a till, and a
 * confirmation whose content is right nine times in ten becomes the second tap
 * of a two-tap reflex — which is precisely the trap this whole round came out
 * of. The date field was shown, prefilled and plainly visible, and it was
 * wrong twice in three receipts because nobody had a reason to read it.
 *
 * So the step appears when there is something in it to read, and then it says
 * what. Three triggers, each measured rather than imagined:
 *
 *   1. The date reads two ways round (`scannedDateWarning`, which has its own
 *      long reasoning). Receipt 75 was recorded as 12 January for 1 December.
 *   2. The date is a long way from today. A slip handed in weeks late is
 *      normal here — three November receipts were filed in December — so the
 *      line is drawn well past that, at two months, where what is left is a
 *      mistyped year or a month that was never on the slip.
 *   3. No category. The receipt is still recorded (an uncategorised expense
 *      beats an unrecorded one), but it lands in the "Uncategorised" row of
 *      the year's sheet and somebody has to come back to it. Worth one
 *      sentence, especially as a typed-but-unadded category was silently
 *      dropped until today.
 *
 * The date is spelled out — "1 December 2026", never "01.12." — because the
 * whole failure being guarded against is two numbers trading places, and a
 * written-out month cannot trade places with anything.
 */

const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

/** Past this many days from today, a receipt's date is worth reading out loud.
 *
 *  Two months. Deliberately generous: receipts arrive late as a matter of
 *  course, and a threshold that catches those catches almost every expense,
 *  which is the same as catching none. What survives this far out is a wrong
 *  year, or a month nobody looked at. */
export const FAR_FROM_TODAY_DAYS = 60;

export interface ExpenseReleaseInput {
  /** The company's short name, as the selector shows it, or null while the
   *  tenant list has not arrived.
   *
   *  NULL IS NOT A PLACEHOLDER. The first version substituted "This company"
   *  and it reached the screen: opening the dialog within a second of a reload
   *  produced "This company, 3 July 2026: ZAR 412.50". A release step is read
   *  precisely because it is believed, so it does not get to invent the one
   *  fact the operator named first. If the name is not known, the sentence says the
   *  things it does know and leaves the company out. */
  company: string | null;
  /** The date on the slip, `yyyy-mm-dd`. */
  date: string;
  /** The amount as typed, and the currency to print beside it. */
  amount: string;
  currency: string;
  /** The chosen category's label, or null when none is chosen. */
  categoryLabel: string | null;
  /** The sentence `scannedDateWarning` produced, if any. */
  dateWarning: string | null;
  /** Today, injected so the test does not depend on the clock. */
  today: Date;
}

export interface ExpenseRelease {
  /** The one sentence that says what is about to happen. */
  sentence: string;
  /** Why it is being asked, one short line each. Never empty. */
  reasons: string[];
}

/** Reads `yyyy-mm-dd` as plain numbers; see scannedDateWarning for why not
 *  `new Date(value)`. */
function parts(value: string): { year: number; month: number; day: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
  if (!match) return null;
  const [year, month, day] = match.slice(1).map(Number);
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  return { year, month, day };
}

/** The spelled-out date, the only form this dialog ever shows a person. */
export function spelledOutDate(value: string): string | null {
  const read = parts(value);
  return read ? `${read.day} ${MONTHS[read.month - 1]} ${read.year}` : null;
}

function daysBefore(read: { year: number; month: number; day: number }, today: Date): number {
  const one = Date.UTC(read.year, read.month - 1, read.day);
  const other = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
  return Math.round((other - one) / 86_400_000);
}

/** How long ago the slip is dated, in words, or null for today. */
function howLongAgo(read: { year: number; month: number; day: number }, today: Date): string | null {
  const days = daysBefore(read, today);
  if (days === 0) return null;
  if (days < 0) return `${-days} ${-days === 1 ? "day" : "days"} in the future`;
  if (days === 1) return "yesterday";
  if (days < 31) return `${days} days ago`;
  const months = Math.round(days / 30);
  return `about ${months} ${months === 1 ? "month" : "months"} ago`;
}

/** What to read back before saving, or null to save straight away. */
export function expenseRelease({
  company,
  date,
  amount,
  currency,
  categoryLabel,
  dateWarning,
  today,
}: ExpenseReleaseInput): ExpenseRelease | null {
  const read = parts(date);
  const reasons: string[] = [];

  if (dateWarning) reasons.push(dateWarning);
  if (read && Math.abs(daysBefore(read, today)) > FAR_FROM_TODAY_DAYS && !dateWarning) {
    reasons.push(
      `This receipt is dated ${howLongAgo(read, today)}. If that is not what the slip says, correct the date.`,
    );
  }
  if (!categoryLabel) {
    reasons.push(
      "No category, so it will sit in the Uncategorised row of the year's sheet until somebody picks one.",
    );
  }
  if (reasons.length === 0) return null;

  /* the operator’s own order, which is also the order that cannot be misread:
   * "beleg-info ablegen für firma am datum, über betrag für kategorie".
   *
   * Company and date first, behind a colon, so the date is never sitting
   * between two other phrases where it can be skimmed. The first draft read
   * "tenant B spent ZAR 412.50, with no category on 11 December 2026, today",
   * where "with no category on 11 December" reads as one clause and the date
   * has three commas around it. */
  const spelled = spelledOutDate(date) ?? date;
  const ago = read ? howLongAgo(read, today) : null;
  const when = `${spelled} (${ago ?? "today"})`;
  const forWhat = categoryLabel ? `, for ${categoryLabel}` : ", with no category yet";
  const who = company ? `${company}, ` : "";
  const whose = company ? ` of ${company}` : "";

  return {
    sentence:
      `${who}${when}: ${currency} ${amount.trim()}${forWhat}. ` +
      `The slip and the sheet go to the ${spelledOutMonth(date)} receipts folder${whose}.`,
    reasons,
  };
}

/** "December 2026", for naming the folder the receipt lands in. */
function spelledOutMonth(value: string): string {
  const read = parts(value);
  return read ? `${MONTHS[read.month - 1]} ${read.year}` : "that month's";
}
