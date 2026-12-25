import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import type { ContentVoiceSpec, ContentVoiceTarget } from "@/lib/types";
import { Badge, Button, Field, Input, ScrollArea, Textarea } from "@/components/ui";

const HISTORY_PREVIEW = 6;

const TARGET_LABEL: Record<ContentVoiceTarget, string> = {
  blog: "the blog",
  magazine: "the magazine",
};

/** The query every voice reader shares, per target (INTERVIEW-1). */
export function voiceQueryKey(target: ContentVoiceTarget) {
  return ["content-voice-spec", target];
}

export function useVoice(target: ContentVoiceTarget) {
  return useQuery({
    queryKey: voiceQueryKey(target),
    queryFn: async () => {
      const { data } = await api.get<ContentVoiceSpec>("/content/voice-spec", { params: { target } });
      return data;
    },
  });
}

/** Edit a voice specification (BLOG-2), since INTERVIEW-1 per target.
 *
 *  Moved out of `ArticleDraftPanel` when the magazine got its own voice: two
 *  copies of this editor would have been two places to forget that saving
 *  appends a version. The magazine's first version is a proposal in
 *  docs/voice-magazine-proposal.md that a person pastes and saves; it is not
 *  in the code, because it names one installation's site (NI-1).
 */
export default function VoiceEditor({ target }: { target: ContentVoiceTarget }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const voice = useVoice(target);
  const [draft, setDraft] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [showHistory, setShowHistory] = useState(false);

  // Seeded once the query has an answer, never from an empty first render —
  // the BLOG-1 lesson: an editor seeded too early saves an empty string.
  const text = draft ?? voice.data?.body ?? "";

  const save = useMutation({
    mutationFn: async () => {
      const { data } = await api.put<ContentVoiceSpec>(
        "/content/voice-spec",
        { body: text, note },
        { params: { target } },
      );
      return data;
    },
    onSuccess: (data) => {
      queryClient.setQueryData(voiceQueryKey(target), data);
      setNote("");
      setDraft(null);
      toast(`Voice for ${TARGET_LABEL[target]} saved as version ${data.version}.`, "success");
    },
    onError: (error: unknown) => {
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "The voice could not be saved.", "error");
    },
  });

  if (voice.isLoading) return <p className="text-sm text-gray-400">Loading the voice…</p>;

  return (
    <div className="space-y-3 border-t border-border pt-3">
      <p className="text-sm text-gray-500">
        How {TARGET_LABEL[target]} sounds. This text is handed to the model as its instructions. Saving adds a version
        and never overwrites the previous one, so an edit that makes the writing worse can be undone.
      </p>
      {!voice.data?.body && target === "magazine" && (
        <p className="rounded-lg border border-border bg-card-raised p-3 text-sm text-gray-700">
          The magazine has no voice yet. A starting text written from the live magazine pages is in the repository
          (docs/voice-magazine-proposal.md): paste it here, adapt it, and save it as version 1.
        </p>
      )}
      <Field label={`How ${TARGET_LABEL[target]} writes`} htmlFor={`voice-body-${target}`}>
        <Textarea
          id={`voice-body-${target}`}
          value={text}
          onChange={(e) => setDraft(e.target.value)}
          rows={14}
          placeholder="Who is writing, in what register, about what, and how long."
        />
      </Field>
      <div className="flex flex-wrap items-end gap-2">
        <Field
          label="What changed"
          htmlFor={`voice-note-${target}`}
          hint="Optional, so the versions can be told apart."
          className="flex-1 min-w-56"
        >
          <Input
            id={`voice-note-${target}`}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="Shorter sentences"
          />
        </Field>
        <Button size="sm" onClick={() => save.mutate()} disabled={!text.trim() || save.isPending}>
          {save.isPending ? "Saving…" : "Save voice"}
        </Button>
      </div>

      {(voice.data?.history.length ?? 0) > 0 && (
        <div className="space-y-1.5">
          <button
            type="button"
            onClick={() => setShowHistory((open) => !open)}
            className="rounded text-xs text-gray-400 hover:text-gray-700 focus:outline-none focus:ring-2 focus:ring-accent-500"
          >
            {showHistory ? "Hide versions" : "Show versions"} ({voice.data?.history.length})
          </button>
          {showHistory && (
            <ScrollArea max="sm" className="space-y-1.5">
              {voice.data?.history.slice(0, HISTORY_PREVIEW).map((version) => (
                <div key={version.id} className="flex flex-wrap items-center gap-2 text-xs text-gray-500">
                  <Badge tone={version.version === voice.data?.version ? "accent" : "neutral"}>v{version.version}</Badge>
                  <span>{formatDateTime(version.created_at)}</span>
                  {version.note && <span>{version.note}</span>}
                </div>
              ))}
            </ScrollArea>
          )}
        </div>
      )}
    </div>
  );
}
