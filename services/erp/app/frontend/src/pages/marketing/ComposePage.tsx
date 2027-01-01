import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Icon from "@/components/Icon";
import AssetThumb from "@/components/marketing/AssetThumb";
import { api } from "@/lib/api";
import {
  businessTimeLabel,
  apiToBusinessLocal,
  businessLocalToApi,
  formatDateTime,
} from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";
import MarketingNav from "@/components/marketing/MarketingNav";
import ArticleDraftPanel from "@/components/marketing/ArticleDraftPanel";
import NewsletterPanel from "@/components/marketing/NewsletterPanel";
import WebsitePanel from "@/components/marketing/WebsitePanel";
import InterviewPanel from "@/components/marketing/InterviewPanel";
import ArticleTextEditor, { type Lang } from "@/components/marketing/ArticleTextEditor";
import PictureDescription from "@/components/marketing/PictureDescription";
import { imageMarker, imagesMarker, insertBlock, placedPictureIds } from "@/lib/textInsert";
import { followServer } from "@/lib/serverSync";
import { ALL_CHANNELS, channelLabel, channelWarnings } from "@/lib/channelLimits";
import { appendTag, tagsInText } from "@/lib/hashtags";
import type {
  ContentAsset,
  ContentAssetList,
  ContentChannel,
  ContentItem,
  ContentKind,
  ContentTagList,
} from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  Eyebrow,
  Field,
  FilePicker,
  Input,
  PageHeader,
  PageState,
  ScrollArea,
  Select,
  TOUCH_TARGET,
  Textarea,
  cx,
  TOUCH_HIT,
} from "@/components/ui";

/** The composer — where a post is written and given a time (Session SO-2 Teil A).
 *
 *  WHY THIS SCREEN EXISTS, IN ONE MEASUREMENT
 *  ------------------------------------------
 *  Not because composing was missing: the bot has composed for months. Because
 *  a draft in the bot lives in process memory against ~1.5 restarts a day and a
 *  24-hour TTL, so it survives **under 16 hours on average**. Everything typed
 *  here is a row in Postgres before it is anything else.
 *
 *  ⚠️ **Nothing on this screen publishes.** There is no button that reaches a
 *  channel, because there is nothing behind it yet — Teil C gives the bot a
 *  route to fetch what is due. A plan whose time passes is therefore MARKED
 *  overdue and left alone: no status change, no alarm, no job. A watchman with
 *  no caller is the failure mode SO-1 spent a block avoiding, and the operator
 *  confirmed the choice in the scope sync.
 *
 *  A SEPARATE ROUTE, NOT A THIRD TAB
 *  ---------------------------------
 *  `ContentPage` is 500 lines of two READING views, and this is a form. Two
 *  reasons decided it, and the second is the load-bearing one:
 *
 *    1. the two things are read differently — a catalogue is browsed, a draft is
 *       worked on;
 *    2. **the back button.** The UI rule is that a filtered list survives a trip
 *       into a detail and back. A third `Segmented` tab is component state, so
 *       "back" from it would leave the module entirely. A URL cannot do that.
 *
 *  `MarketingNav` keeps its two links: this is reached from the Drafts view, not
 *  from the module's own navigation, which keeps D48 intact.
 *
 *  TIME
 *  ----
 *  The field takes BUSINESS time (SAST) and the API gets UTC — `lib/datetime.ts`
 *  owns both directions and states why the zone is fixed rather than the
 *  viewer's. The label beside the field says which zone it is, because a time
 *  without a zone is a time somebody reads wrong.
 */

/** ⚠️ **The channel list, the labels and the limits moved into
 *  `lib/channelLimits.ts` in SO-2 Teil D**, and the move is the point rather
 *  than tidying. This file used to carry `CHANNELS_NEEDING_MEDIA`, a list of
 *  two, which said Facebook refuses a post without a picture. It does not:
 *  `social_post_to_facebook` has an explicit text-only branch that posts the
 *  message to `/feed`. Instagram is the one that genuinely refuses.
 *
 *  So the screen was stating something false about our own system — the same
 *  class of defect as "Nothing is published from here yet", pointing the other
 *  way. Every limit now comes from one module that names the adapter each
 *  number was read out of, and an unknown channel there says so instead of
 *  falling through to silence. */

type SaveState = "idle" | "saving";

/** The catalogue tile, with this screen's wording and its own answer to
 *  `controls`. The shared component is [AssetThumb]; see there for why a video
 *  needs both the `#t=0.1` seek and the badge. */
/** The sources a person writes (`models/content.py` → `WRITABLE_SOURCES`).
 *  `meeting` is an article created from an interview (INTERVIEW-1). */
const WRITABLE_SOURCES = ["manual", "meeting"];

type ServerTexts = { title: string; body: string; title_de: string; body_de: string; notes: string };

function serverTexts(item: ContentItem): ServerTexts {
  return {
    title: item.title ?? "",
    body: item.body ?? "",
    title_de: item.title_de ?? "",
    body_de: item.body_de ?? "",
    notes: item.notes ?? "",
  };
}

function Thumb({ asset, className }: { asset: ContentAsset; className?: string }) {
  return (
    <AssetThumb
      asset={asset}
      className={className}
      controls={false}
      altFallback="Library image without a description"
    />
  );
}

export default function ComposePage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();

  // The id lives in the URL, so an open draft is a link and the back button
  // works out of it.
  const editingId = params.get("id");
  const [saveState, setSaveState] = useState<SaveState>("idle");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [kind, setKind] = useState<ContentKind>("social");
  const [channels, setChannels] = useState<ContentChannel[]>([]);
  const [scheduledLocal, setScheduledLocal] = useState("");
  const [assetIds, setAssetIds] = useState<number[]>([]);
  const [pendingFile, setPendingFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [libraryOpen, setLibraryOpen] = useState(false);
  /** The tag panel has a second mode rather than a second screen: the place you
   *  notice a missing tag is the place you are writing, and a settings page two
   *  clicks away is a page nobody visits at the moment it would help. */
  const [manageTags, setManageTags] = useState(false);
  const [newTag, setNewTag] = useState("");
  /** Files uploaded in THIS sitting.
   *
   *  ⚠️ Found in the browser, not by a test, and the failure was quiet: the
   *  thumbnails are looked up from the draft's own assets and from the library
   *  listing, and a file uploaded a second ago is in NEITHER — the draft query
   *  is stale until the next save and the library may never have been opened.
   *  So the upload succeeded, the id went into `assetIds`, the "no picture"
   *  warning correctly disappeared — and the panel still said "Nothing attached
   *  yet". Everything was right except the one thing the person can see. */
  const [uploaded, setUploaded] = useState<ContentAsset[]>([]);
  /** BLOG-STREAMLINE: the German side, the original language, the notes, and
   *  which language tab is open. `textRef` is the open tab's textarea, so a
   *  picture or a link goes in at the cursor. */
  const [titleDe, setTitleDe] = useState("");
  const [bodyDe, setBodyDe] = useState("");
  const [sourceLang, setSourceLang] = useState<Lang>("en");
  const [activeLang, setActiveLang] = useState<Lang>("en");
  const [notes, setNotes] = useState("");
  const textRef = useRef<HTMLTextAreaElement>(null);
  /** Pictures ticked for "Insert" (blog only). */
  const [picked, setPicked] = useState<number[]>([]);

  const existing = useQuery({
    queryKey: ["content-item", editingId],
    queryFn: async () => {
      const { data } = await api.get<ContentItem>(`/content/items/${editingId}`);
      return data;
    },
    enabled: Boolean(editingId),
  });

  // ⚠️ **Seeded ONCE per draft, and the `seededFor` ref is what makes that
  // true.** The obvious form — this effect with `[existing.data]` — looks like
  // "fill it in when it arrives" and is not: React Query hands back a NEW
  // object identity on every background refetch, so the effect re-runs and
  // throws away whatever is in the form. Measured in the browser: an uploaded
  // picture vanished from the draft between attaching it and pressing Save, and
  // the save then wrote the empty list it had been left holding. Nothing was
  // wrong with the upload or with the route.
  const seededFor = useRef<string | null>(null);
  useEffect(() => {
    const item = existing.data;
    if (!item) return;
    if (seededFor.current === String(item.id)) return;
    seededFor.current = String(item.id);
    setTitle(item.title ?? "");
    setBody(item.body);
    setKind(item.kind);
    setChannels(item.planned_channels);
    setScheduledLocal(apiToBusinessLocal(item.scheduled_at));
    setAssetIds(item.assets.map((a) => a.id));
    setTitleDe(item.title_de ?? "");
    setBodyDe(item.body_de ?? "");
    setSourceLang(item.source_lang ?? "en");
    setActiveLang(item.source_lang ?? "en");
    setNotes(item.notes ?? "");
    seen.current = serverTexts(item);
  }, [existing.data]);

  // BLOG-STREAMLINE run-through: take server-side changes (Translate, Add
  // ideas) into the fields nobody has typed in since. `lib/serverSync.ts`
  // holds the rule and the finding behind it.
  const seen = useRef<ServerTexts | null>(null);
  const form = useRef<ServerTexts>({ title: "", body: "", title_de: "", body_de: "", notes: "" });
  form.current = { title, body, title_de: titleDe, body_de: bodyDe, notes };
  useEffect(() => {
    const item = existing.data;
    if (!item || seededFor.current !== String(item.id) || !seen.current) return;
    const { next, seen: nowSeen } = followServer(form.current, seen.current, serverTexts(item));
    seen.current = nowSeen;
    if (next.title !== undefined) setTitle(next.title);
    if (next.body !== undefined) setBody(next.body);
    if (next.title_de !== undefined) setTitleDe(next.title_de);
    if (next.body_de !== undefined) setBodyDe(next.body_de);
    if (next.notes !== undefined) setNotes(next.notes);
    if (item.source_lang) setSourceLang(item.source_lang);
  }, [existing.data]);

  const library = useQuery({
    queryKey: ["content-assets", "picker"],
    queryFn: async () => {
      const { data } = await api.get<ContentAssetList>("/content/assets?limit=200");
      return data;
    },
    enabled: libraryOpen,
  });

  // The attached files, in the order they will be posted in. Kept as ids in
  // state and looked up for display, so re-ordering is a list operation rather
  // than an object shuffle.
  const attached = useMemo(() => {
    const known = new Map<number, ContentAsset>();
    for (const asset of existing.data?.assets ?? []) known.set(asset.id, asset);
    for (const asset of library.data?.assets ?? []) known.set(asset.id, asset);
    for (const asset of uploaded) known.set(asset.id, asset);
    return assetIds.map((id) => known.get(id)).filter((a): a is ContentAsset => Boolean(a));
  }, [assetIds, existing.data, library.data, uploaded]);

  const tagList = useQuery({
    queryKey: ["content-tags"],
    queryFn: async () => {
      const { data } = await api.get<ContentTagList>("/content/tags");
      return data;
    },
  });

  /** ⚠️ **Pictures and videos counted apart, not as attachments.** A post is
   *  pictures OR one video (SOCIAL-VIDEO-1): with a video the bot posts the
   *  first video and leaves the pictures behind. One "attachments" number
   *  could not say that. */
  const imageCount = attached.filter((a) => a.kind === "image").length;
  const videoCount = attached.filter((a) => a.kind === "video").length;

  /** Everything the chosen channels will not accept, in one list.
   *
   *  ONE place, deliberately: this replaced a single "no picture" line, and the
   *  alternative — a second warning panel for the new rules — is how a screen
   *  ends up with two half-truths in different colours. Nothing here disables
   *  Save (the operator’s scope-sync answer: warn, do not block). */
  const warnings = channelWarnings(channels, imageCount, body, videoCount);

  /** Whether the form differs from what is stored (BLOG-3).
   *
   *  ⚠️ **The WordPress push sends the SAVED body**, not the field — the route
   *  reads the row. Without this the obvious sequence "polish the text, press
   *  Send" would put yesterday's article on the site and report success, which
   *  is the worst shape a bug can take: a true-sounding confirmation of the
   *  wrong thing. The panel says "save first" rather than silently saving,
   *  because an implicit save is a second way to lose the material in the field.
   */
  const dirty = useMemo(() => {
    const saved = existing.data;
    if (!saved) return false;
    return (
      saved.body !== body ||
      (saved.title ?? "") !== title ||
      (saved.title_de ?? "") !== titleDe ||
      (saved.body_de ?? "") !== bodyDe ||
      (saved.notes ?? "") !== notes ||
      saved.assets.length !== assetIds.length ||
      saved.assets.some((asset, index) => asset.id !== assetIds[index])
    );
  }, [existing.data, body, title, titleDe, bodyDe, notes, assetIds]);

  /** Which of the approved tags are already in the text, so a chip can say so
   *  and a second click on it can do nothing. */
  const usedInText = useMemo(() => tagsInText(body), [body]);

  /** The curated tags in their groups, in the order the table gives them. */
  const tagGroups = useMemo(() => {
    const groups: { label: string; tags: ContentTagList["tags"] }[] = [];
    for (const tag of tagList.data?.tags ?? []) {
      const label = tag.group_label || "Other";
      const last = groups[groups.length - 1];
      if (last && last.label === label) last.tags.push(tag);
      else groups.push({ label, tags: [tag] });
    }
    return groups;
  }, [tagList.data]);

  /** Tags the catalogue shows were used but that are on no list.
   *
   *  ⚠️ This is the half that is worth the query. `#MapofAfrica` went out on
   *  2026-08-22, is on no approved list, and would have been stripped on the
   *  bot's own path. Showing the curated list alone would present a tidy
   *  fiction; showing the difference is the actual state of things. */
  const usedOffList = (tagList.data?.used ?? []).filter((u) => !u.curated);

  function payload() {
    const base = {
      kind,
      title: title.trim() ? title.trim() : null,
      body,
      channels,
      asset_ids: assetIds,
      scheduled_at: scheduledLocal ? businessLocalToApi(scheduledLocal) : null,
    };
    if (kind === "blog") {
      return { ...base, title_de: titleDe.trim() || null, body_de: bodyDe, notes, source_lang: sourceLang };
    }
    // An interview article has the two language sides too (its German side
    // lived in the website panel until BLOG-STREAMLINE), but no notes.
    if (kind === "interview") return { ...base, title_de: titleDe.trim() || null, body_de: bodyDe };
    if (kind === "newsletter") return { ...base, notes };
    return base;
  }

  const save = useMutation({
    mutationFn: async () => {
      if (editingId) {
        const { data } = await api.patch<ContentItem>(
          `/content/items/${editingId}`,
          payload(),
        );
        return data;
      }
      const { data } = await api.post<ContentItem>("/content/items", payload());
      return data;
    },
    onSuccess: (item) => {
      queryClient.invalidateQueries({ queryKey: ["content-items"] });
      queryClient.invalidateQueries({ queryKey: ["content-item"] });
      // ⚠️ **The galleries depend on the SAVED picture list** (BLOG-3): a
      // gallery is the source's pictures intersected with the article's, so
      // removing a picture and saving changes what each gallery holds. Without
      // this the panel would keep promising a photograph that is no longer
      // attached — and the push, which re-derives server-side, would disagree
      // with the screen. That disagreement is the one thing this panel exists
      // to prevent.
      queryClient.invalidateQueries({ queryKey: ["content-galleries"] });
      // INTERVIEW-1: the quote check runs on the SAVED text, so a save is
      // exactly when its verdict changes (found in the browser: a removed
      // off-the-record quote kept blocking until the page was reloaded).
      queryClient.invalidateQueries({ queryKey: ["content-interview"] });
      queryClient.invalidateQueries({ queryKey: ["content-website"] });
      queryClient.setQueryData(["content-item", String(item.id)], item);
      if (item.notice) {
        // The server moved the text to the other language tab (German typed
        // into English, BLOG-STREAMLINE). Show what it did, where it did it.
        setTitle(item.title ?? "");
        setBody(item.body);
        setTitleDe(item.title_de ?? "");
        setBodyDe(item.body_de);
        setSourceLang(item.source_lang);
        setActiveLang(item.source_lang);
        toast(item.notice, "success");
      } else {
        setSourceLang(item.source_lang ?? "en");
        toast(editingId ? "Draft saved." : "Draft created.", "success");
      }
      if (!editingId) {
        // The seeding effect must not overwrite the form with the response
        // it was just created from.
        seededFor.current = String(item.id);
        // Stay on the draft that was just created rather than returning to the
        // list: the next thing anyone does is keep writing.
        const next = new URLSearchParams(params);
        next.set("id", String(item.id));
        setParams(next, { replace: true });
      }
    },
    onError: (error: unknown) => {
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response
        ?.data?.detail;
      toast(
        typeof detail === "string" ? detail : "The draft could not be saved.",
        "error",
      );
    },
    onSettled: () => setSaveState("idle"),
  });

  /** Save the form if it differs from the stored entry (or there is none
   *  yet), then hand back the stored entry (BLOG-STREAMLINE).
   *
   *  Every server action on an article (Write, Rewrite, Add ideas,
   *  Translate, Open pull request) reads the SAVED row. Until now each
   *  refused with "save first"; a person following the order of the work
   *  hit that wall at every step. Now the action saves on the way. */
  async function ensureSaved(): Promise<ContentItem | null> {
    if (locked) return existing.data ?? null;
    if (editingId && existing.data && !dirty) return existing.data;
    setSaveState("saving");
    try {
      return await save.mutateAsync();
    } catch {
      return null;
    }
  }

  /** "Translate from …" in the empty language tab: the website panel's
   *  translate, reached where the empty field is. The result arrives through
   *  the refetch and `followServer` (the tab is untouched, so it fills). */
  const translateTab = useMutation({
    mutationFn: async () => {
      const saved = await ensureSaved();
      if (!saved) throw new Error("not saved");
      await api.post(`/content/items/${saved.id}/website/translate`, { overwrite: false });
      return saved.id;
    },
    onSuccess: (id) => {
      queryClient.invalidateQueries({ queryKey: ["content-item", String(id)] });
      queryClient.invalidateQueries({ queryKey: ["content-website"] });
      toast("Translated, together with both excerpts. Read it before you publish.", "success");
    },
    onError: (error: unknown) => {
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "The translation failed.", "error");
    },
  });

  /** Put a block marker (a picture, a grid) at the cursor of the open tab. */
  function insertIntoText(block: string) {
    const lang: Lang = kind === "blog" ? activeLang : "en";
    const current = lang === "de" ? bodyDe : body;
    const el = textRef.current;
    const pos = el ? el.selectionStart : current.length;
    const out = insertBlock(current, pos, block);
    if (lang === "de") setBodyDe(out.text);
    else setBody(out.text);
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(out.cursor, out.cursor);
    });
  }

  const unschedule = useMutation({
    mutationFn: async () => {
      const { data } = await api.post<ContentItem>(
        `/content/items/${editingId}/unschedule`,
      );
      return data;
    },
    onSuccess: (item) => {
      setScheduledLocal("");
      setChannels(item.planned_channels);
      queryClient.invalidateQueries({ queryKey: ["content-items"] });
      queryClient.invalidateQueries({ queryKey: ["content-item"] });
      toast("Scheduling withdrawn.", "success");
    },
    onError: () => toast("The scheduling could not be withdrawn.", "error"),
  });

  const remove = useMutation({
    mutationFn: async () => {
      await api.delete(`/content/items/${editingId}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["content-items"] });
      toast("Draft deleted.", "success");
      navigate("/marketing/content?view=drafts");
    },
    onError: () => toast("The draft could not be deleted.", "error"),
  });

  const addTag = useMutation({
    mutationFn: async (tag: string) => {
      await api.post("/content/tags", { tag, group_label: "" });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["content-tags"] });
      setNewTag("");
      toast("Added to the approved list.", "success");
    },
    onError: (error: unknown) => {
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response
        ?.data?.detail;
      // The server's own sentence where there is one: "'garden route' would not
      // post as one tag" tells somebody what to do, "Failed" does not. A 422
      // from Pydantic arrives as a list of objects, so only a plain string is
      // shown verbatim.
      toast(
        typeof detail === "string" ? detail : "That tag could not be added.",
        "error",
      );
    },
  });

  const removeTag = useMutation({
    mutationFn: async (id: number) => {
      await api.delete(`/content/tags/${id}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["content-tags"] });
      toast("Taken off the approved list.", "success");
    },
    onError: () => toast("That tag could not be removed.", "error"),
  });

  async function upload() {
    if (!pendingFile) return;
    setUploading(true);
    try {
      const form = new FormData();
      form.append("file", pendingFile);
      // The draft's company, not the active one (BLOG-STREAMLINE).
      if (editingId) form.append("for_item_id", editingId);
      const { data } = await api.post<ContentAsset>("/content/assets", form);
      // The object first, then the id — the panel renders from the object, and
      // an id whose object nobody holds shows as nothing at all.
      setUploaded((current) =>
        current.some((a) => a.id === data.id) ? current : [...current, data],
      );
      setAssetIds((current) =>
        current.includes(data.id) ? current : [...current, data.id],
      );
      queryClient.invalidateQueries({ queryKey: ["content-assets"] });
      setPendingFile(null);
      toast("Added to the draft.", "success");
    } catch (error: unknown) {
      const detail = (error as { response?: { data?: { detail?: unknown } } })?.response
        ?.data?.detail;
      // The server's reason verbatim where there is one: "image is 22 MB, cap is
      // 15 MB" tells somebody what to do, "Upload failed" does not.
      toast(typeof detail === "string" ? detail : "The upload failed.", "error");
    } finally {
      setUploading(false);
    }
  }

  function toggleChannel(channel: ContentChannel) {
    setChannels((current) =>
      current.includes(channel)
        ? current.filter((c) => c !== channel)
        : [...current, channel],
    );
  }

  function move(index: number, by: number) {
    setAssetIds((current) => {
      const next = [...current];
      const target = index + by;
      if (target < 0 || target >= next.length) return current;
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  }

  /** Make one picture the cover, which is position 0 (BLOG-3).
   *
   *  ⚠️ **A splice and deliberately not `move(index, -index)`.** That would
   *  SWAP, dropping the old cover into the middle of the list — and since a
   *  gallery renders its pictures in the article's own order, the swap would
   *  silently reorder a section somebody else composed. Lifting the chosen one
   *  out and putting it in front leaves every other picture in its relative
   *  place, which is what "make this the cover" means to a reader.
   */
  function makeCover(index: number) {
    setAssetIds((current) => {
      if (index <= 0 || index >= current.length) return current;
      const next = [...current];
      const [chosen] = next.splice(index, 1);
      return [chosen, ...next];
    });
  }

  if (editingId && existing.isLoading) {
    return <PageState title="Marketing" state="loading" />;
  }
  if (editingId && existing.isError) {
    return (
      <PageState
        title="Marketing"
        state="error"
        message="That draft could not be loaded."
        action={
          <Button onClick={() => navigate("/marketing/content?view=drafts")}>
            Back to drafts
          </Button>
        }
      />
    );
  }

  /** Whether this row is collected MATERIAL rather than something composed.
   *
   *  The STORED kind, not the one in the selector: the backend evaluates its
   *  guards against the row as it is on disk, before any `kind` in the same
   *  PATCH is applied. */
  const material = existing.data?.kind === "idea";

  /** ⚠️ **`kind === "idea"` is an exception with a measured reason** (BLOG-1).
   *  The lock exists because the importer would overwrite an edit on its next
   *  run — and for material it would not: `content_import._write` handles ideas
   *  in a branch that is insert-only and has never rewritten an existing row.
   *  Without this clause the composer tells somebody the importer owns a tile
   *  the API will happily let them save, which is the worst of both. */
  /** Anything that is no longer a draft: a round that has been out, and since
   *  BLOG-1 material that has been used or discarded.
   *
   *  ⚠️ **The backend has refused these since SO-2 Teil C and this screen never
   *  said so** — `_assert_still_a_draft` answers 409 for a `published`,
   *  `partial` or `failed` entry, while the composer went on offering an
   *  enabled Save. That was already reachable before this session (open a sent
   *  round from the catalogue); BLOG-1 adds a second door to it, because "Open
   *  what it went into" on a merged duplicate lands on material that is itself
   *  `used`. One condition covers both. */
  const settled = Boolean(existing.data && existing.data.status !== "draft");

  /** ⚠️ **`kind === "idea"` is an exception with a measured reason** (BLOG-1).
   *  The importer lock exists because the next collection run would overwrite
   *  an edit — and for material it would not: `content_import._write` handles
   *  ideas in a branch that is insert-only and has never rewritten an existing
   *  row. Without this clause the composer tells somebody the importer owns a
   *  tile the API will happily let them save, which is the worst of both. */
  const locked = Boolean(
    existing.data && ((!WRITABLE_SOURCES.includes(existing.data.source) && !material) || settled),
  );
  /** BLOG-STREAMLINE: long form has notes; a blog has two language tabs. */
  const usesNotes = kind === "blog" || kind === "newsletter";
  const placedInText = placedPictureIds(sourceLang === "de" ? bodyDe : body);

  return (
    <div className="space-y-4">
      <PageHeader
        title="Marketing"
        scope={<ActiveCompanySwitcher />}
        subtitle={editingId ? "Edit draft" : "New draft"}
        actions={
          <Button
            variant="primary"
            onClick={() => {
              setSaveState("saving");
              save.mutate();
            }}
            disabled={saveState === "saving" || locked}
          >
            {saveState === "saving" ? "Saving…" : "Save draft"}
          </Button>
        }
      />
      <MarketingNav />

      {locked && (
        <Card>
          <CardBody>
            {/* Three reasons, three sentences. A single "this cannot be
                edited" would be true and useless: what a reader needs is which
                of the three states they are looking at, because the way
                forward differs in each. */}
            <p className="text-sm text-gray-500">
              {settled && material
                ? existing.data?.status === "discarded"
                  ? "This material was discarded. Put it back from the Inbox to work on it again."
                  : "This material has been used in another entry, so it is kept as it was."
                : settled
                  ? "This entry has already gone out, so it is part of the record. Write a new entry for another round."
                  : "This entry was collected from a channel, so the importer owns it. Changes here would be overwritten on the next collection run."}
            </p>
          </CardBody>
        </Card>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 space-y-4">
          <Field label="Type" htmlFor="compose-kind" className="w-40">
            <Select
              id="compose-kind"
              value={kind}
              onChange={(e) => setKind(e.target.value as ContentKind)}
              disabled={locked || kind === "interview"}
            >
              {/* An interview article never changes type: its quotes and
                  the interviewee's approval belong to it. */}
              {kind === "interview" ? (
                <option value="interview">Interview</option>
              ) : (
                <>
                  <option value="social">Social</option>
                  <option value="blog">Blog</option>
                  <option value="newsletter">Newsletter</option>
                  <option value="idea">Material</option>
                </>
              )}
            </Select>
          </Field>
          {/* BLOG-STREAMLINE: the notes come FIRST for long form, because the
              work starts there: ideas and anecdotes in, Write, then the text. */}
          {usesNotes && !locked && (
            <ArticleDraftPanel
              item={existing.data ?? null}
              notes={notes}
              onNotes={setNotes}
              articleText={kind === "blog" && sourceLang === "de" ? bodyDe : body}
              onWritten={(text, language) => {
                if (kind === "blog" && language === "de") {
                  setBodyDe(text);
                  setActiveLang("de");
                } else {
                  setBody(text);
                  if (kind === "blog") setActiveLang("en");
                }
              }}
              ensureSaved={ensureSaved}
              noun={kind === "newsletter" ? "newsletter" : "article"}
              locked={locked}
            />
          )}
          <Card>
            <CardBody className="space-y-4">
              {kind === "blog" || kind === "interview" ? (
                <ArticleTextEditor
                  active={activeLang}
                  onActive={setActiveLang}
                  sourceLang={sourceLang}
                  titles={{ en: title, de: titleDe }}
                  bodies={{ en: body, de: bodyDe }}
                  onTitle={(lang, value) => (lang === "de" ? setTitleDe(value) : setTitle(value))}
                  onBody={(lang, value) => {
                    if (lang === "de") setBodyDe(value);
                    else setBody(value);
                    // The first side written is the original (the server
                    // agrees on save; this keeps the badge right meanwhile).
                    const other = lang === "de" ? body : bodyDe;
                    if (!other.trim() && value.trim()) setSourceLang(lang);
                  }}
                  textRef={textRef}
                  locked={locked}
                  onTranslate={() => translateTab.mutate()}
                  translating={translateTab.isPending}
                />
              ) : (
                <>
                  <Field
                    label="Title"
                    htmlFor="compose-title"
                    hint={
                      kind === "newsletter"
                        ? "This becomes the subject line of the campaign."
                        : "A social round usually has none."
                    }
                  >
                    <Input
                      id="compose-title"
                      value={title}
                      onChange={(e) => setTitle(e.target.value)}
                      placeholder="Optional"
                      disabled={locked}
                    />
                  </Field>

                  <Field label="Text" htmlFor="compose-body">
                    <Textarea
                      id="compose-body"
                      ref={textRef}
                      value={body}
                      onChange={(e) => setBody(e.target.value)}
                      rows={12}
                      placeholder="Write the post here."
                      disabled={locked}
                    />
                  </Field>
                </>
              )}

              {/* ⚠️ **Beside the text, not on a settings page** (the operator: "ev.
                  auf der seite vom text-editor? einfach anklickbar?"). A click
                  APPENDS and never rewrites: `lib/hashtags.ts` holds the rule
                  and says why. A tag typed by hand that is on no list stays
                  exactly as typed — the composer does not correct behind the
                  author's back, which is why `#MapofAfrica` went out on
                  2026-08-22 and why that was a decision rather than a slip. */}
              {!locked && kind !== "interview" && kind !== "blog" && (
                <div className="space-y-3 border-t border-border pt-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <Eyebrow>Hashtags</Eyebrow>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => setManageTags((open) => !open)}
                    >
                      {manageTags ? "Done" : "Manage list"}
                    </Button>
                  </div>

                  {tagList.isLoading ? (
                    <p className="text-sm text-gray-500">Loading the tags…</p>
                  ) : tagList.isError ? (
                    <p className="text-sm text-gray-500">
                      The tag list could not be loaded. Typing them by hand works
                      exactly the same.
                    </p>
                  ) : (
                    <>
                      {tagGroups.length === 0 && (
                        <p className="text-sm text-gray-400">
                          No approved tags yet. Add the ones this company uses.
                        </p>
                      )}
                      {tagGroups.map((group) => (
                        <div key={group.label} className="space-y-1.5">
                          <p className="text-xs text-gray-400">{group.label}</p>
                          <div className="flex flex-wrap gap-1.5">
                            {group.tags.map((tag) => {
                              const inText = usedInText.has(tag.tag.toLowerCase());
                              return (
                                <span key={tag.id} className="inline-flex items-center">
                                  <button
                                    type="button"
                                    // Pressed = already in the text. A second
                                    // click is a no-op rather than a duplicate,
                                    // and saying so beats letting somebody
                                    // click twice and wonder.
                                    aria-pressed={inText}
                                    title={
                                      inText
                                        ? "Already in the text"
                                        : "Add to the end of the text"
                                    }
                                    onClick={() => setBody((t) => appendTag(t, tag.tag))}
                                    // ⚠️ `TOUCH_TARGET` for the reason
                                    // `ChannelBadge` carries it: measured at
                                    // 375px, a badge-in-a-button is a 25px pill
                                    // and a thumb needs 44. It only applies
                                    // below `md`, so the desktop row keeps its
                                    // own height. Twenty-six of these is the
                                    // densest tap area in the module.
                                    className={cx(
                                      TOUCH_TARGET,
                                      "inline-flex items-center rounded focus:outline-none focus:ring-2 focus:ring-accent-500",
                                    )}
                                  >
                                    <Badge tone={inText ? "accent" : "neutral"}>
                                      #{tag.tag}
                                    </Badge>
                                  </button>
                                  {manageTags && (
                                    <button
                                      type="button"
                                      aria-label={`Remove #${tag.tag} from the approved list`}
                                      onClick={() => removeTag.mutate(tag.id)}
                                      disabled={removeTag.isPending}
                                      className={cx("ml-0.5 rounded px-1 text-xs text-gray-400 hover:text-red-700 focus:outline-none focus:ring-2 focus:ring-accent-500", TOUCH_HIT)}
                                    >
                                      <Icon name="close" inline />
                                    </button>
                                  )}
                                </span>
                              );
                            })}
                          </div>
                        </div>
                      ))}

                      {/* The measured half. Only the OFF-LIST ones: repeating
                          the approved tags here with a count would double every
                          chip on the screen for no new information. */}
                      {usedOffList.length > 0 && (
                        <div className="space-y-1.5">
                          <p className="text-xs text-gray-400">
                            Used before, not on the list
                          </p>
                          <div className="flex flex-wrap gap-1.5">
                            {usedOffList.map((used) => {
                              const inText = usedInText.has(used.tag.toLowerCase());
                              return (
                                <button
                                  key={used.tag}
                                  type="button"
                                  aria-pressed={inText}
                                  title={`In ${used.count} ${
                                    used.count === 1 ? "entry" : "entries"
                                  } so far`}
                                  onClick={() => setBody((t) => appendTag(t, used.tag))}
                                  className={cx(
                                    TOUCH_TARGET,
                                    "inline-flex items-center rounded focus:outline-none focus:ring-2 focus:ring-accent-500",
                                  )}
                                >
                                  <Badge tone={inText ? "accent" : "neutral"}>
                                    #{used.tag} · {used.count}
                                  </Badge>
                                </button>
                              );
                            })}
                          </div>
                        </div>
                      )}

                      {manageTags && (
                        <div className="flex flex-wrap items-end gap-2 border-t border-border pt-3">
                          <Field
                            label="Add a tag"
                            htmlFor="compose-new-tag"
                            hint="One word, without the hash."
                            className="w-56"
                          >
                            <Input
                              id="compose-new-tag"
                              value={newTag}
                              onChange={(e) => setNewTag(e.target.value)}
                              placeholder="gardenroute"
                              onKeyDown={(e) => {
                                if (e.key === "Enter" && newTag.trim()) {
                                  e.preventDefault();
                                  addTag.mutate(newTag);
                                }
                              }}
                            />
                          </Field>
                          <Button
                            size="sm"
                            onClick={() => addTag.mutate(newTag)}
                            disabled={!newTag.trim() || addTag.isPending}
                          >
                            Add
                          </Button>
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}
            </CardBody>
          </Card>

          {/* ⚠️ **Blog entries only, and for a SAVED entry the stored kind
              decides it.** The backend answers 409 for anything else, for two
              reasons worth keeping apart: material is not an article yet (the
              way forward is "pull it into an article" from the Inbox), and a
              social round of 280 characters does not want a ghostwriter.
              Reading the selector on a saved entry would offer the button on an
              unsaved change and produce a refusal nobody can see the cause of.

              ⚠️ **On an UNSAVED draft the selector is the only truth there is**,
              and the panel then shows nothing but "save this first". The first
              cut required `existing.data`, which meant the panel never appeared
              before the first save — so its own "Save the draft first" sentence
              was unreachable code. Same shape as the dead guard this session
              found in `_style_anchors`, found the same way: by asking which
              input would actually reach the branch. Nothing can go wrong here,
              because with no id there is no request to get wrong. */}
          {/* BLOG-4: the same two-panel shape for both long-form genres. The
              drafting panel is shared because the work is identical — it is the
              panel BELOW it that differs, and that is exactly the difference
              between the two kinds: one leaves through WordPress, the other
              through a campaign. */}
          {/* INTERVIEW-1: an interview article has its own panel — written
              from the transcript, not from this text field, with the quote
              check, the review and the way out (blog or magazine). */}
          {existing.data?.kind === "interview" && !locked && (
            <InterviewPanel
              item={existing.data}
              body={body}
              dirty={dirty}
              attached={attached}
              onBodyChange={setBody}
            />
          )}
          <Card>
            <CardBody className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm font-medium text-gray-700">Pictures and video</p>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setLibraryOpen((open) => !open)}
                  disabled={locked}
                >
                  {libraryOpen ? "Hide library" : "Choose from library"}
                </Button>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <FilePicker
                  file={pendingFile}
                  onChange={setPendingFile}
                  accept="image/png,image/jpeg,image/webp,image/gif,video/mp4,video/quicktime,video/webm"
                  buttonLabel="Add a file…"
                  emptyLabel="No new file chosen"
                  disabled={locked || uploading}
                />
                {pendingFile && (
                  <Button size="sm" onClick={upload} disabled={uploading}>
                    {uploading ? "Uploading…" : "Upload"}
                  </Button>
                )}
              </div>

              {/* BLOG-STREAMLINE: pictures go INTO the text from here. Tick one
                  and "Insert picture" puts `[image:ID]` at the cursor; tick
                  several and "Insert as gallery" puts one grid `[images:…]`.
                  A picture the text does not place closes the article as a
                  gallery, and the website panel says so before publishing. */}
              {kind === "blog" && !locked && attached.some((a) => a.kind === "image") && (
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={picked.length !== 1}
                    onClick={() => {
                      insertIntoText(imageMarker(picked[0]));
                      setPicked([]);
                    }}
                  >
                    Insert picture
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={picked.length < 2}
                    onClick={() => {
                      insertIntoText(imagesMarker(attached.filter((a) => picked.includes(a.id)).map((a) => a.id)));
                      setPicked([]);
                    }}
                  >
                    Insert as gallery{picked.length > 1 ? ` (${picked.length})` : ""}
                  </Button>
                  <span className="text-xs text-gray-400">
                    {picked.length
                      ? `Goes in at the cursor of the ${activeLang === "de" ? "German" : "English"} text.`
                      : "Tick pictures to put them into the text."}
                  </span>
                </div>
              )}

              {attached.length === 0 ? (
                <p className="text-sm text-gray-400">Nothing attached yet.</p>
              ) : (
                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2">
                  {attached.map((asset, index) => (
                    <div key={asset.id} className="space-y-1">
                      <div className="relative">
                        <Thumb asset={asset} className="w-full h-24" />
                        {kind === "blog" && !locked && asset.kind === "image" && (
                          <label className="absolute right-1 top-1 inline-flex items-center gap-1 rounded bg-bg/80 px-1.5 py-0.5 text-xs text-gray-700">
                            <input
                              type="checkbox"
                              checked={picked.includes(asset.id)}
                              onChange={() =>
                                setPicked((c) =>
                                  c.includes(asset.id) ? c.filter((i) => i !== asset.id) : [...c, asset.id],
                                )
                              }
                              aria-label={`Choose picture ${asset.id} to insert`}
                            />
                            {placedInText.has(asset.id) ? "In text" : "Pick"}
                          </label>
                        )}
                        {index === 0 && (
                          // Position 0 is what the channels show first and what
                          // WordPress takes as the featured image, so it is
                          // worth saying rather than leaving to be discovered.
                          <span className="absolute bottom-1 left-1 rounded bg-bg/80 px-1.5 py-0.5 text-xs text-gray-700">
                            {kind === "blog" ? "Cover" : "Preview"}
                          </span>
                        )}
                      </div>
                      {/* ⚠️ `flex-wrap` because the row spills otherwise, and
                          the audit only saw it once a draft carried SEVEN
                          pictures — the case Block 1 of this session is about.
                          At four columns each tile is ~150px and "← → Remove"
                          needs more, so the Remove button hung 14px outside its
                          own tile. Pre-existing since Teil A; it had never been
                          measured with more than two attachments. */}
                      <div className="flex flex-wrap items-center gap-1">
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={`Move ${asset.alt_text ?? "file"} earlier`}
                          onClick={() => move(index, -1)}
                          disabled={locked || index === 0}
                        >
                          <Icon name="back" inline />
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={`Move ${asset.alt_text ?? "file"} later`}
                          onClick={() => move(index, 1)}
                          disabled={locked || index === attached.length - 1}
                        >
                          <Icon name="next" inline />
                        </Button>
                        {/* ⚠️ **The featured image, and it is a move rather
                            than a new column** (BLOG-3 scope sync). Position 0
                            already WAS the cover — silently, with no way to
                            choose it except dragging a picture to the front.
                            A `featured_asset_id` column would have made two
                            sources of truth that can disagree; this makes the
                            existing one operable. It is safe for the galleries
                            because those resolve from the source material, not
                            from this list's order. */}
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={`Make ${asset.alt_text ?? "this file"} the cover`}
                          onClick={() => makeCover(index)}
                          disabled={locked || index === 0}
                        >
                          Cover
                        </Button>
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={`Remove ${asset.alt_text ?? "file"} from the draft`}
                          onClick={() =>
                            setAssetIds((current) =>
                              current.filter((id) => id !== asset.id),
                            )
                          }
                          disabled={locked}
                        >
                          Remove
                        </Button>
                      </div>
                      {asset.kind === "image" && (
                        <PictureDescription
                          asset={asset}
                          required={kind === "blog"}
                          disabled={locked}
                        />
                      )}
                    </div>
                  ))}
                </div>
              )}

              {libraryOpen && (
                <div className="border-t border-border pt-3">
                  {library.isLoading ? (
                    <p className="text-sm text-gray-500">Loading the library…</p>
                  ) : (library.data?.assets.length ?? 0) === 0 ? (
                    <p className="text-sm text-gray-400">
                      The library is empty. Upload a file above, or collect what
                      already went out.
                    </p>
                  ) : (
                    <ScrollArea max="md">
                      <div className="grid grid-cols-3 sm:grid-cols-4 lg:grid-cols-6 gap-2">
                        {library.data?.assets.map((asset) => {
                          const chosen = assetIds.includes(asset.id);
                          return (
                            <button
                              key={asset.id}
                              type="button"
                              aria-pressed={chosen}
                              onClick={() =>
                                setAssetIds((current) =>
                                  current.includes(asset.id)
                                    ? current.filter((id) => id !== asset.id)
                                    : [...current, asset.id],
                                )
                              }
                              className={cx(
                                "rounded focus:outline-none focus:ring-2 focus:ring-accent-500",
                                chosen && "ring-2 ring-accent-500",
                              )}
                            >
                              <Thumb asset={asset} className="w-full h-16" />
                            </button>
                          );
                        })}
                      </div>
                    </ScrollArea>
                  )}
                </div>
              )}
            </CardBody>
          </Card>

          {/* ⚠️ **Below the pictures**, because the order on the screen is the
              order of the work: notes, text, pictures, then send. The gallery
              mapping resolves against the live ORIGINAL text, not the saved
              row, so a marker moved during the final pass shows as it moves. */}
          {!locked && kind === "newsletter" && (
            <NewsletterPanel item={existing.data ?? null} dirty={dirty} />
          )}
          {!locked && kind === "blog" && (
            <WebsitePanel
              item={existing.data ?? null}
              sourceText={sourceLang === "de" ? bodyDe : body}
              dirty={dirty}
              onInsertMarker={(next) => (sourceLang === "de" ? setBodyDe(next) : setBody(next))}
              ensureSaved={ensureSaved}
            />
          )}
        </div>

        <div className="space-y-4">
          {/* ⚠️ **Material has no channels half, and that mirrors a refusal
              rather than tidying the screen** (BLOG-1). `POST /schedule`
              answers 409 for `kind='idea'`, and the reason is not pedantic: a
              hand-written item of that kind carries `source='manual',
              status='draft'`, which is exactly the pair the bot fetches — so
              raw material would have gone out as a composed round. Showing the
              controls anyway would mean offering a button whose only possible
              outcome is an error toast. */}
          {kind === "interview" ? (
            /* INTERVIEW-1: no channels and no plan time — the API refuses both
               (409). It leaves through its own panel once approved. */
            <Card>
              <CardBody className="space-y-2">
                <p className="text-sm font-medium text-gray-700">An interview article</p>
                <p className="text-sm text-gray-500">
                  It is not scheduled to social channels. It goes to the blog or the magazine from the interview panel,
                  once the interviewee has approved it.
                </p>
              </CardBody>
            </Card>
          ) : material ? (
            <Card>
              <CardBody className="space-y-2">
                <p className="text-sm font-medium text-gray-700">
                  This is collected material
                </p>
                <p className="text-sm text-gray-500">
                  Material is not posted from here. Edit what it says, then pull
                  it into an article from the Inbox. That makes a draft with
                  channels and a time of its own.
                </p>
                <Link to="/marketing/content?view=inbox">
                  <Button variant="secondary" size="sm">
                    Back to the Inbox
                  </Button>
                </Link>
              </CardBody>
            </Card>
          ) : (
            <>
          <Card>
            <CardBody className="space-y-3">
              <p className="text-sm font-medium text-gray-700">Channels</p>
              <div className="flex flex-wrap gap-2">
                {ALL_CHANNELS.map((channel) => {
                  const chosen = channels.includes(channel);
                  return (
                    <button
                      key={channel}
                      type="button"
                      aria-pressed={chosen}
                      onClick={() => toggleChannel(channel)}
                      disabled={locked}
                      className={cx(
                        "rounded focus:outline-none focus:ring-2 focus:ring-accent-500",
                        "disabled:opacity-50",
                      )}
                    >
                      <Badge tone={chosen ? "accent" : "neutral"}>
                        {channelLabel(channel)}
                      </Badge>
                    </button>
                  );
                })}
              </div>

              {/* ⚠️ **The ONE place that says what the chosen channels accept.**
                  Before SO-2 Teil D this was a single line about a missing
                  picture, and everything else was silent: twelve pictures on X
                  meant eight thrown away with only a log line, and 300
                  characters meant the channel came back `failed` five minutes
                  after the person had walked away. Both are cheap to learn
                  here.

                  ⚠️ **Warned, never blocked** (the operator’s scope-sync answer). Save
                  stays enabled in every one of these states — a post that
                  breaks a limit is one somebody may still want to store and fix
                  later, and a composer that refuses to keep what was typed is
                  the draft-loss problem this screen was built to end. */}
              {warnings.map((warning) => (
                <p
                  key={warning.id}
                  className={cx(
                    "text-xs",
                    warning.tone === "danger" ? "text-red-700" : "text-amber-600",
                  )}
                >
                  {warning.text}
                </p>
              ))}
            </CardBody>
          </Card>

          <Card>
            <CardBody className="space-y-3">
              {/* ⚠️ `datetime-local`, where `TaskForm` deliberately uses two
                  separate inputs (FB10 Teil 2b) — so the difference is stated
                  rather than left as drift. The reason recorded there is that
                  the combined control pre-fills the current time and emits more
                  than one change event per pick, "which is how three tasks
                  ended up due at the minute they were created". Neither half
                  bites here: this field has NO default (empty means unscheduled
                  and stays that way), and the handler only assigns state, so a
                  burst of events is last-one-wins rather than a race against a
                  default being applied.

                  ⚠️ What the widget DOES bring is its own rendering: it shows
                  the date in the browser's locale, so a German-language browser
                  paints "20.05.2027". That is the OS control's label and not a
                  string of ours — the same class as the bare file input, which
                  is why `FilePicker` exists — and there is no attribute that
                  changes it. Splitting into date + time would not help, since a
                  `date` input does the same. The mitigation is the line
                  underneath, which states the value in English and names the
                  zone. */}
              <Field
                label={`Send at (${businessTimeLabel()})`}
                htmlFor="compose-when"
                hint="Leave empty to keep it unscheduled."
              >
                <Input
                  id="compose-when"
                  type="datetime-local"
                  value={scheduledLocal}
                  onChange={(e) => setScheduledLocal(e.target.value)}
                  disabled={locked}
                />
              </Field>
              {/* Reads the FIELD, not the saved record: an unsaved time needs
                  the English echo just as much, and it is the only place the
                  chosen moment is stated in a string of ours. */}
              {scheduledLocal && businessLocalToApi(scheduledLocal) && (
                <p className="text-xs text-gray-400">
                  Going out {formatDateTime(businessLocalToApi(scheduledLocal))}{" "}
                  {businessTimeLabel()}.
                </p>
              )}
              {/* ⚠️ This said "Nothing is published from here yet. A scheduled
                  draft waits until the posting step exists." It was true in
                  SO-2 Teil A and became false in Teil C — the posting step
                  exists, and a scheduled draft DOES go out. the operator read it on
                  the live screen and asked, which is the only reason it was
                  caught: no test compares a reassurance to reality.

                  Third instance of the same class in this session, after the
                  API-access intro and the scope badge. The pattern is worth
                  naming: text that promises the system will NOT do something
                  ages badly, because the next session's job is usually to make
                  it do that thing. */}
              <p className="text-xs text-gray-400">
                A scheduled draft is fetched by the Telegram bot within about
                five minutes of its time and posted to the channels above. Once
                a channel is recorded, it is never posted again.
              </p>
              {/* ⚠️ This said "Hashtags are not added for you — type them into
                  the text. The bot's own approved-tag list does not apply to
                  posts written here." It was true when SO-2 Teil C wrote it and
                  went stale ONE session later: there is now an approved list on
                  this very screen, and clicking it does add a tag.

                  Fourth instance of the same class in three sessions, and the
                  first one caused by my own change rather than inherited. What
                  survives is the half that still matters — nothing is rewritten
                  behind the author's back — said as a property rather than as a
                  promise about a feature that does not exist yet. */}
              <p className="text-xs text-gray-400">
                Tags above are added at the end of the text when you click them.
                Nothing is added or removed for you when the post goes out, so
                what is written here is what a reader sees.
              </p>
              {editingId && existing.data?.scheduled_at && (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => unschedule.mutate()}
                  disabled={unschedule.isPending || locked}
                >
                  Withdraw scheduling
                </Button>
              )}
            </CardBody>
          </Card>
            </>
          )}

          {editingId && !locked && !material && (
            <Card>
              <CardBody className="space-y-2">
                <p className="text-sm font-medium text-gray-700">Other actions</p>
                <Button
                  variant="danger"
                  size="sm"
                  onClick={() => remove.mutate()}
                  disabled={remove.isPending}
                >
                  Delete draft
                </Button>
              </CardBody>
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
