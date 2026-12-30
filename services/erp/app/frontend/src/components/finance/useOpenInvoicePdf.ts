import { useCallback } from "react";
import { useToast } from "@/components/Toast";
import { isTimeout } from "@/lib/api";
import { openInvoicePdf } from "@/lib/invoiceFormat";

/** Opens an invoice PDF in a tab, and says so when it did not work: the tab is
 *  closed again then, which without a word looks like a button that misfired.
 *  (A timeout is announced centrally, see `lib/api.ts`.) */
export function useOpenInvoicePdf(): (invoiceId: number) => void {
  const toast = useToast();
  return useCallback(
    (invoiceId: number) => {
      openInvoicePdf(invoiceId).catch((e) => {
        if (!isTimeout(e)) toast("Could not open the PDF.", "error");
      });
    },
    [toast],
  );
}
