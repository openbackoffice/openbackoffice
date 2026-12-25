import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { stripMarkers } from "@/lib/galleryMarkers";
import { styleAnchorSummary } from "@/lib/articleDrafts";
import { useToast } from "@/components/Toast";
import type { ContentItem, ContentItemList, ContentSuggestion } from "@/lib/types";
import AssetThumb from "@/components/marketing/AssetThumb";
import SearchField from "@/components/marketing/SearchField";
import VoiceEditor, { useVoice } from "@/components/marketing/VoiceEditor";
import { Badge, Button, Card, CardBody, Eyebrow, Field, Modal, ScrollArea, Textarea, cx } from "@/components/ui";

function errorText(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

/** Notes, ideas, and the writing assistant (BLOG-2, reshaped in BLOG-STREAMLINE).
 *
 *  THE LOOP the operator ASKED FOR (scope sync 2026-11-19)
 *  -------------------------------------------------
 *  Start empty or from ideas (Telegram or the ERP inbox, clicked in here),
 *  add notes and anecdotes, press Write, change the article, press Rewrite,
 *  change it again. Two fields make that safe:
 *
 *    * **Notes** hold the material: what the ideas brought and what the operator
 *      typed. Neither Write nor Rewrite ever changes them.
 *    * **The article text** (the composer's language tabs) is what Write fills
 *      and Rewrite revises. Rewrite sends the CURRENT text along, so an edit
 *      made between two presses is kept rather than thrown away.
 *
 *  Before this, "Use this draft" replaced the one text field that also held
 *  the notes; the undo existed because the material lived exactly there. The
 *  undo stays (a rewrite can still go wrong), but the material no longer
 *  depends on it.
 *
 *  One call to the model per press, the cost line says so before the click.
 */
export default function ArticleDraftPanel({
  item,
  notes,
  onNotes,
  articleText,
  onWritten,
  ensureSaved,
  noun = "article",
  locked,
}: {
  /** The SAVED entry, or null before the first save. */
  item: ContentItem | null;
  notes: string;
  onNotes: (value: string) => void;
  /** The article text in its original language (what Rewrite revises). */
  articleText: string;
  /** A result for the text field of `language`; `null` text = put back. */
  onWritten: (text: string, language: "en" | "de") => void;
  /** Save the form (creating the entry if needed) before a server action. */
  ensureSaved: () => Promise<ContentItem | null>;
  noun?: "article" | "newsletter";
  locked: boolean;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [manageVoice, setManageVoice] = useState(false);
  const [picking, setPicking] = useState(false);
  const [last, setLast] = useState<ContentSuggestion | null>(null);
  /** What the text was before the last Write/Rewrite, for "Undo". */
  const [previous, setPrevious] = useState<{ text: string; language: "en" | "de" } | null>(null);
  /** Write on an article that already has text asks first (run-through
   *  2026-11-19: three topics typed straight into the text were gone after
   *  Write, with nothing on the screen saying they would be). */
  const [confirmWrite, setConfirmWrite] = useState(false);
  const voice = useVoice("blog");
  const hasSpec = Boolean(voice.data?.body);

  const run = useMutation({
    mutationFn: async (mode: "write" | "rewrite") => {
      const saved = await ensureSaved();
      if (!saved) throw new Error("not saved");
      const { data } = await api.post<ContentSuggestion>(`/content/items/${saved.id}/suggest`, { mode });
      return data;
    },
    onSuccess: (data) => {
      setPrevious({ text: articleText, language: data.language });
      onWritten(data.text, data.language);
      setLast(data);
      toast("Written into the text. Undo puts the previous text back.", "success");
    },
    onError: (e) => toast(errorText(e, "The text could not be written."), "error"),
  });

  const hasText = Boolean(stripMarkers(articleText).trim());
  const hasNotes = Boolean(notes.trim());

  return (
    <Card>
      <CardBody className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Eyebrow>Notes and ideas</Eyebrow>
          <Button variant="ghost" size="sm" onClick={() => setManageVoice((open) => !open)}>
            {manageVoice ? "Done" : "Voice"}
          </Button>
        </div>

        <Field
          label="Notes"
          htmlFor="compose-notes"
          hint={`Everything the ${noun} should contain: anecdotes, facts, topics. Write builds the text from these notes and the ideas only, so text typed straight into the ${noun} is replaced. The notes themselves are never changed.`}
        >
          <Textarea
            id="compose-notes"
            value={notes}
            onChange={(e) => onNotes(e.target.value)}
            rows={6}
            placeholder="Fiona arrived on Tuesday. Gobi was not impressed…"
            disabled={locked}
          />
        </Field>

        {!locked && (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" size="sm" onClick={() => setPicking(true)}>
              Add ideas
            </Button>
            <Button
              size="sm"
              onClick={() => (hasText ? setConfirmWrite(true) : run.mutate("write"))}
              disabled={run.isPending || !hasSpec || (!hasNotes && !hasText)}
              title={hasText ? "Writes a new text from the notes and replaces the current one" : undefined}
            >
              {run.isPending && run.variables === "write" ? "Writing…" : "Write"}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => run.mutate("rewrite")}
              disabled={run.isPending || !hasSpec || !hasText}
              title="Revises the current text with the notes, keeping your edits"
            >
              {run.isPending && run.variables === "rewrite" ? "Rewriting…" : "Rewrite"}
            </Button>
            {previous !== null && !run.isPending && (
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  onWritten(previous.text, previous.language);
                  setPrevious(null);
                  toast("The previous text is back.", "success");
                }}
              >
                Undo
              </Button>
            )}
          </div>
        )}

        {confirmWrite && !run.isPending && (
          <div className="space-y-2 rounded border border-amber-200 bg-amber-50 p-2">
            <p className="text-sm text-gray-700">
              Write replaces the whole {noun} text with a new one from the notes and ideas. What you
              typed into the text yourself is not kept; put it into the notes first, or use Rewrite,
              which revises the current text instead. Undo brings the current text back.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                onClick={() => {
                  setConfirmWrite(false);
                  run.mutate("write");
                }}
              >
                Replace the text
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setConfirmWrite(false);
                  run.mutate("rewrite");
                }}
              >
                Rewrite instead
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setConfirmWrite(false)}>
                Cancel
              </Button>
            </div>
          </div>
        )}

        {hasSpec ? (
          <p className="text-xs text-gray-400">
            One call to the model per press, in the {noun}&apos;s original language, from the notes,
            the pictures&apos; descriptions and the writing this company&apos;s voice is anchored in.
            Nothing is saved until you press Save draft.
          </p>
        ) : (
          voice.isSuccess && (
            <p className="text-sm text-gray-500">
              This company has no voice yet. Write one under Voice, so the {noun} sounds like the
              company rather than like a model.
            </p>
          )
        )}

        {last && (
          <div className="flex flex-wrap items-center gap-2 text-xs text-gray-400">
            <span>Written by {last.model}</span>
            <span>·</span>
            <span>{styleAnchorSummary(last.style_anchors_used, last.style_corpus)}</span>
            {last.missing_galleries.length > 0 && (
              <span className="text-amber-600">
                · It dropped {last.missing_galleries.map((id) => `[gallery:${id}]`).join(", ")}.
                Those pictures now close the article; put the marker where they belong.
              </span>
            )}
          </div>
        )}

        {manageVoice && <VoiceEditor target="blog" />}

        {picking && (
          <IdeaPicker
            item={item}
            ensureSaved={ensureSaved}
            onClose={() => setPicking(false)}
            onAdded={(saved) => {
              onNotes(saved.notes);
              queryClient.setQueryData(["content-item", String(saved.id)], saved);
              queryClient.invalidateQueries({ queryKey: ["content-items"] });
              queryClient.invalidateQueries({ queryKey: ["content-galleries"] });
              queryClient.invalidateQueries({ queryKey: ["content-website"] });
            }}
          />
        )}
      </CardBody>
    </Card>
  );
}

/** The inbox, inside the composer: click the ideas that belong here. Their
 *  text goes into the notes, their pictures onto the article. */
function IdeaPicker({
  item,
  ensureSaved,
  onClose,
  onAdded,
}: {
  item: ContentItem | null;
  ensureSaved: () => Promise<ContentItem | null>;
  onClose: () => void;
  onAdded: (saved: ContentItem) => void;
}) {
  const toast = useToast();
  const [search, setSearch] = useState("");
  const [chosen, setChosen] = useState<number[]>([]);

  const ideas = useQuery({
    queryKey: ["content-items", "inbox", "picker", search],
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const query = new URLSearchParams({ inbox: "true", status: "draft", limit: "200" });
      if (search) query.set("search", search);
      const { data } = await api.get<ContentItemList>(`/content/items?${query}`);
      return data;
    },
  });

  const add = useMutation({
    mutationFn: async () => {
      const saved = await ensureSaved();
      if (!saved) throw new Error("not saved");
      const { data } = await api.post<ContentItem>(`/content/items/${saved.id}/ideas`, {
        item_ids: chosen,
      });
      return data;
    },
    onSuccess: (saved) => {
      onAdded(saved);
      toast(
        `${chosen.length} ${chosen.length === 1 ? "idea" : "ideas"} added to the notes, pictures attached.`,
        "success",
      );
      onClose();
    },
    onError: (e) => toast(errorText(e, "The ideas could not be added."), "error"),
  });

  const list = useMemo(() => ideas.data?.items ?? [], [ideas.data]);
  const tenant = item?.tenant_id;

  return (
    <Modal
      title="Add ideas"
      onClose={onClose}
      wide
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button
            variant="primary"
            onClick={() => add.mutate()}
            disabled={chosen.length === 0 || add.isPending}
          >
            {add.isPending ? "Adding…" : chosen.length ? `Add ${chosen.length} to the notes` : "Add to the notes"}
          </Button>
        </>
      }
    >
      <div className="space-y-3">
        <SearchField
          value={search}
          onSearch={setSearch}
          placeholder="Search ideas"
          ariaLabel="Search the ideas in the inbox"
        />
        {ideas.isLoading ? (
          <p className="text-sm text-gray-500">Loading the inbox…</p>
        ) : list.length === 0 ? (
          <p className="text-sm text-gray-400">
            {search ? "No idea matches that." : "The inbox is empty. Ideas from Telegram arrive here."}
          </p>
        ) : (
          <ScrollArea max="lg" className="space-y-2">
            {list.map((idea) => {
              const picked = chosen.includes(idea.id);
              const elsewhere = tenant !== undefined && idea.tenant_id !== tenant;
              return (
                <button
                  key={idea.id}
                  type="button"
                  aria-pressed={picked}
                  disabled={elsewhere}
                  onClick={() =>
                    setChosen((c) => (c.includes(idea.id) ? c.filter((i) => i !== idea.id) : [...c, idea.id]))
                  }
                  className={cx(
                    "flex w-full items-start gap-3 rounded border p-2 text-left focus:outline-none focus:ring-2 focus:ring-accent-500",
                    picked ? "border-accent-500 bg-card-raised" : "border-border",
                    "disabled:opacity-50",
                  )}
                >
                  {idea.assets[0] && (
                    <AssetThumb asset={idea.assets[0]} className="h-12 w-12 shrink-0" controls={false} />
                  )}
                  <span className="min-w-0 flex-1 space-y-0.5">
                    <span className="block text-sm text-gray-700 line-clamp-2">
                      {stripMarkers(idea.body) || idea.title || "No text, pictures only"}
                    </span>
                    <span className="block text-xs text-gray-400">
                      {formatDateTime(idea.occurred_at)}
                      {idea.assets.length > 0 &&
                        ` · ${idea.assets.length} ${idea.assets.length === 1 ? "picture" : "pictures"}`}
                      {elsewhere && " · belongs to another company"}
                    </span>
                  </span>
                  {picked && <Badge tone="accent">Chosen</Badge>}
                </button>
              );
            })}
          </ScrollArea>
        )}
      </div>
    </Modal>
  );
}
