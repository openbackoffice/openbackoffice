import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import type {
  ContentAsset,
  ContentItem,
  Interview,
  InterviewForm,
  InterviewGenerated,
  InterviewQuote,
  InterviewQuoteStatus,
  InterviewTarget,
} from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  Eyebrow,
  Field,
  Input,
  Modal,
  Segmented,
  Textarea,
} from "@/components/ui";
import { formatClock } from "@/components/meetings/meetingFormat";
import WebsitePanel from "@/components/marketing/WebsitePanel";
import VoiceEditor from "@/components/marketing/VoiceEditor";

/** The interview half of the composer (INTERVIEW-1).
 *
 *  the operator, 2026-10-17: *"interviews mit spannenden personen recorden, ein paar
 *  bilder oder videos hinzufügen, dann in einen artikel verwandeln …"* The text
 *  itself is edited in the composer's ordinary field; this panel holds what an
 *  interview adds, in the order of the work:
 *
 *    1. write it from the transcript (form, target, notes)
 *    2. the quotes, each checked by the CODE against the transcript, clickable
 *       to the place in the recording
 *    3. the reading copy for the interviewee and the two stamps
 *    4. the way out: the company website (the panel below) or the magazine export
 *
 *  ⚠️ **Every refusal on this screen is the server's sentence.** The panel shows
 *  `review_blockers` / `publish_blockers` as they come; it does not re-derive
 *  them, so the screen and the route cannot disagree about whether something
 *  may go out.
 */

const STATUS: Record<InterviewQuoteStatus, { label: string; tone: "success" | "danger" | "warning" | "info" }> = {
  verified: { label: "Found in the transcript", tone: "success" },
  confirmed: { label: "Confirmed after listening", tone: "info" },
  not_found: { label: "Not found as written", tone: "danger" },
  other_speaker: { label: "Said by another voice", tone: "danger" },
  off_record: { label: "Off the record", tone: "danger" },
  no_original: { label: "German original missing", tone: "warning" },
  no_transcript: { label: "No transcript to check", tone: "danger" },
};

function errorText(e: unknown, fallback: string): string {
  const detail = (e as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

/** Download a file from an authenticated route. A refusal arrives as a JSON
 *  blob, so its sentence is read out of the blob rather than lost. */
async function download(url: string, name: string): Promise<string | null> {
  try {
    const r = await api.get(url, { responseType: "blob", timeout: 180_000 });
    const href = URL.createObjectURL(r.data as Blob);
    const disposition = String(r.headers["content-disposition"] ?? "");
    const match = /filename="([^"]+)"/.exec(disposition);
    const a = document.createElement("a");
    a.href = href;
    a.download = match ? match[1] : name;
    a.click();
    URL.revokeObjectURL(href);
    return null;
  } catch (e: unknown) {
    const data = (e as { response?: { data?: unknown } }).response?.data;
    if (data instanceof Blob) {
      try {
        const parsed = JSON.parse(await data.text()) as { detail?: unknown };
        if (typeof parsed.detail === "string") return parsed.detail;
      } catch {
        /* not JSON */
      }
    }
    return "The download failed.";
  }
}

export default function InterviewPanel({
  item,
  body,
  dirty,
  attached,
  onBodyChange,
}: {
  item: ContentItem;
  body: string;
  dirty: boolean;
  attached: ContentAsset[];
  onBodyChange: (next: string) => void;
}) {
  const toast = useToast();
  const qc = useQueryClient();
  const key = ["content-interview", item.id];
  const { data: iv, isLoading, isError } = useQuery<Interview>({
    queryKey: key,
    queryFn: () => api.get(`/content/items/${item.id}/interview`).then((r) => r.data),
  });
  const [busy, setBusy] = useState(false);
  const [confirmRewrite, setConfirmRewrite] = useState(false);
  const [report, setReport] = useState<InterviewGenerated | null>(null);
  const [notes, setNotes] = useState("");
  const [videoUrl, setVideoUrl] = useState("");
  const [permalink, setPermalink] = useState("");
  const [showVoice, setShowVoice] = useState(false);

  useEffect(() => {
    if (iv) setNotes(iv.notes);
    // Seeded once per interview: a refetch must not throw away typed notes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [iv?.item_id]);

  function refresh(next?: Interview) {
    if (next) qc.setQueryData(key, next);
    else void qc.invalidateQueries({ queryKey: key });
  }

  async function act<T>(fn: () => Promise<T>, fallback: string, done?: string): Promise<T | null> {
    setBusy(true);
    try {
      const result = await fn();
      if (done) toast(done, "success");
      return result;
    } catch (e: unknown) {
      toast(errorText(e, fallback), "error");
      return null;
    } finally {
      setBusy(false);
    }
  }

  async function patch(fields: Record<string, unknown>) {
    const next = await act(
      () => api.patch<Interview>(`/content/items/${item.id}/interview`, fields).then((r) => r.data),
      "Could not save.",
    );
    if (next) refresh(next);
  }

  async function generate() {
    setConfirmRewrite(false);
    const result = await act(
      () => api.post<InterviewGenerated>(`/content/items/${item.id}/interview/generate`).then((r) => r.data),
      "The article could not be written.",
    );
    if (!result) {
      // ⚠️ A failure HERE is not proof that nothing was written (first real
      // run, 2026-10-18): the browser can stop waiting while the server goes on
      // and stores the article. Re-read what is stored, so the field never
      // keeps the old text that a later "Save draft" would write back over it.
      try {
        const stored = await api.get<ContentItem>(`/content/items/${item.id}`);
        refresh();
        await qc.invalidateQueries({ queryKey: ["content-item"] });
        if (stored.data.body !== body) {
          onBodyChange(stored.data.body);
          toast("The article was written after all. It is now in the text field.", "success");
        }
      } catch {
        /* the error toast above already said what failed */
      }
      return;
    }
    setReport(result);
    refresh(result.interview);
    // The text and the title are on the item: the composer re-reads it.
    await qc.invalidateQueries({ queryKey: ["content-item"] });
    const fresh = await api.get<ContentItem>(`/content/items/${item.id}`);
    onBodyChange(fresh.data.body);
    toast("Article written. Check every red quote before you send it.", "success");
  }

  async function quoteAction(path: string, payload: Record<string, unknown>, done?: string) {
    const next = await act(
      () => api.post<Interview>(`/content/items/${item.id}/interview/${path}`, payload).then((r) => r.data),
      "Could not save.",
      done,
    );
    if (next) refresh(next);
  }

  async function setOriginal(quote: InterviewQuote, original: string) {
    const next = await act(
      () =>
        api
          .put<Interview>(`/content/items/${item.id}/interview/quotes`, {
            article_text: quote.article_text,
            original_text: original,
          })
          .then((r) => r.data),
      "Could not save the original.",
    );
    if (next) refresh(next);
  }

  /** Blog or magazine: the article is out, at this address. */
  async function markPublished() {
    const next = await act(
      () =>
        api
          .post<Interview>(`/content/items/${item.id}/interview/published`, { permalink })
          .then((r) => r.data),
      "Could not record the publication.",
      "Recorded as published. It is now under What went out.",
    );
    if (next) {
      refresh(next);
      void qc.invalidateQueries({ queryKey: ["content-item"] });
      void qc.invalidateQueries({ queryKey: ["content-items"] });
    }
  }

  async function addVideo() {
    const result = await act(
      () => api.post<{ marker: string }>("/content/youtube", { url: videoUrl }).then((r) => r.data),
      "That is not a YouTube video address.",
    );
    if (!result) return;
    onBodyChange(`${body.trimEnd()}\n\n${result.marker}\n`);
    setVideoUrl("");
    toast("Video added at the end of the text. Move the marker to where it belongs.", "success");
  }

  if (isLoading) return <Card><CardBody><p className="text-sm text-gray-400">Loading the interview…</p></CardBody></Card>;
  if (isError || !iv) {
    return (
      <Card>
        <CardBody>
          <p className="text-sm text-red-700">The interview record of this article could not be loaded.</p>
        </CardBody>
      </Card>
    );
  }

  const written = Boolean(iv.generated_at);
  const reds = iv.quotes.filter((q) => q.red).length;
  const placeable = attached.filter((a, i) => i > 0 && a.kind === "image");
  // Durchspiel 2026-10-19: no full-recording player at the top any more. Each
  // quote plays its own half minute, cut on the server (`/interview/clip`).
  const canPlay = iv.recording_readable && iv.recording_has_audio;
  const published = iv.publication?.status === "published";

  return (
    <>
      <Card>
        <CardBody className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Eyebrow>Interview with {iv.interviewee_name}</Eyebrow>
            <div className="flex flex-wrap items-center gap-1.5">
              {iv.private && <Badge tone="accent">Private model</Badge>}
              <Badge tone="neutral">{iv.spoken_language === "de" ? "Spoken in German" : "Spoken in English"}</Badge>
              {iv.off_record_count > 0 && (
                <Badge tone="neutral">
                  {iv.off_record_count} part{iv.off_record_count === 1 ? "" : "s"} off the record
                </Badge>
              )}
              <Button variant="ghost" size="sm" onClick={() => setShowVoice((v) => !v)}>
                {showVoice ? "Done" : iv.target === "magazine" ? "Magazine voice" : "Blog voice"}
              </Button>
            </div>
          </div>
          {showVoice && <VoiceEditor target={iv.target} />}
          {!iv.recording_exists && (
            <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
              The recording was deleted, so the quotes can no longer be checked against it.
            </p>
          )}
          <div className="flex flex-wrap gap-4">
            <Field label="Form">
              <Segmented<InterviewForm>
                value={iv.form}
                onChange={(form) => void patch({ form })}
                ariaLabel="Form"
                options={[
                  { value: "portrait", label: "Portrait" },
                  { value: "qa", label: "Q&A" },
                ]}
              />
            </Field>
            <Field label="Where it goes">
              <Segmented<InterviewTarget>
                value={iv.target}
                onChange={(target) => void patch({ target })}
                ariaLabel="Where it goes"
                options={[
                  { value: "blog", label: "Blog" },
                  { value: "magazine", label: "Magazine" },
                ]}
              />
            </Field>
          </div>
          <Field
            label="Notes for the article"
            htmlFor="interview-notes"
            hint="Background, spellings, what to lead with. They go to the model as your notes, never as the interviewee's words."
          >
            <Textarea id="interview-notes" rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>
          <div className="flex flex-wrap items-center justify-end gap-2">
            {notes !== iv.notes && (
              <Button size="sm" disabled={busy} onClick={() => void patch({ notes })}>
                Save notes
              </Button>
            )}
            <Button
              variant="primary"
              size="sm"
              disabled={busy || dirty}
              title={dirty ? "Save the draft first" : undefined}
              onClick={() => (hasProse(body) ? setConfirmRewrite(true) : void generate())}
            >
              {busy ? "Working…" : written ? "Write the article again" : "Write the article"}
            </Button>
          </div>
          {iv.stale && (
            <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
              Parts of the interview were marked off the record after this text was written. Write it again before it
              goes anywhere, so nothing from those parts stays in it.
            </p>
          )}
          {report && (
            <p className="text-xs text-gray-500">
              Written by {report.model}. The model listed {report.quotes_listed} quote{report.quotes_listed === 1 ? "" : "s"}
              {report.unreadable_quotes > 0 ? `, ${report.unreadable_quotes} entry could not be read` : ""}
              {report.had_quote_list ? "" : " (no list came back; every quote is checked from the text anyway)"}. Style:{" "}
              {report.style_corpus}
              {report.dropped_anchors.length > 0 ? `, left out for length: ${report.dropped_anchors.join(", ")}` : ""}
              {report.missing_images.length > 0
                ? `. Pictures not placed: ${report.missing_images.map((i) => `[image:${i}]`).join(", ")}`
                : ""}
              .
            </p>
          )}
          {iv.generated_at && !report && (
            <p className="text-xs text-gray-500">
              Written {formatDateTime(iv.generated_at)} by {iv.generated_model}.
            </p>
          )}
        </CardBody>
      </Card>

      {written && (
        <Card>
          <CardBody className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Eyebrow>Quotes</Eyebrow>
              <Badge tone={reds ? "danger" : "success"}>
                {reds ? `${reds} to check` : iv.quotes.length ? "All checked" : "No quotes in the text"}
              </Badge>
            </div>
            <p className="text-xs text-gray-500">
              Every passage in quotation marks{iv.form === "qa" ? " and every answer" : ""} is checked against the
              transcript by the code, word for word. A red one blocks the reading copy and the publication until you
              listen and confirm it, or correct it. {dirty ? "Save the draft to check the text as it is now." : ""}
            </p>
            <ol className="space-y-3">
              {iv.quotes.map((q) => (
                <QuoteRow
                  key={q.article_key}
                  quote={q}
                  german={iv.spoken_language === "de"}
                  busy={busy}
                  clipUrl={
                    canPlay && q.at_seconds !== null
                      ? `/content/items/${item.id}/interview/clip?at=${q.at_seconds}`
                      : undefined
                  }
                  onConfirm={(kind) =>
                    void quoteAction("quotes/confirm", { article_text: q.article_text, kind }, "Confirmed.")
                  }
                  onUnconfirm={() => void quoteAction("quotes/unconfirm", { article_text: q.article_text })}
                  onOriginal={(text) => void setOriginal(q, text)}
                />
              ))}
            </ol>
          </CardBody>
        </Card>
      )}

      <Card>
        <CardBody className="space-y-3">
          <Eyebrow>Pictures and videos in the text</Eyebrow>
          <p className="text-xs text-gray-500">
            The first picture is the cover. Others go into the text where their marker stands. Videos are uploaded to
            YouTube by hand; paste the address and the code builds the embed for the blog and the magazine.
          </p>
          {placeable.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {placeable.map((a) => (
                <Button
                  key={a.id}
                  size="sm"
                  variant="secondary"
                  disabled={body.includes(`[image:${a.id}]`)}
                  onClick={() => onBodyChange(`${body.trimEnd()}\n\n[image:${a.id}]\n`)}
                >
                  {body.includes(`[image:${a.id}]`) ? `[image:${a.id}] is placed` : `Insert [image:${a.id}]`}
                </Button>
              ))}
            </div>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <Field label="YouTube video" htmlFor="interview-video" className="min-w-56 flex-1">
              <Input
                id="interview-video"
                value={videoUrl}
                placeholder="https://youtu.be/…"
                onChange={(e) => setVideoUrl(e.target.value)}
              />
            </Field>
            <Button size="sm" disabled={busy || !videoUrl.trim()} onClick={() => void addVideo()}>
              Add video
            </Button>
          </div>
        </CardBody>
      </Card>

      <Card>
        <CardBody className="space-y-3">
          <Eyebrow>Review by {iv.interviewee_name}</Eyebrow>
          <Blockers reasons={iv.review_blockers} />
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={busy || dirty || iv.review_blockers.length > 0}
              onClick={async () => {
                setBusy(true);
                const problem = await download(`/content/items/${item.id}/interview/review.pdf`, "draft-for-review.pdf");
                setBusy(false);
                if (problem) toast(problem, "error");
              }}
            >
              Download the reading copy (PDF)
            </Button>
            <span className="text-xs text-gray-500">You send it yourself. Nothing is mailed from here.</span>
          </div>
          <Stamp
            label="Sent to interviewee"
            at={iv.sent_at}
            by={iv.sent_by_name}
            disabled={busy || dirty || iv.review_blockers.length > 0}
            onSet={() => void quoteAction("stamp", { stamp: "sent" }, "Recorded as sent.")}
            onUnset={() => void quoteAction("unstamp", { stamp: "sent" })}
          />
          <Stamp
            label="Approved"
            at={iv.approved_at}
            by={iv.approved_by_name}
            invalid={Boolean(iv.approved_at) && !iv.approval_valid}
            disabled={busy || dirty || iv.review_blockers.length > 0}
            onSet={() => void quoteAction("stamp", { stamp: "approved" }, "Approval recorded for this text.")}
            onUnset={() => void quoteAction("unstamp", { stamp: "approved" })}
          />
          {iv.approved_at && !iv.approval_valid && (
            <p className="text-sm text-red-700">
              The text changed after the approval. Send the new version and record the approval again.
            </p>
          )}
        </CardBody>
      </Card>

      {iv.target === "magazine" ? (
        <MagazineCard
          iv={iv}
          busy={busy}
          dirty={dirty}
          published={published}
          permalink={permalink}
          setPermalink={setPermalink}
          onSave={(magazine) => void patch({ magazine })}
          onExport={async () => {
            setBusy(true);
            const problem = await download(`/content/items/${item.id}/interview/magazine.zip`, "magazine.zip");
            setBusy(false);
            if (problem) toast(problem, "error");
            else refresh();
          }}
          onPublished={() => void markPublished()}
        />
      ) : (
        <>
          {iv.publish_blockers.length > 0 && (
            <Card>
              <CardBody className="space-y-2">
                <Eyebrow>Before it goes to the website</Eyebrow>
                <Blockers reasons={iv.publish_blockers} />
              </CardBody>
            </Card>
          )}
          {/* The website panel (tenant B-WEB-1): it refuses with the same sentences
              until the list above is empty. */}
          <WebsitePanel item={item} sourceText={body} dirty={dirty} onInsertMarker={onBodyChange} />
          {/* Durchspiel 2026-10-19: once the pull request is merged (the feed would
              notice within the hour), this moves the article to What went out. */}
          {iv.publication?.channel === "website" && (
            <Card>
              <CardBody className="space-y-3">
                <Eyebrow>Published on the website?</Eyebrow>
                {published ? (
                  <p className="text-sm text-gray-700">
                    Published
                    {iv.publication.published_at ? ` on ${formatDateTime(iv.publication.published_at)}` : ""}
                    {iv.publication.permalink && (
                      <>
                        :{" "}
                        <a href={iv.publication.permalink} target="_blank" rel="noopener noreferrer" className="underline">
                          {iv.publication.permalink}
                        </a>
                      </>
                    )}
                  </p>
                ) : (
                  <>
                    <p className="text-xs text-gray-500">
                      When the pull request is merged and the post is live, record it here (or wait for the hourly feed check). The
                      article then moves from Drafts to What went out.
                    </p>
                    <div className="flex flex-wrap items-end gap-2">
                      <Field label="Address of the published post" htmlFor="wp-permalink" className="min-w-56 flex-1">
                        <Input
                          id="wp-permalink"
                          value={permalink}
                          placeholder={iv.publication.permalink ?? "https://…"}
                          onChange={(e) => setPermalink(e.target.value)}
                        />
                      </Field>
                      <Button size="sm" disabled={busy || !permalink.trim()} onClick={() => void markPublished()}>
                        Mark as published
                      </Button>
                    </div>
                  </>
                )}
              </CardBody>
            </Card>
          )}
        </>
      )}

      {iv.audio_delete_after && (
        <p className="text-xs text-gray-500">
          The interview's audio is kept until the article is published and 30 days after, at the latest until{" "}
          {formatDateTime(iv.audio_delete_after, { day: "2-digit", month: "short", year: "numeric" })}. It is not in the
          backup.
        </p>
      )}

      {confirmRewrite && (
        <Modal
          title="Write the article again?"
          onClose={() => setConfirmRewrite(false)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setConfirmRewrite(false)}>
                Cancel
              </Button>
              <Button variant="primary" onClick={() => void generate()}>
                Replace the text
              </Button>
            </>
          }
        >
          <p className="text-sm text-gray-700">
            This replaces the text, the quote list and every confirmation, and takes back “Sent” and “Approved”: a new
            text is a new review. Your edits to the current text are lost.
          </p>
        </Modal>
      )}
    </>
  );
}

/** "https://example.org/" -> "example.org". The site is configuration (NI-1). */
function siteHost(url: string): string {
  return url.replace(/^https?:\/\//, "").replace(/\/+$/, "");
}

/** The same rule as `grav_export.slugify`, to show what the category becomes.
 *  A preview only: the server derives the real one. */
function slugPreview(label: string): string {
  return label
    .toLowerCase()
    .replace(/ä/g, "ae")
    .replace(/ö/g, "oe")
    .replace(/ü/g, "ue")
    .replace(/ß/g, "ss")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

function Blockers({ reasons }: { reasons: string[] }) {
  if (reasons.length === 0) return <p className="text-sm text-gray-500">Nothing in the way.</p>;
  return (
    <ul className="list-disc space-y-1 pl-5 text-sm text-gray-700">
      {reasons.map((r) => (
        <li key={r}>{r}</li>
      ))}
    </ul>
  );
}

function Stamp({
  label,
  at,
  by,
  invalid = false,
  disabled,
  onSet,
  onUnset,
}: {
  label: string;
  at: string | null;
  by: string | null;
  invalid?: boolean;
  disabled: boolean;
  onSet: () => void;
  onUnset: () => void;
}) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-card-raised px-3 py-2">
      <div className="text-sm text-gray-700">
        <span className="font-medium text-gray-900">{label}</span>
        {at ? (
          <span className="text-gray-500">
            {" "}
            · {formatDateTime(at)} by {by ?? "unknown"}
            {invalid ? " · no longer matches the text" : ""}
          </span>
        ) : (
          <span className="text-gray-500"> · not yet</span>
        )}
      </div>
      {at ? (
        <Button size="sm" variant="ghost" onClick={onUnset}>
          Take back
        </Button>
      ) : (
        <Button size="sm" disabled={disabled} onClick={onSet}>
          Record “{label}”
        </Button>
      )}
    </div>
  );
}

function QuoteRow({
  quote,
  german,
  busy,
  clipUrl,
  onConfirm,
  onUnconfirm,
  onOriginal,
}: {
  quote: InterviewQuote;
  german: boolean;
  busy: boolean;
  /** The half-minute clip around this quote; absent when it cannot be heard. */
  clipUrl?: string;
  onConfirm: (kind: "listened" | "not_spoken") => void;
  onUnconfirm: () => void;
  onOriginal: (text: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [original, setOriginal] = useState(quote.original_text);
  const status = STATUS[quote.status];
  const [clip, setClip] = useState<{ src: string | null; loading: boolean; error: string | null }>({
    src: null,
    loading: false,
    error: null,
  });
  useEffect(() => () => {
    if (clip.src) URL.revokeObjectURL(clip.src);
  }, [clip.src]);

  async function play() {
    if (!clipUrl || clip.loading) return;
    if (clip.src) {
      setClip({ src: null, loading: false, error: null });
      return;
    }
    setClip({ src: null, loading: true, error: null });
    try {
      const r = await api.get(clipUrl, { responseType: "blob", timeout: 60_000 });
      setClip({ src: URL.createObjectURL(r.data as Blob), loading: false, error: null });
    } catch {
      setClip({ src: null, loading: false, error: "This part of the recording could not be loaded." });
    }
  }

  return (
    <li className="space-y-1.5 rounded-lg border border-border bg-card-raised p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={status.tone}>{status.label}</Badge>
        {quote.kind === "answer" && <Badge tone="neutral">Answer</Badge>}
        {quote.at_seconds !== null &&
          (clipUrl ? (
            <button
              type="button"
              onClick={() => void play()}
              title={clip.src ? "Close the player" : "Listen here: half a minute from just before this point"}
              className="font-mono text-xs text-gray-500 underline-offset-2 hover:text-gray-900 hover:underline max-md:min-h-[44px] max-md:min-w-[44px]"
            >
              {formatClock(quote.at_seconds)} {clip.loading ? "…" : clip.src ? "■" : "▶"}
            </button>
          ) : (
            <span className="font-mono text-xs text-gray-500">{formatClock(quote.at_seconds)}</span>
          ))}
        {quote.status === "confirmed" && quote.confirmed_by_name && (
          <span className="text-xs text-gray-500">
            {quote.confirmed_kind === "not_spoken" ? "Marked “not a spoken quote”" : "Listened and confirmed"} by{" "}
            {quote.confirmed_by_name}
            {quote.confirmed_at ? `, ${formatDateTime(quote.confirmed_at)}` : ""}
          </span>
        )}
      </div>
      {clip.src && (
        // autoPlay: the click that asked for it is the user gesture browsers want.
        <audio controls autoPlay src={clip.src} className="w-full" />
      )}
      {clip.error && <p className="text-xs text-red-700">{clip.error}</p>}
      <p className="text-sm text-gray-900">“{quote.article_text}”</p>
      {german && (
        <div className="text-xs text-gray-600">
          <span className="text-gray-500">German original: </span>
          {editing ? (
            <div className="mt-1 space-y-1.5">
              <Textarea rows={2} value={original} onChange={(e) => setOriginal(e.target.value)} />
              <div className="flex justify-end gap-2">
                <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                  Cancel
                </Button>
                <Button
                  size="sm"
                  disabled={busy}
                  onClick={() => {
                    onOriginal(original);
                    setEditing(false);
                  }}
                >
                  Save and check
                </Button>
              </div>
            </div>
          ) : (
            <>
              {quote.original_text ? `„${quote.original_text}“` : "none yet"}{" "}
              <button
                type="button"
                className="text-gray-500 underline underline-offset-2 hover:text-gray-900"
                onClick={() => {
                  setOriginal(quote.original_text);
                  setEditing(true);
                }}
              >
                edit
              </button>
            </>
          )}
        </div>
      )}
      {quote.context && (
        <p className="text-xs text-gray-500">
          <span className="text-gray-400">In the transcript: </span>
          {quote.context}
        </p>
      )}
      {quote.red && quote.detail && <p className="text-xs text-red-700">{quote.detail}</p>}
      {(quote.confirmable && quote.status !== "confirmed") || quote.status === "confirmed" ? (
        <div className="flex flex-wrap justify-end gap-2">
          {quote.status === "confirmed" ? (
            <Button size="sm" variant="ghost" disabled={busy} onClick={onUnconfirm}>
              Take back the confirmation
            </Button>
          ) : (
            <>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => onConfirm("not_spoken")}>
                Not a spoken quote
              </Button>
              <Button size="sm" disabled={busy} onClick={() => onConfirm("listened")}>
                I listened: this was said
              </Button>
            </>
          )}
        </div>
      ) : null}
    </li>
  );
}

function MagazineCard({
  iv,
  busy,
  dirty,
  published,
  permalink,
  setPermalink,
  onSave,
  onExport,
  onPublished,
}: {
  iv: Interview;
  busy: boolean;
  dirty: boolean;
  published: boolean;
  permalink: string;
  setPermalink: (v: string) => void;
  onSave: (magazine: Record<string, unknown>) => void;
  onExport: () => void;
  onPublished: () => void;
}) {
  const [m, setM] = useState(iv.magazine);
  useEffect(() => setM(iv.magazine), [iv.magazine]);
  const changed = JSON.stringify(m) !== JSON.stringify(iv.magazine);
  return (
    <Card>
      <CardBody className="space-y-3">
        <Eyebrow>Magazine{iv.site ? ` (${siteHost(iv.site)})` : ""}</Eyebrow>
        <p className="text-xs text-gray-500">
          The export is a Grav page folder with the English and the German page and the pictures. Upload it into
          user/pages/03.magazine/ and extract it there. Downloading it publishes nothing.
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Standfirst" htmlFor="mag-dek" hint="The line under the title.">
            <Textarea id="mag-dek" rows={2} value={m.dek} onChange={(e) => setM({ ...m, dek: e.target.value })} />
          </Field>
          <Field label="Description" htmlFor="mag-meta" hint="For search results and the article card.">
            <Textarea id="mag-meta" rows={2} value={m.meta} onChange={(e) => setM({ ...m, meta: e.target.value })} />
          </Field>
          <Field
            label="Category (English)"
            htmlFor="mag-cat-en"
            hint={
              m.category_en.trim()
                ? `Becomes the filter key “${slugPreview(m.category_en)}”. It has to be one of the magazine's categories.`
                : "Exactly as the magazine's own category is called."
            }
          >
            <Input id="mag-cat-en" value={m.category_en} onChange={(e) => setM({ ...m, category_en: e.target.value })} />
          </Field>
          <Field label="Category (German)" htmlFor="mag-cat-de" hint="The same category on the German page.">
            <Input id="mag-cat-de" value={m.category_de} onChange={(e) => setM({ ...m, category_de: e.target.value })} />
          </Field>
          <Field label="Page address" htmlFor="mag-slug" hint="/magazine/… in lowercase with hyphens.">
            <Input id="mag-slug" value={m.slug} onChange={(e) => setM({ ...m, slug: e.target.value })} />
          </Field>
          <Field label="Folder number" htmlFor="mag-num" hint="Sets the order on the magazine page: the next free number there.">
            <Input
              id="mag-num"
              type="number"
              min={1}
              max={99}
              value={m.folder_number ?? ""}
              onChange={(e) => setM({ ...m, folder_number: e.target.value ? Number(e.target.value) : null })}
            />
          </Field>
          <Field label="Picture credit" htmlFor="mag-credit">
            <Input id="mag-credit" value={m.hero_credit} onChange={(e) => setM({ ...m, hero_credit: e.target.value })} />
          </Field>
        </div>
        <div className="flex justify-end">
          <Button
            size="sm"
            disabled={busy || !changed}
            onClick={() =>
              onSave({
                dek: m.dek,
                meta: m.meta,
                category_en: m.category_en,
                category_de: m.category_de,
                slug: m.slug,
                folder_number: m.folder_number,
                hero_credit: m.hero_credit,
              })
            }
          >
            Save magazine fields
          </Button>
        </div>
        <Blockers reasons={iv.publish_blockers} />
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            disabled={busy || dirty || changed || iv.publish_blockers.length > 0 || published}
            onClick={onExport}
          >
            Download the magazine export (.zip)
          </Button>
        </div>
        {published ? (
          <p className="text-sm text-gray-700">
            Published
            {iv.publication?.published_at ? ` on ${formatDateTime(iv.publication.published_at)}` : ""}:{" "}
            {iv.publication?.permalink && (
              <a href={iv.publication.permalink} target="_blank" rel="noopener noreferrer" className="underline">
                {iv.publication.permalink}
              </a>
            )}
          </p>
        ) : (
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Address after uploading" htmlFor="mag-permalink" className="min-w-56 flex-1">
              <Input
                id="mag-permalink"
                value={permalink}
                placeholder={iv.site ? `https://${siteHost(iv.site)}/magazine/…` : "https://…/magazine/…"}
                onChange={(e) => setPermalink(e.target.value)}
              />
            </Field>
            <Button
              size="sm"
              disabled={busy || !permalink.trim() || iv.publish_blockers.length > 0}
              onClick={onPublished}
            >
              Mark as published
            </Button>
          </div>
        )}
      </CardBody>
    </Card>
  );
}

/** Is there text in the field that a rewrite would throw away? Markers alone
 *  are not: a video marker is carried across by the server, pictures are
 *  placed again (Durchspiel 2026-10-18: the warning "your edits are lost"
 *  appeared for a field holding nothing but a YouTube marker). */
export function hasProse(body: string): boolean {
  return body
    .replace(/\[(?:image|gallery):\s*\d+\s*\]/g, "")
    .replace(/\[youtube:[A-Za-z0-9_-]{11}\]/g, "")
    .trim().length > 0;
}
