import { useState } from "react";
import { api } from "@/lib/api";
import type { AiDraftRequest, AiDraftResponse } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { contextCount, type MailDraft } from "@/components/mail/useMailDraft";
import { Button, Card, Textarea } from "@/components/ui";

interface Props {
  mailId: number | null;
  draft: MailDraft;
  onInstructionsChange: (instructions: string) => void;
  /** Push the generated plain-text draft into the editor (opens it if closed). */
  onDraft: (text: string) => void;
  /** Current editor body as plain text — non-empty switches to refine mode. */
  getCurrentDraftText: () => string;
}

export default function AiReplyCard({ mailId, draft, onInstructionsChange, onDraft, getCurrentDraftText }: Props) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const [notConfigured, setNotConfigured] = useState(false);
  /** Context the size limit could not fit (D143). Named rather than silently
   *  absent: these were attached on purpose, and "the draft ignored my
   *  attachment" has to be answerable without reading a log file. */
  const [dropped, setDropped] = useState<string[]>([]);
  const [condensed, setCondensed] = useState<string[]>([]);
  const count = contextCount(draft.context);

  async function generate(refine: boolean) {
    if (mailId === null) return;
    const currentText = refine ? getCurrentDraftText().trim() : "";
    const payload: AiDraftRequest = {
      kb_paths: draft.context.kb.map((k) => k.path),
      snippets: draft.context.snippets,
      reference_mails: draft.context.mails.map((m) => ({ mail_id: m.mail_id, is_style_sample: m.is_style_sample })),
      instructions: draft.instructions.trim() || undefined,
      current_draft: currentText || undefined,
    };
    setBusy(true);
    try {
      const { data } = await api.post<AiDraftResponse>(`/mail/${mailId}/ai-draft`, payload);
      onDraft(data.draft_text);
      setDropped(data.dropped_context ?? []);
      setCondensed(data.condensed_context ?? []);
      toast(refine && currentText ? "Draft refined." : "Draft generated, review before sending.");
    } catch (err) {
      const resp = (err as { response?: { status?: number; data?: { detail?: string } } })?.response;
      if (resp?.status === 400 && resp.data?.detail?.includes("not configured")) {
        setNotConfigured(true);
      } else {
        toast(resp?.data?.detail ?? "Draft generation failed.", "error");
      }
    } finally {
      setBusy(false);
    }
  }

  if (notConfigured) {
    return (
      <Card className="p-4 space-y-1.5">
        <h3 className="text-sm font-semibold text-gray-900">AI reply</h3>
        <p className="text-xs text-gray-500">
          AI drafting is not configured yet. An admin sets the endpoint, the model and (for a
          cloud provider) the key under Settings, AI. No restart needed.
        </p>
      </Card>
    );
  }

  const hasDraftText = getCurrentDraftText().trim().length > 0;

  return (
    <Card className="p-4 space-y-2.5">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold text-gray-900">AI reply</h3>
        <span className="text-xs text-gray-400 ml-auto">
          {count === 0 ? "no context" : `Context: ${count} item${count === 1 ? "" : "s"}`}
        </span>
      </div>

      {dropped.length > 0 && (
        <p className="text-xs text-amber-700 bg-amber-50 rounded-lg px-2.5 py-1.5">
          Too much context for the size limit, so the draft did not see: {dropped.join(", ")}.
          Remove some context, or raise the limit in Settings, Integrations.
        </p>
      )}

      {/* A different fact from the one above, so a different sentence (22-C).
          "Read in part" and "not read at all" call for different reactions from
          the person about to press send. */}
      {condensed.length > 0 && (
        <p className="text-xs text-gray-500 bg-card-raised rounded-lg px-2.5 py-1.5">
          Too long to include whole, so the draft used the parts relevant to this
          mail from: {condensed.join(", ")}.
        </p>
      )}

      <Textarea
        value={draft.instructions}
        onChange={(e) => onInstructionsChange(e.target.value)}
        placeholder={hasDraftText
          ? "Refine the draft: \"shorter\", \"mention the June offer\", …"
          : "Optional instructions: tone, length, what to include…"}
        rows={2}
        className="resize-y"
      />

      <div className="flex gap-2">
        <Button
          variant="primary"
          size="sm"
          onClick={() => generate(false)}
          disabled={busy || mailId === null}
          title={mailId === null ? "Select a mail first" : "Generate a fresh reply draft"}
          className="flex-1"
        >
          {busy ? "Thinking… (10-20 s)" : "✨ Generate reply"}
        </Button>
        {hasDraftText && (
          <Button
            size="sm"
            onClick={() => generate(true)}
            disabled={busy || mailId === null}
            title="Revise the current editor draft according to the instructions"
          >
            Refine
          </Button>
        )}
      </div>
      {busy && (
        <p className="text-xs text-gray-400">
          Talking to the model; drafts land in the editor below the mail, ready to edit.
        </p>
      )}
    </Card>
  );
}
