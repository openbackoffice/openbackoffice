/**
 * Does an invoice number contain what the user typed, underscores ignored?
 *
 * Numbers lost their underscore on 2026-11-25 because eBanking refused it
 * (backend services/invoice_numbering.py), and invoices issued before keep it.
 * "INVU2026070187" has to find INV_U2026070187 and the other way round; the
 * global search does the same on the server (api/v1/search.py). A needle that
 * is only underscores matches nothing rather than everything.
 */
export function invoiceNumberMatches(invoiceNumber: string, needle: string): boolean {
  const wanted = needle.replace(/_/g, "").toLowerCase();
  if (wanted === "") return false;
  return invoiceNumber.replace(/_/g, "").toLowerCase().includes(wanted);
}
