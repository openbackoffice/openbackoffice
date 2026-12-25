import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { appendMarker, markerSummary, resolveMarkers } from "@/lib/galleryMarkers";
import { useToast } from "@/components/Toast";
import type {
  ContentGallery,
  ContentGalleryList,
  ContentItem,
  ContentWebsiteBuild,
  ContentWebsiteState,
} from "@/lib/types";
import { Badge, Button, Card, CardBody, Eyebrow, Field, Input, ScrollArea, Textarea, cx } from "@/components/ui";

/** "13 Aug 2026", business time (naive UTC from the server, see lib/datetime). */
function formatDay(iso: string): string {
  return formatDateTime(iso, { day: "2-digit", month: "short", year: "numeric" });
}

function errorText(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}

type Fields = { slug: string; excerpt_en: string; excerpt_de: string };

function fieldsOf(s: ContentWebsiteState): Fields {
  return { slug: s.slug, excerpt_en: s.excerpt_en, excerpt_de: s.excerpt_de };
}

const LABEL = { en: "English", de: "German" } as const;
/** Build states that will not change by waiting. */
const SETTLED = new Set(["success", "failure", "merged", "closed", "none", "unknown"]);

/** Sections, pictures and the company website (tenant B-WEB-1, reshaped in
 *  BLOG-STREAMLINE 2026-11-19).
 *
 *  What moved OUT of this panel and why: the German title and text are a tab
 *  of the article editor now (both languages are equal, either can be the
 *  original), and every picture's description sits under the picture in
 *  "Pictures and video", not only the cover's here.
 *
 *  What is new: the company (with a button where there was only SQL), the
 *  warnings the server knows before a publish (pictures that close the
 *  article as a gallery), and the build. "Open pull request" used to answer
 *  "Opening…" and then nothing, while the red build on GitHub went unseen;
 *  the panel now follows the build until it has a verdict.
 *
 *  "Open pull request" still never publishes. the operator’s merge is the approval.
 */
export default function WebsitePanel({
  item,
  sourceText,
  dirty,
  onInsertMarker,
  ensureSaved,
}: {
  /** The SAVED entry; null while the composer holds an unsaved draft. */
  item: ContentItem | null;
  /** The original-language text, live (markers resolve against this). */
  sourceText: string;
  dirty: boolean;
  onInsertMarker: (next: string) => void;
  /** Save the composer first, so the server acts on what is on the screen.
   *  Absent (the interview panel): unsaved changes block, as before. */
  ensureSaved?: () => Promise<ContentItem | null>;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const itemId = item?.id;

  const galleries = useQuery({
    queryKey: ["content-galleries", itemId],
    enabled: Boolean(itemId),
    queryFn: async () => {
      const { data } = await api.get<ContentGalleryList>(`/content/items/${itemId}/galleries`);
      return data;
    },
  });
  const website = useQuery({
    queryKey: ["content-website", itemId],
    enabled: Boolean(itemId),
    queryFn: async () => {
      const { data } = await api.get<ContentWebsiteState>(`/content/items/${itemId}/website`);
      return data;
    },
  });
  const s = website.data;
  const pub = s?.publication ?? null;

  /** Following the build after a publish: poll until it settles. */
  const [watching, setWatching] = useState(false);
  const build = useQuery({
    queryKey: ["content-website-build", itemId],
    enabled: Boolean(itemId && pub?.pr_number),
    queryFn: async () => {
      const { data } = await api.get<ContentWebsiteBuild>(`/content/items/${itemId}/website/build`);
      return data;
    },
    refetchInterval: (query) =>
      watching && !SETTLED.has(query.state.data?.state ?? "pending") ? 8000 : false,
  });
  useEffect(() => {
    if (build.data && SETTLED.has(build.data.state)) setWatching(false);
  }, [build.data]);

  const [fields, setFields] = useState<Fields | null>(null);
  useEffect(() => {
    if (website.data) setFields(fieldsOf(website.data));
  }, [website.data]);
  const fieldsDirty = Boolean(s && fields && JSON.stringify(fields) !== JSON.stringify(fieldsOf(s)));

  const known: ContentGallery[] = galleries.data?.galleries ?? [];
  const mapping = resolveMarkers(sourceText, known);

  function settle(data: ContentWebsiteState) {
    queryClient.setQueryData(["content-website", itemId], data);
    setFields(fieldsOf(data));
    queryClient.invalidateQueries({ queryKey: ["content-item"] });
    queryClient.invalidateQueries({ queryKey: ["content-items"] });
  }

  async function saveFields() {
    if (!fieldsDirty || !fields) return;
    const { data } = await api.put<ContentWebsiteState>(`/content/items/${itemId}/website`, {
      ...fields,
      slug: s?.slug_locked ? undefined : fields.slug,
    });
    settle(data);
  }

  const save = useMutation({
    mutationFn: saveFields,
    onSuccess: () => toast("Website fields saved.", "success"),
    onError: (e) => toast(errorText(e, "Saving failed."), "error"),
  });

  const translate = useMutation({
    mutationFn: async (overwrite: boolean) => {
      await ensureSaved?.();
      await saveFields();
      const { data } = await api.post<ContentWebsiteState>(`/content/items/${itemId}/website/translate`, {
        overwrite,
      });
      return data;
    },
    onSuccess: (data) => {
      settle(data);
      toast(
        `The ${LABEL[data.source_lang === "en" ? "de" : "en"]} tab and both excerpts are filled in. Read them before you publish.`,
        "success",
      );
    },
    onError: (e) => toast(errorText(e, "The translation failed."), "error"),
  });

  const move = useMutation({
    mutationFn: async () => {
      const { data } = await api.post<ContentWebsiteState>(`/content/items/${itemId}/website/move-company`);
      return data;
    },
    onSuccess: (data) => {
      settle(data);
      toast(`Moved to ${data.website_company_name ?? "the website's company"}.`, "success");
    },
    onError: (e) => toast(errorText(e, "The article could not be moved."), "error"),
  });

  const publish = useMutation({
    mutationFn: async () => {
      await ensureSaved?.();
      await saveFields();
      const { data } = await api.post<ContentWebsiteState>(`/content/items/${itemId}/website/publish`);
      return data;
    },
    onSuccess: (data) => {
      settle(data);
      setWatching(true);
      queryClient.invalidateQueries({ queryKey: ["content-website-build", itemId] });
      toast(
        `Pull request #${data.publication?.pr_number ?? ""} is open. The site is being built; this panel shows the result.`,
        "success",
      );
    },
    onError: (e) => toast(errorText(e, "The pull request could not be opened."), "error"),
  });

  if (!item) {
    return (
      <Card>
        <CardBody className="space-y-2">
          <Eyebrow>Company website</Eyebrow>
          <p className="text-sm text-gray-400">
            Save the draft first. The website check reads the saved article.
          </p>
        </CardBody>
      </Card>
    );
  }

  const busy = save.isPending || translate.isPending || publish.isPending || move.isPending;
  // The blockers are computed on the SAVED article. With unsaved changes they
  // may be stale, so the publish button saves first and the server decides.
  const blockers = s?.blockers ?? [];
  /** Why "Open pull request" is grey, said UNDER the button (run-through
   *  2026-11-19: it was grey with nothing on the screen saying why; the
   *  reason sat in a section that was not even shown). Only a gallery placed
   *  twice still stops it on the screen; unplaced idea pictures close the
   *  article and a marker without pictures is left out (server warnings). */
  const publishReason: string | null = !s
    ? null
    : mapping.repeated.length > 0
      ? `The same pictures are placed twice in the text (${mapping.repeated
          .map((id) => `[gallery:${id}]`)
          .join(", ")}). Delete one of the two lines.`
      : !ensureSaved && dirty
        ? "Save the draft first: the pull request is built from the saved text."
        : !dirty && !fieldsDirty && blockers.length > 0
          ? `${blockers.length === 1 ? "One point" : `${blockers.length} points`} in the list above still ${
              blockers.length === 1 ? "needs" : "need"
            } fixing.`
          : null;
  const publishBlocked = busy || !s || publishReason !== null;
  const src = s?.source_lang ?? "en";
  const dst = src === "en" ? "de" : "en";
  const hasTranslation = Boolean(s && (dst === "de" ? s.title_de || s.body_de : s.title_en));
  const set = (key: keyof Fields) => (value: string) => setFields((f) => (f ? { ...f, [key]: value } : f));
  const b = build.data;

  return (
    <Card>
      <CardBody className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Eyebrow>Company website</Eyebrow>
          {pub?.status === "published" ? (
            <Badge tone="success">Live on the website</Badge>
          ) : pub?.pr_number ? (
            <Badge tone="neutral">Pull request #{pub.pr_number} open</Badge>
          ) : null}
        </div>

        {website.isLoading || !s || !fields ? (
          <p className="text-sm text-gray-500">Reading the website state…</p>
        ) : (
          <>
            {!s.github_configured && (
              <p className="text-sm text-amber-600">
                No GitHub repository or token is set yet. An admin enters them in Settings → Instance →
                Company website.
              </p>
            )}

            {s.can_move_company && (
              <div className="flex flex-wrap items-center gap-2 rounded border border-amber-200 bg-amber-50 p-2">
                <p className="flex-1 text-sm text-gray-700">
                  This article belongs to {s.company_name}; the website belongs to {s.website_company_name}.
                </p>
                <Button size="sm" onClick={() => move.mutate()} disabled={busy}>
                  {move.isPending ? "Moving…" : `Move to ${s.website_company_name}`}
                </Button>
              </div>
            )}

            <div className="grid gap-3 sm:grid-cols-2">
              <Field
                label="Address"
                htmlFor="web-slug"
                hint={s.slug_locked ? "The post is live; its address stays." : `${s.site_url ?? "The site"}/${fields.slug || "…"}/`}
              >
                <Input
                  id="web-slug"
                  value={fields.slug}
                  disabled={s.slug_locked}
                  onChange={(e) => set("slug")(e.target.value.toLowerCase())}
                />
              </Field>
              <div />
              <Field label="Excerpt (English)" htmlFor="web-ex-en" hint="One or two sentences, shown on the blog list and in link previews.">
                <Textarea id="web-ex-en" rows={2} value={fields.excerpt_en} onChange={(e) => set("excerpt_en")(e.target.value)} />
              </Field>
              <Field label="Excerpt (German)" htmlFor="web-ex-de">
                <Textarea id="web-ex-de" rows={2} value={fields.excerpt_de} onChange={(e) => set("excerpt_de")(e.target.value)} />
              </Field>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => translate.mutate(hasTranslation)}
                disabled={busy || (!ensureSaved && dirty)}
                title={`Fills the ${LABEL[dst]} tab and both excerpts from the ${LABEL[src]} original`}
              >
                {translate.isPending
                  ? "Translating…"
                  : hasTranslation
                    ? `Translate into ${LABEL[dst]} again`
                    : `Translate into ${LABEL[dst]}`}
              </Button>
              {fieldsDirty && (
                <Button variant="secondary" size="sm" onClick={() => save.mutate()} disabled={busy}>
                  {save.isPending ? "Saving…" : "Save website fields"}
                </Button>
              )}
            </div>
            {s.marker_mismatch.length > 0 && (
              <p className="text-sm text-amber-600">
                The {LABEL[dst]} tab has different picture markers: {s.marker_mismatch.join("; ")}. Translate again,
                or copy the marker lines across.
              </p>
            )}

            {(blockers.length > 0 || s.warnings.length > 0) && (
              <ul className="list-disc space-y-0.5 pl-5 text-sm">
                {blockers
                  // Both are said above already, each with its way out.
                  .filter((x) => !(s.can_move_company && x.includes("belongs to")))
                  .filter((x) => s.github_configured || !x.startsWith("No GitHub repository"))
                  .map((x) => (
                    <li key={x} className="text-amber-600">
                      {x}
                    </li>
                  ))}
                {s.warnings.map((x) => (
                  <li key={x} className="text-gray-500">
                    {x}
                  </li>
                ))}
              </ul>
            )}
            {(dirty || fieldsDirty) && blockers.length > 0 && (
              <p className="text-xs text-gray-400">This list is from the last save; publishing saves first.</p>
            )}

            <div className="space-y-2 border-t border-border pt-3">
              <div className="flex flex-wrap items-center gap-3">
                <Button size="sm" onClick={() => publish.mutate()} disabled={publishBlocked}>
                  {publish.isPending ? "Sending…" : pub?.pr_number ? "Update pull request" : "Open pull request"}
                </Button>
                {pub?.pr_url && (
                  <a
                    href={pub.pr_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="rounded text-sm text-accent-600 hover:underline focus:outline-none focus:ring-2 focus:ring-accent-500"
                  >
                    Pull request #{pub.pr_number} on GitHub
                  </a>
                )}
                {pub?.live_url && (
                  <a
                    href={pub.live_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="rounded text-sm text-accent-600 hover:underline focus:outline-none focus:ring-2 focus:ring-accent-500"
                  >
                    Open the live post
                  </a>
                )}
              </div>
              {publishReason && !busy && (
                <p className="text-sm text-amber-600">{publishReason}</p>
              )}
              {publish.isPending && (
                <p className="text-sm text-gray-500">
                  Preparing the pictures and opening the pull request. This takes about twenty seconds.
                </p>
              )}
              {b && b.state !== "none" && pub?.pr_number && (
                <p
                  className={cx(
                    "text-sm",
                    b.state === "failure" ? "text-red-700" : b.state === "success" ? "text-green-700" : "text-gray-500",
                  )}
                >
                  {b.state === "pending" && "The site is being built on GitHub…"}
                  {b.state === "success" && "The site builds. Merge the pull request to publish."}
                  {b.state === "failure" && `The site build failed${b.detail ? `: ${b.detail}` : ""}.`}
                  {b.state === "unknown" && "The build status cannot be read with this token."}
                  {b.state === "merged" && "Merged. The post goes live within about ten minutes."}
                  {b.state === "closed" && "The pull request was closed without merging."}{" "}
                  {b.url && b.state !== "merged" && (
                    <a
                      href={b.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="rounded text-accent-600 hover:underline focus:outline-none focus:ring-2 focus:ring-accent-500"
                    >
                      Details
                    </a>
                  )}
                  {!watching && b.state === "pending" && (
                    <Button variant="ghost" size="sm" onClick={() => setWatching(true)}>
                      Follow
                    </Button>
                  )}
                </p>
              )}
              <p className="text-xs text-gray-400">
                Nothing goes live from here. The pull request waits on GitHub; merging it publishes the post within
                about ten minutes, and this article then moves to “What went out”.
              </p>
            </div>
          </>
        )}

        {known.length > 0 && (
          <div className="space-y-2 border-t border-border pt-4">
            <Eyebrow>Pictures from the ideas</Eyebrow>
            <p className={cx("text-sm", mapping.ready ? "text-gray-500" : "text-amber-600")}>{markerSummary(mapping)}</p>
            <ScrollArea max="lg" className="space-y-2">
              {mapping.placements.map(({ gallery, placed, repeated }) => (
                <div
                  key={gallery.item_id}
                  className={cx(
                    "rounded border p-2 space-y-2",
                    placed && !repeated ? "border-border bg-card-raised" : "border-amber-200 bg-amber-50",
                  )}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <p className="truncate text-sm text-gray-700">{gallery.label}</p>
                      <p className="text-xs text-gray-400">
                        {formatDay(gallery.occurred_at)} · {gallery.assets.length}{" "}
                        {gallery.assets.length === 1 ? "picture" : "pictures"} · <code>{gallery.marker}</code>
                      </p>
                    </div>
                    {repeated ? (
                      <Badge tone="warning">Twice in the text</Badge>
                    ) : placed ? (
                      <Badge tone="success">Placed</Badge>
                    ) : (
                      <Button variant="secondary" size="sm" onClick={() => onInsertMarker(appendMarker(sourceText, gallery.marker))}>
                        Put it at the end
                      </Button>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {gallery.assets.map((asset) => (
                      <img
                        key={asset.id}
                        src={asset.url}
                        alt={asset.alt_text ?? "Picture without a description"}
                        loading="lazy"
                        className="h-12 w-12 rounded border border-border object-cover"
                      />
                    ))}
                  </div>
                </div>
              ))}
            </ScrollArea>
          </div>
        )}
      </CardBody>
    </Card>
  );
}
