import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import type { AccountingFiling } from "@/lib/types";
import { Button, Modal, TableWrap, Td, Th } from "@/components/ui";

/* Filings that are stuck, on the Finance page (EXP-1 follow-up).
 *
 * WHY IT EXISTS. A filing was only ever reachable through the document it
 * belongs to. That covers invoices and receipts, which have a page with an
 * OneDrive card on it; it covers nothing else. The year's expense sheet
 * belongs to no document, so when its job failed it appeared on no screen in
 * the app, and `POST /accounting-filings/{id}/retry` had no caller that could
 * reach it. On 2026-12-11 the sheet's filing sat failed for ninety minutes
 * while OneDrive held a lock on the file, and what finally cleared it was
 * somebody recording an unrelated expense, which rebuilds and re-queues the
 * sheet as a side effect.
 *
 * `GET /accounting-filings/summary` had existed since FIN-FILE-1 and was
 * called by nothing at all. It is the counts behind this line.
 *
 * QUIET WHEN THERE IS NOTHING TO SAY. It renders nothing at all while every
 * filing has gone through, which is the normal state. A banner that is always
 * there is furniture.
 */

const POLL_MS = 60_000;

export default function OpenFilingsNotice() {
  const qc = useQueryClient();
  const toast = useToast();
  const [showing, setShowing] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);

  const { data: summary } = useQuery<{ queued: number; failed: number }>({
    queryKey: ["accounting-filings", "summary"],
    queryFn: () => api.get("/accounting-filings/summary").then((r) => r.data),
    /* The host script runs on a timer, so a queued job clears without anybody
     * doing anything. Asking again once a minute is what turns "on its way"
     * into "gone" on a screen somebody left open. */
    refetchInterval: POLL_MS,
  });

  const { data: filings = [] } = useQuery<AccountingFiling[]>({
    queryKey: ["accounting-filings", "open"],
    queryFn: () => api.get("/accounting-filings/open").then((r) => r.data),
    enabled: showing,
  });

  const failed = summary?.failed ?? 0;
  const queued = summary?.queued ?? 0;
  if (failed === 0 && queued === 0) return null;

  async function retry(id: number) {
    setBusyId(id);
    try {
      await api.post(`/accounting-filings/${id}/retry`);
      await qc.invalidateQueries({ queryKey: ["accounting-filings"] });
      await qc.invalidateQueries({ queryKey: ["expenses"] });
      toast("On its way again. It can take a minute.");
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "Could not send it again.", "error");
    } finally {
      setBusyId(null);
    }
  }

  /* The failure this is for cannot be retried away: "a different file of that
   * name is already in that folder" means somebody filed the document by hand,
   * and the host script will not overwrite a document. Without a way out, the
   * line above stays on every Finance page for good, and a warning nobody can
   * clear is one people stop reading (the operator, 2026-12-12, on the first two
   * real failures in production). */
  async function leaveIt(id: number) {
    setBusyId(id);
    try {
      await api.post(`/accounting-filings/${id}/dismiss`);
      await qc.invalidateQueries({ queryKey: ["accounting-filings"] });
      toast("Left as it is. It stays on the document's page.");
    } catch (e) {
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail || "Could not put it aside.", "error");
    } finally {
      setBusyId(null);
    }
  }

  /* Both numbers in one sentence, failures first. "2 documents are waiting"
   * and "1 could not be filed" are different news and the second is the one
   * that needs a person, so it leads. */
  const parts: string[] = [];
  if (failed > 0) parts.push(`${failed} ${failed === 1 ? "document" : "documents"} could not be filed`);
  if (queued > 0) parts.push(`${queued} still on the way to the accounting folder`);

  return (
    <>
      <div
        className={
          failed > 0
            ? "flex flex-wrap items-center gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2"
            : "flex flex-wrap items-center gap-2 rounded-md border border-border bg-card px-3 py-2"
        }
      >
        <p className={failed > 0 ? "text-xs text-red-700" : "text-xs text-gray-500"}>
          {parts.join(", ")}.
        </p>
        <Button size="sm" onClick={() => setShowing(true)}>
          Show
        </Button>
      </div>

      {showing && (
        <Modal
          title="Filings to the accounting folder"
          onClose={() => setShowing(false)}
          footer={<Button onClick={() => setShowing(false)}>Close</Button>}
        >
          {filings.length === 0 ? (
            <p className="text-sm text-gray-500">Everything has gone through.</p>
          ) : (
            <TableWrap>
              <table className="w-full text-sm">
                <thead>
                  <tr>
                    <Th>Where it should go</Th>
                    <Th>State</Th>
                    <Th />
                  </tr>
                </thead>
                <tbody>
                  {filings.map((f) => (
                    <tr key={f.id}>
                      <Td>
                        {/* The path is the only thing that identifies the
                            year's sheet: it has no document to link to, so a
                            row with no link is expected rather than broken. */}
                        <span className="block break-all text-gray-900">{f.target}</span>
                        {f.incoming_invoice_id && (
                          <Link
                            to={`/finance/incoming/${f.incoming_invoice_id}`}
                            className="text-xs text-accent-500 hover:underline"
                          >
                            Open the document
                          </Link>
                        )}
                        {f.invoice_id && (
                          <Link
                            to={`/finance/invoices/${f.invoice_id}`}
                            className="text-xs text-accent-500 hover:underline"
                          >
                            Open the invoice
                          </Link>
                        )}
                      </Td>
                      <Td className={f.status === "failed" ? "text-red-700" : "text-gray-500"}>
                        {f.status === "failed" ? f.error || "Failed" : "On its way"}
                      </Td>
                      <Td className="text-right">
                        {f.status === "failed" && (
                          <div className="flex flex-col items-stretch gap-1 sm:flex-row sm:justify-end">
                            <Button
                              size="sm"
                              disabled={busyId === f.id}
                              onClick={() => retry(f.id)}
                            >
                              {busyId === f.id ? "Sending…" : "Try again"}
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={busyId === f.id}
                              onClick={() => leaveIt(f.id)}
                            >
                              Leave it
                            </Button>
                          </div>
                        )}
                      </Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          )}
          {filings.some((f) => f.status === "failed") && (
            <p className="mt-3 text-xs text-gray-500">
              Leave it takes the row out of this list and out of the count above. It does not
              file the document: the failure stays on that document's page, and trying again
              later brings it back here.
            </p>
          )}
        </Modal>
      )}
    </>
  );
}
