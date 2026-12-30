import { contextCount, type MailDraft } from "@/components/mail/useMailDraft";
import type { AiDraft } from "@/components/mail/useAiDraft";
import { Button, Textarea } from "@/components/ui";

interface Props {
  ai: AiDraft;
  mailId: number | null;
  draft: MailDraft;
  onInstructionsChange: (instructions: string) => void;
  /** What stands in the editor. Anything there makes this a revision. */
  getCurrentDraftText: () => string;
}

/** Tells the AI how the reply should be, and lets it write or rewrite it. */
export default function AiReplyCard({ ai, mailId, draft, onInstructionsChange, getCurrentDraftText }: Props) {
  if (ai.notConfigured) {
    return (
      <p className="text-sm text-gray-500">
        AI drafting is not configured yet. An admin sets the endpoint, the model and (for a cloud provider) the key
        under Settings, AI. No restart needed.
      </p>
    );
  }
  const count = contextCount(draft.context);
  const written = getCurrentDraftText().trim();

  return (
    <section aria-label="AI reply" className="space-y-2.5">
      <Textarea
        value={draft.instructions}
        onChange={(e) => onInstructionsChange(e.target.value)}
        aria-label="How should the reply be?"
        placeholder={
          written ? "What should change? “Shorter”, “mention the June offer”…" : "How should it be? Tone, length, what to include…"
        }
        rows={2}
        className="resize-y"
      />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="sm"
          icon="sparkles"
          disabled={ai.busy || mailId === null}
          onClick={() => mailId !== null && void ai.generate(mailId, draft, written)}
        >
          {ai.busy ? "Writing… (10 to 20 s)" : written ? "Revise the draft" : "Write the reply"}
        </Button>
        {written && !ai.busy && (
          <Button
            size="sm"
            variant="ghost"
            disabled={mailId === null}
            onClick={() => mailId !== null && void ai.generate(mailId, draft)}
          >
            Start over
          </Button>
        )}
        <span className="ml-auto text-xs text-gray-500">
          {count > 0 && `${count} ${count === 1 ? "source" : "sources"}`}
        </span>
      </div>

      {ai.dropped.length > 0 && (
        <p className="rounded-lg bg-amber-50 px-2.5 py-1.5 text-xs text-amber-700">
          Too much context for the size limit, so the draft did not see: {ai.dropped.join(", ")}. Remove some context, or
          raise the limit in Settings, Integrations.
        </p>
      )}
      {/* A different fact from the one above, so a different sentence (22-C).
          "Read in part" and "not read at all" call for different reactions from
          the person about to press send. */}
      {ai.condensed.length > 0 && (
        <p className="rounded-lg bg-card-raised px-2.5 py-1.5 text-xs text-gray-500">
          Too long to include whole, so the draft used the parts relevant to this mail from: {ai.condensed.join(", ")}.
        </p>
      )}
    </section>
  );
}
