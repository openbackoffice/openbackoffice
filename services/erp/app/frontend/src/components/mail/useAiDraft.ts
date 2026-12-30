import { useRef, useState } from "react";
import { api } from "@/lib/api";
import type { AiDraftRequest, AiDraftResponse } from "@/lib/types";
import { useToast } from "@/components/Toast";
import type { MailDraft } from "@/components/mail/useMailDraft";

/** Lets the model write a reply, for the panel beside the mail and for the one
 *  button on a phone that asks no questions first. */
export function useAiDraft(onDraft: (mailId: number, text: string) => void) {
  const toast = useToast();
  // The answer comes ten seconds later, and is for the page as it is THEN. The
  // callback of the render that asked still sees the composer closed, because
  // asking is what opened it.
  const deliver = useRef(onDraft);
  deliver.current = onDraft;
  const [busy, setBusy] = useState(false);
  const [notConfigured, setNotConfigured] = useState(false);
  /** Context the size limit could not fit (D143). Named rather than silently
   *  absent: these were attached on purpose, and "the draft ignored my
   *  attachment" has to be answerable without reading a log file. */
  const [dropped, setDropped] = useState<string[]>([]);
  const [condensed, setCondensed] = useState<string[]>([]);

  /** `currentText`: revise what is there, instead of starting over. */
  async function generate(mailId: number, draft: MailDraft, currentText = "") {
    const payload: AiDraftRequest = {
      kb_paths: draft.context.kb.map((k) => k.path),
      snippets: draft.context.snippets,
      reference_mails: draft.context.mails.map((m) => ({ mail_id: m.mail_id, is_style_sample: m.is_style_sample })),
      instructions: draft.instructions.trim() || undefined,
      current_draft: currentText.trim() || undefined,
    };
    setBusy(true);
    try {
      const { data } = await api.post<AiDraftResponse>(`/mail/${mailId}/ai-draft`, payload);
      setDropped(data.dropped_context ?? []);
      setCondensed(data.condensed_context ?? []);
      deliver.current(mailId, data.draft_text);
    } catch (err) {
      const resp = (err as { response?: { status?: number; data?: { detail?: string } } })?.response;
      if (resp?.status === 400 && resp.data?.detail?.includes("not configured")) {
        setNotConfigured(true);
        toast("AI drafting is not set up yet. An admin does that under Settings, AI.", "error");
      } else {
        toast(resp?.data?.detail ?? "The AI could not write a draft.", "error");
      }
    } finally {
      setBusy(false);
    }
  }

  return { busy, notConfigured, dropped, condensed, generate };
}

export type AiDraft = ReturnType<typeof useAiDraft>;
