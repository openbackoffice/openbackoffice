import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";

/** Pull new mail from the server on demand.
 *
 *  Lifted out of `MailList` in SNAG-1 so the button can live in the page header
 *  instead of the list column. The column is about 400px on a laptop, and three
 *  folder pills plus two buttons do not fit that width — the row wrapped, and
 *  the two actions ended up stacked below the folder switch where nobody looks
 *  for them.
 *
 *  The poller runs every five minutes on its own; this only buys those minutes
 *  back, which is why it is a secondary action and never the primary one.
 */
export function useMailSync() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [syncing, setSyncing] = useState(false);

  async function sync() {
    setSyncing(true);
    try {
      const { data: result } = await api.post("/mail/poll");
      const total = (result.results as { new?: number }[]).reduce((n, r) => n + (r.new ?? 0), 0);
      toast(
        total > 0
          ? `Sync complete, ${total} new mail${total === 1 ? "" : "s"}.`
          : "Sync complete, no new mail.",
      );
      queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Sync failed.", "error");
    } finally {
      setSyncing(false);
    }
  }

  return { sync, syncing };
}
