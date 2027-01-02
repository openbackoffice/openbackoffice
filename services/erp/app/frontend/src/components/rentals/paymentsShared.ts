/** What every part of Rentals → Payments needs (RENT-FIN-5). */

/** Everything a document or a decision on this page can change. */
export const MONEY_KEYS = ["rental-documents", "rental-payment-todo", "booking-payments"];

export function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}
