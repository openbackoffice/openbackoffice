import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PosRecordedVia, PosSale } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { Button } from "@/components/ui";

// Was it a real sale? (FIN-PL-1, walk-through 2026-12-19)
//
// the operator: what was never handed to a guest is a test or internal use and does
// not belong in the books. So a sale counts once its receipt was printed,
// opened or shared, and these buttons are for the two cases a receipt cannot
// tell: the guest who wants none, and the test that was printed after all.

const WHY: Record<PosRecordedVia, string> = {
  receipt_printed: "receipt printed",
  receipt_opened: "receipt opened",
  receipt_shared: "receipt shared",
  manual: "recorded by hand",
  internal: "internal or a test",
  before_rule: "from before sales were recorded",
};

/** Save what the sale was, and let every number that depends on it follow. */
export function useSaleBooks(onChanged?: (sale: PosSale) => void) {
  const qc = useQueryClient();
  const toast = useToast();
  return async (sale: PosSale, action: "printed" | "record" | "internal") => {
    try {
      const { data } = await api.put<PosSale>(`/pos/sales/${sale.id}/books`, { action });
      onChanged?.(data);
      for (const key of ["pos-journal", "pos-sales", "profit-loss"]) {
        void qc.invalidateQueries({ queryKey: [key] });
      }
    } catch {
      toast(
        action === "printed"
          ? "The receipt was printed, but the sale could not be recorded. Record it on the day end."
          : "Could not save this.",
        "error",
      );
    }
  };
}

export function SaleBooks({ sale, lead, onChanged }: {
  sale: PosSale;
  /** Said before the answer where no table column asks the question. */
  lead?: string;
  onChanged?: (sale: PosSale) => void;
}) {
  const { can } = useAuth();
  const save = useSaleBooks(onChanged);
  const [busy, setBusy] = useState(false);
  if (sale.voided_at) return <span className="text-gray-400">Voided</span>;

  async function say(action: "record" | "internal") {
    setBusy(true);
    await save(sale, action);
    setBusy(false);
  }

  const recorded = sale.recorded_at !== null;
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span className={recorded ? "text-gray-700" : sale.recorded_via ? "text-gray-500" : "text-amber-700"}>
        {lead && <span className="text-gray-500">{lead} </span>}
        {recorded ? "Yes" : sale.recorded_via ? "No" : "Not recorded yet"}
        {sale.recorded_via && `, ${WHY[sale.recorded_via]}`}
      </span>
      {can("pos", "manage") && (
        <>
          {!recorded && (
            <Button size="sm" disabled={busy} onClick={() => say("record")}>
              Record sale
            </Button>
          )}
          {(recorded || !sale.recorded_via) && (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => say("internal")}>
              Internal or test
            </Button>
          )}
        </>
      )}
    </span>
  );
}
