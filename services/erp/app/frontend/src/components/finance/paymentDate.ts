/* Which date a payment form should start at (EXP-1 follow-up).
 *
 * TWO KINDS OF DOCUMENT, TWO ANSWERS, and the difference is not a preference.
 *
 * A supplier invoice is being paid NOW. The money leaves today, today is the
 * fact being recorded, and the invoice's own date is weeks old by then.
 *
 * A till slip was paid AT THE TILL, on the day printed on it. It reaches the
 * ERP days later, often weeks, and there is no second event to date — the
 * expense and its payment are one act that already happened.
 *
 * Measured on 2026-12-11: receipts 74 and 75 were corrected and re-recorded,
 * and both payments came out dated 11 December instead of 9 December and
 * 1 December. The year's sheet does not notice, because it counts by the
 * slip's own date. A reconciliation against the bank statement notices
 * immediately, and that is the one job a payment date has.
 *
 * `POST /expenses` already got this right — it passes `paid_on=spent_on`. The
 * two paths a person uses to repair an expense afterwards did not: the
 * "pay in full" button on the document's page, and the Payments card below it.
 * One function so there is one answer, rather than three places that each
 * decide it and two of them wrongly.
 */

export interface PaymentDateInput {
  /** `document_kind` from the server. Only `payment_slip` is an expense. */
  documentKind?: string | null;
  /** The document's own date, `yyyy-mm-dd`. */
  issueDate?: string | null;
  /** Today, injected so the test does not depend on the clock. */
  today: Date;
}

/** Today as `yyyy-mm-dd`, read off the local clock.
 *
 *  NOT `new Date().toISOString().slice(0, 10)`, which is the UTC day. Two
 *  hours east of Greenwich that is yesterday between midnight and 02:00, so a
 *  payment entered late in the evening would be dated the day before — the
 *  same trap the backend's `business_today()` was written for, from the other
 *  side. Rare, and silently wrong when it happens, which is the worst pair. */
export function todayLocal(today: Date): string {
  return localDay(today);
}

function localDay(today: Date): string {
  const month = String(today.getMonth() + 1).padStart(2, "0");
  const day = String(today.getDate()).padStart(2, "0");
  return `${today.getFullYear()}-${month}-${day}`;
}

/** What "Paid on" should be prefilled with. */
export function defaultPaymentDate({ documentKind, issueDate, today }: PaymentDateInput): string {
  if (documentKind === "payment_slip" && issueDate) return issueDate;
  return localDay(today);
}
