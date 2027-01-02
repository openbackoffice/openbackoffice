import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RentalDocument } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Button, Select } from "@/components/ui";
import { errorText, MONEY_KEYS } from "@/components/rentals/paymentsShared";

/** A file the ERP does not recognise: a person says which of the missing
 *  documents it is, or that the books do not need it. The same two answers for
 *  a file that was just added and for one in the accounting folder's inbox. */
export function WhatIsIt({ tenantId, onPick, onNothing }: {
  /** Whose folder it lies in, where that is known. */
  tenantId: number | null;
  onPick: (documentId: number) => Promise<void>;
  onNothing: () => void | Promise<void>;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [choosing, setChoosing] = useState(false);
  const [picked, setPicked] = useState("");
  const [busy, setBusy] = useState(false);
  const { data } = useQuery<RentalDocument[]>({
    queryKey: ["rental-documents", "open"],
    queryFn: () => api.get("/rental-documents").then((r) => r.data),
    enabled: choosing,
  });
  const open = data?.filter((d) => tenantId === null || d.tenant_id === tenantId);

  async function run(work: () => void | Promise<void>) {
    setBusy(true);
    try {
      await work();
      for (const key of MONEY_KEYS) void qc.invalidateQueries({ queryKey: [key] });
    } catch (err) {
      toast(errorText(err, "Could not file the document."), "error");
      setBusy(false);
    }
  }

  if (!choosing) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" disabled={busy} onClick={() => setChoosing(true)}>What is it?</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void run(onNothing)}>Not for the books</Button>
      </div>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-2 max-md:w-full">
      {!open ? <span className="text-sm text-gray-500">Loading…</span> : open.length === 0 ? (
        <span className="text-sm text-gray-500">No document is missing at the moment.</span>
      ) : (
        <>
          <Select
            dense fluid className="w-full md:w-96" value={picked} aria-label="Which document it is"
            onChange={(e) => setPicked(e.target.value)}
          >
            <option value="">Choose the document</option>
            {open.map((d) => <option key={d.id} value={d.id}>{d.title}</option>)}
          </Select>
          <Button size="sm" disabled={!picked || busy} onClick={() => void run(() => onPick(Number(picked)))}>
            {busy ? "Filing…" : "File it"}
          </Button>
        </>
      )}
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => setChoosing(false)}>Cancel</Button>
    </div>
  );
}
