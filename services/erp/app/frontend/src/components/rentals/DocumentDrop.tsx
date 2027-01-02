import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RentalDropResult } from "@/lib/types";
import { useToast } from "@/components/Toast";
import TenantBadge from "@/components/TenantBadge";
import { Badge, Button, ROW_LEAD, RowList, cx } from "@/components/ui";
import { errorText, MONEY_KEYS } from "@/components/rentals/paymentsShared";
import { WhatIsIt } from "@/components/rentals/WhatIsIt";

/** RENT-FIN-5: any documents at once. The ERP recognises each by what it says,
 *  so nobody picks a row, a company or a month. The button and the whole page
 *  take them; afterwards there is one answer per file. */

const STATUS: Record<RentalDropResult["status"], { label: string; tone: "success" | "info" | "warning" | "danger" | "neutral" }> = {
  filed: { label: "Filed", tone: "success" },
  known: { label: "Already filed", tone: "neutral" },
  read: { label: "Read", tone: "info" },
  unreadable: { label: "Not used", tone: "danger" },
  unknown: { label: "Not recognised", tone: "warning" },
  refused: { label: "Refused", tone: "danger" },
};

/** What needs a person first, then the rest in the order it was worked through. */
const RANK: Record<RentalDropResult["status"], number> = {
  refused: 0, unreadable: 0, unknown: 0, filed: 2, read: 2, known: 3,
};
const rank = (r: RentalDropResult) => (r.attention.length > 0 ? Math.min(RANK[r.status], 1) : RANK[r.status]);

interface Answer extends RentalDropResult {
  key: number;
  /** The file itself, for an unknown one a person puts a name to. Not there when
   *  it came out of an archive, or when two dropped files share the name. */
  file: File | null;
}

export function useDocumentDrop() {
  const qc = useQueryClient();
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(0);
  const [answers, setAnswers] = useState<Answer[] | null>(null);

  async function send(files: File[]) {
    if (files.length === 0 || busy) return;
    setBusy(files.length);
    try {
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      const { data } = await api.post<RentalDropResult[]>("/rental-documents/drop", form);
      setAnswers([...data].sort((a, b) => rank(a) - rank(b)).map((r, key) => {
        const same = files.filter((f) => f.name === r.name);
        return { ...r, key, file: same.length === 1 ? same[0] : null };
      }));
      for (const key of MONEY_KEYS) void qc.invalidateQueries({ queryKey: [key] });
    } catch (err) {
      toast(errorText(err, "Could not read the documents."), "error");
    } finally {
      setBusy(0);
      if (input.current) input.current.value = "";
    }
  }

  // On the window: whoever lets go a few pixels beside a box would otherwise get
  // the browser's answer, which is to leave the page and show the file.
  const latest = useRef(send);
  latest.current = send;
  useEffect(() => {
    const files = (e: DragEvent) => e.dataTransfer?.types.includes("Files") ?? false;
    const onOver = (e: DragEvent) => { if (files(e)) { e.preventDefault(); setOver(true); } };
    const onLeave = (e: DragEvent) => { if (e.relatedTarget === null) setOver(false); };
    const onDrop = (e: DragEvent) => {
      if (!files(e)) return;
      e.preventDefault();
      setOver(false);
      void latest.current(Array.from(e.dataTransfer?.files ?? []));
    };
    window.addEventListener("dragover", onOver);
    window.addEventListener("dragleave", onLeave);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragover", onOver);
      window.removeEventListener("dragleave", onLeave);
      window.removeEventListener("drop", onDrop);
    };
  }, []);

  const view = (
    <>
      <input
        ref={input} type="file" multiple accept=".pdf,.xlsx,.csv,.zip" className="hidden" tabIndex={-1}
        data-document-drop aria-hidden="true" onChange={(e) => void send(Array.from(e.target.files ?? []))}
      />
      {over && (
        <div aria-hidden className="pointer-events-none fixed inset-4 z-50 !m-0 flex items-center justify-center rounded-xl border-2 border-dashed border-accent-500 bg-card/90">
          <p className="text-lg font-medium text-gray-900">Drop to add the documents</p>
        </div>
      )}
      {busy > 0 && (
        <p role="status" className="text-sm text-gray-500">Reading {busy} {busy === 1 ? "file" : "files"}…</p>
      )}
      {answers && answers.length > 0 && (
        <Answers
          answers={answers}
          onGone={(key) => setAnswers((a) => a?.filter((r) => r.key !== key) ?? null)}
          onClose={() => setAnswers(null)}
        />
      )}
    </>
  );
  return { choose: () => input.current?.click(), busy: busy > 0, view };
}

function Answers({ answers, onGone, onClose }: {
  answers: Answer[]; onGone: (key: number) => void; onClose: () => void;
}) {
  return (
    <section aria-label="What the ERP did with the files">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-gray-900">
          {answers.length} {answers.length === 1 ? "document" : "documents"} added
        </h2>
        <Button size="sm" variant="ghost" onClick={onClose}>Close</Button>
      </div>
      <RowList className="border-y border-border">
        {answers.map((r) => <AnswerRow key={r.key} answer={r} onGone={() => onGone(r.key)} />)}
      </RowList>
    </section>
  );
}

function AnswerRow({ answer, onGone }: { answer: Answer; onGone: () => void }) {
  const toast = useToast();
  const status = STATUS[answer.status];
  const { file } = answer;

  async function fileAs(documentId: number) {
    const form = new FormData();
    form.append("file", file!);
    await api.post(`/rental-documents/${documentId}/upload`, form);
    toast("Filed.");
    onGone();
  }

  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      <div className={cx(ROW_LEAD, "space-y-0.5 [overflow-wrap:anywhere]")}>
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-base md:text-sm font-medium text-gray-900">
          {answer.label ?? answer.name}
          {answer.tenant_id && <TenantBadge tenantId={answer.tenant_id} short />}
          <Badge tone={status.tone}>{answer.status === "known" && !answer.filed_as ? "Already read" : status.label}</Badge>
        </p>
        {answer.label && <p className="text-xs text-gray-500">{answer.name}</p>}
        {answer.attention.map((line, n) => <p key={n} className="text-sm text-amber-700">{line}</p>)}
        {answer.done.map((line, n) => <p key={n} className="text-sm text-gray-700">{line}</p>)}
        {answer.filed_as && (
          <p className="text-sm text-gray-500">In the folder: {answer.filed_as}</p>
        )}
      </div>
      {answer.status === "unknown" && (file ? (
        <WhatIsIt tenantId={answer.tenant_id} onPick={fileAs} onNothing={onGone} />
      ) : (
        <p className="text-sm text-gray-500">To say what it is, add this file on its own.</p>
      ))}
    </li>
  );
}
