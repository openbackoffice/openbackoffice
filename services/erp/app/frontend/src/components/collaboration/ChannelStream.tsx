import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel, ChannelPost, ChannelResource, PostCreated } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import { useToast } from "@/components/Toast";
import Icon from "@/components/Icon";
import { KIND_ICONS } from "@/components/collaboration/kindIcons";
import Markdown from "@/components/Markdown";
import PostImages from "@/components/collaboration/PostImages";
import { entityHref, kbHref, newestCursor, relativeTime } from "@/lib/collaborationFormat";
import { firstUnreadPostId, unreadCountInWindow } from "@/lib/firstUnread";
import { formatDateTime } from "@/lib/datetime";
import { useIsMobile, useIsTouchDevice } from "@/lib/useIsMobile";
import {
  Button, EmptyState, OverflowMenu, REVEAL_ON_HOVER, TOUCH_TARGET, Textarea, cx,
} from "@/components/ui";

// The middle column: the post stream, its composer, and the assistant (22-B).
//
// Polling rather than websockets (D136, the operator: "ein verzögertes Polling neuer
// Nachrichten reicht"). Three properties of `?since=` decide how this component
// is written, and getting any of them wrong looks like it works:
//
//   1. the cursor is a string the SERVER produced, handed straight back — a
//      browser clock is not the database clock;
//   2. the response carries posts EDITED after the cursor as well as created,
//      so a merge has to replace by id, not append;
//   3. a deleted post arrives as a TOMBSTONE (`deleted: true`, `body_md: null`)
//      instead of vanishing. A poller that ignored it would keep the removed
//      text on screen forever — deletion is the one change a stream cannot
//      learn about by omission.

const POLL_INTERVAL_MS = 20_000;

/** Stable identity for "this post has no images", so a post without a
 *  screenshot does not get a fresh array every render and re-mount its row. */
const EMPTY_IMAGES: never[] = [];

/** The "New" line above the first message that was unread when the channel was
 *  opened (Session RS, B.4).
 *
 *  It STAYS where it was put. `markRead` runs on open and again after every
 *  poll, so by the time anybody reads it the channel is long since marked read
 *  — a line that tracked the live state would vanish before it had been seen,
 *  which is precisely the old behaviour ("gelesen, bevor es zu sehen war").
 *  It disappears only with its own post: if that post is purged, the divider
 *  goes with it rather than wandering to the next one. */
function NewDivider() {
  return (
    <div data-new-divider className="flex items-center gap-2 py-0.5" role="separator">
      <span className="text-xs font-medium text-accent-700 whitespace-nowrap">New</span>
      <span className="flex-1 h-px bg-accent-500/40" />
    </div>
  );
}

/** Where a pinned reference takes you, or null when it has no destination.
 *
 *  `kb_branch` is deliberately null: there is no route for a KB BRANCH in this
 *  app — `ResourceLink` drops it into its fallback span and `kbHref` wants a
 *  file path, not a folder. Inventing one would be a second assignment, so the
 *  chip renders as a plain label. `note` is null too, but for the opposite
 *  reason: its content is right here, and it unfolds in place. */
function refHref(resource: ChannelResource): string | null {
  switch (resource.kind) {
    case "entity":
    case "mail":
      return resource.entity_id !== null
        ? entityHref(resource.entity_type ?? "", resource.entity_id)
        : null;
    case "link":
      return resource.ref || null;
    case "kb":
      return resource.ref ? kbHref(resource.ref) : null;
    default:
      return null;
  }
}

/** The references somebody pinned TO THIS POST (Session RS, B.1).
 *
 *  The data has been written since 22-A — `AddResourceModal` sends `post_id`
 *  and `_resource_out` returns it — and the stream threw it away one line into
 *  `imagesByPost`. This is the delivery, not a new feature.
 *
 *  Everything with a destination opens in a NEW TAB, internal routes included:
 *  a pinned booking is something you look at while reading the thread, and
 *  replacing the thread with it loses your place. The panel's in-place KB
 *  preview is deliberately NOT wired through — `ChannelStream` does not receive
 *  `onPreviewKb`, and a second gesture in the same spot would just compete with
 *  the chip. */
function PostRefs({ refs, channelId, writable, onDetached }: {
  refs: ChannelResource[];
  channelId: number;
  writable: boolean;
  onDetached: (id: number) => void;
}) {
  const toast = useToast();
  const [open, setOpen] = useState<number | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  if (refs.length === 0) return null;

  /** The ONLY way to undo an attachment since the panel stopped listing them
   *  (Durchspiel 2026-08-15). Without it, attaching the wrong thing would be
   *  permanent — the panel used to be the delete affordance, and taking that
   *  away without replacing it here would have traded one bug for a worse one. */
  async function detach(resource: ChannelResource) {
    if (!window.confirm(`Remove "${resource.label}" from this message?`)) return;
    setBusy(resource.id);
    try {
      await api.delete(`/channels/${channelId}/resources/${resource.id}`);
      onDetached(resource.id);
    } catch {
      toast("That could not be removed.", "error");
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="mt-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {refs.map((r) => {
          const href = refHref(r);
          const inner = (
            <>
              <Icon name={KIND_ICONS[r.kind] ?? "paperclip"} />
              <span className="truncate">{r.label}</span>
            </>
          );
          const detachButton = writable ? (
            <button
              type="button"
              onClick={() => detach(r)}
              disabled={busy === r.id}
              title={`Remove ${r.label} from this message`}
              aria-label={`Remove ${r.label} from this message`}
              className={cx(
                "ml-0.5 -mr-1 px-1 inline-flex items-center justify-center text-gray-400 hover:text-red-500 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded-full",
                TOUCH_TARGET,
              )}
            >
              <Icon name="close" inline />
            </button>
          ) : null;
          // The pill is a WRAPPER, and the target sits inside it: the detach
          // button is a <button>, and a button may not nest inside the <a> or
          // the <button> the chip would otherwise be.
          //
          // `TOUCH_TARGET` because a chip is a tap target: at `py-0.5` these
          // measured 27px, and a row of them a few pixels apart is the
          // "opened the wrong reference" geometry. It relaxes above md, so the
          // desktop row stays compact.
          // The floor sits on the INTERACTIVE element, not only on the pill
          // around it: once the chip became a wrapper, the link inside and the
          // × beside it are what a finger has to hit, and the audit measured
          // them separately at 375 (found while re-running it after the
          // restructure). `min-w` is deliberately not applied to the link — it
          // is as wide as its label anyway — but the × needs both.
          const target = cx(
            "inline-flex items-center gap-1.5 min-w-0 rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
            "min-h-[44px] md:min-h-0",
          );
          return (
            <span
              key={r.id}
              className={cx(
                "inline-flex items-center gap-1 max-w-full rounded-full border border-border bg-card-raised px-2 py-0.5 text-xs",
                TOUCH_TARGET,
                "max-md:px-3",
              )}
            >
              {href ? (
                <a
                  href={href}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={`${r.label} (opens in a new tab)`}
                  className={cx(target, "text-accent-600 hover:text-accent-900 transition-colors")}
                >
                  {inner}
                </a>
              ) : r.kind === "note" ? (
                <button
                  type="button"
                  onClick={() => setOpen((c) => (c === r.id ? null : r.id))}
                  aria-expanded={open === r.id}
                  title={open === r.id ? "Hide the note" : "Show the note"}
                  className={cx(target, "text-gray-500 hover:text-gray-800 transition-colors")}
                >
                  {inner}
                </button>
              ) : (
                <span className={cx(target, "text-gray-500")} title={r.label}>
                  {inner}
                </span>
              )}
              {detachButton}
            </span>
          );
        })}
      </div>
      {open !== null && (
        <div className="mt-1.5 rounded-lg border border-border bg-card-raised px-3 py-2">
          <Markdown>{refs.find((r) => r.id === open)?.body ?? ""}</Markdown>
        </div>
      )}
    </div>
  );
}

/** Merge a poll's rows into the stream: replace what we already have by id,
 *  append what is new, keep the whole thing in creation order. */
function mergePosts(current: ChannelPost[], incoming: ChannelPost[]): ChannelPost[] {
  if (incoming.length === 0) return current;
  const byId = new Map(current.map((p) => [p.id, p]));
  for (const post of incoming) byId.set(post.id, post);
  return [...byId.values()].sort((a, b) =>
    a.created_at === b.created_at ? a.id - b.id : a.created_at < b.created_at ? -1 : 1,
  );
}

/** Threading is one level (D-scope 22-B). The API would accept a reply to a
 *  reply, so a post whose parent is itself a reply is folded up to the root
 *  rather than dropped — an orphan is invisible, and invisible is worse than
 *  slightly misplaced. */
function threadPosts(posts: ChannelPost[]): { root: ChannelPost; replies: ChannelPost[] }[] {
  const byId = new Map(posts.map((p) => [p.id, p]));
  const rootOf = (post: ChannelPost): number => {
    let current = post;
    const seen = new Set<number>([current.id]);
    while (current.parent_id !== null) {
      const parent = byId.get(current.parent_id);
      // A parent outside this page of the stream: treat the post as a root, so
      // it still renders while the older half is not loaded.
      if (!parent || seen.has(parent.id)) break;
      seen.add(parent.id);
      current = parent;
    }
    return current.id;
  };
  const threads = new Map<number, { root: ChannelPost; replies: ChannelPost[] }>();
  for (const post of posts) {
    if (post.parent_id === null) threads.set(post.id, { root: post, replies: [] });
  }
  for (const post of posts) {
    if (post.parent_id === null) continue;
    const rootId = rootOf(post);
    const thread = threads.get(rootId);
    if (thread) thread.replies.push(post);
    else threads.set(post.id, { root: post, replies: [] });
  }
  return [...threads.values()].sort((a, b) =>
    a.root.created_at === b.root.created_at
      ? a.root.id - b.root.id
      : a.root.created_at < b.root.created_at
        ? -1
        : 1,
  );
}

function PostBody({ post }: { post: ChannelPost }) {
  if (post.deleted) {
    return <p className="text-sm text-gray-400 italic">This message was deleted.</p>;
  }
  return (
    <div className="text-sm">
      <Markdown>{post.body_md ?? ""}</Markdown>
    </div>
  );
}

function PostItem({
  post,
  isReply,
  canModerate,
  onReply,
  onEdited,
  onDeleted,
  onPurged,
  onPin,
  channelId,
  writable,
  images,
  refs,
  onDetached,
}: {
  post: ChannelPost;
  isReply: boolean;
  canModerate: boolean;
  onReply: (post: ChannelPost) => void;
  onEdited: (post: ChannelPost) => void;
  onDeleted: (post: ChannelPost) => void;
  onPurged: (postId: number) => void;
  onPin: (post: ChannelPost) => void;
  channelId: number;
  writable: boolean;
  images: ChannelResource[];
  /** Everything attached to this post that is not a screenshot (Session RS). */
  refs: ChannelResource[];
  onDetached: (resourceId: number) => void;
}) {
  const { user } = useAuth();
  const toast = useToast();
  const isTouch = useIsTouchDevice();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(post.body_md ?? "");
  const [busy, setBusy] = useState(false);

  const isAssistant = post.author_kind === "ai";
  // Never `author_user_id === user.id` alone: an assistant post carries null
  // there and so does a purged author, which is exactly why author_kind exists.
  const isOwn = post.author_kind === "user" && post.author_user_id === user?.id;
  // An assistant post is not editable by anyone, the author included (D134): a
  // rewritten answer is an unchecked one that looks checked.
  const canEdit = isOwn && !post.deleted && writable;
  const canDelete = (isOwn || canModerate) && !post.deleted && writable;
  // App admins only, and deliberately NOT `canModerate` (FB3): making a channel
  // is not the same standing as being trusted to erase history. Offered on a
  // tombstone AND on a live post — the case this exists for is a screenshot
  // holding a bank field, where "delete, then delete again" is one step too
  // many.
  const canPurge = user?.role === "admin";

  async function save() {
    if (draft.trim() === "") return;
    setBusy(true);
    try {
      const { data } = await api.put<ChannelPost>(`/channels/${channelId}/posts/${post.id}`, {
        body_md: draft,
      });
      onEdited(data);
      setEditing(false);
    } catch {
      toast("The post could not be saved.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!window.confirm("Delete this message? Everyone in the channel will see that it is gone.")) return;
    setBusy(true);
    try {
      const { data } = await api.delete<ChannelPost>(`/channels/${channelId}/posts/${post.id}`);
      onDeleted(data);
    } catch {
      toast("The post could not be deleted.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function purge() {
    // Names the consequences the ordinary delete does not have: no tombstone,
    // the replies go too, and the screenshots leave the disk. A confirm that
    // reads like the previous one would train people straight through it.
    if (
      !window.confirm(
        "Delete permanently?\n\n" +
          "The message, any replies to it and any attached screenshots are removed " +
          "from the database and the disk. No trace is left in the channel and this " +
          "cannot be undone.",
      )
    )
      return;
    setBusy(true);
    try {
      await api.delete(`/channels/${channelId}/posts/${post.id}/permanently`);
      onPurged(post.id);
    } catch {
      toast("The post could not be removed.", "error");
    } finally {
      setBusy(false);
    }
  }

  // What can be done with this post, once, for both ways of offering it: a row
  // under the mouse, and on a device without one "Reply" and a "⋯" beside the
  // name (MOB-MAIL, 2026-12-29). The row was invisible on a phone, took 44px
  // under every message all the same, and still answered a tap.
  //
  // Threading stays one level deep, so replies carry no Reply button — EXCEPT
  // the assistant's, and that exception is the whole point. the bot's answer is
  // itself a reply (it hangs under the question that summoned her), so this
  // button was hidden on exactly the post people most want to answer. the operator hit
  // it on 2026-09-03: he replied to her, got silence, and concluded she had lost
  // the thread. She had not — a reply simply never reached her. The nesting does
  // not get deeper: `threadPosts` walks `parent_id` up to the root, so an answer
  // to her answer renders flat in the same thread.
  const replyButton = !editing && !post.deleted && writable && (!isReply || isAssistant) && (
    <Button size="sm" variant="ghost" onClick={() => onReply(post)}>
      Reply
    </Button>
  );
  const actions: { label: string; onSelect: () => void; danger?: boolean }[] = [];
  if (!editing && !post.deleted) {
    // "Attach", not "Pin" (Durchspiel 2026-08-15). Both gestures were called Pin,
    // nothing said which was which, and the operator reached for the panel one while
    // looking for this. They are now different words for different things: attach
    // binds a reference to THIS message, pin gives the whole channel — and the
    // assistant — something to work with.
    if (writable) actions.push({ label: "Attach", onSelect: () => onPin(post) });
    if (canEdit) actions.push({ label: "Edit", onSelect: () => setEditing(true) });
    if (canDelete) actions.push({ label: "Delete", onSelect: () => void remove(), danger: true });
  }
  // Also on a tombstone, the other natural place to offer it: someone deleted a
  // screenshot, then realised the bytes are still on the disk.
  if (!editing && canPurge) {
    actions.push({ label: "Delete permanently…", onSelect: () => void purge(), danger: true });
  }

  return (
    <article className={`group ${isReply ? "ml-6 pl-3 border-l border-border" : ""}`}>
      <div className="flex items-baseline gap-2 flex-wrap">
        <span
          className={`text-sm font-medium ${isAssistant ? "text-accent-700" : "text-gray-900"}`}
        >
          {isAssistant && <span aria-hidden><Icon name="sparkles" inline /> </span>}
          {post.author_name ?? "(removed user)"}
        </span>
        {isAssistant && (
          // The ✨ says it on a phone, where the badge pushed Reply off the line.
          <span className="text-xs text-gray-500 border border-border rounded px-1 py-0.5 max-md:sr-only">
            assistant
          </span>
        )}
        <time
          className="text-xs text-gray-400"
          dateTime={post.created_at}
          title={formatDateTime(post.created_at)}
        >
          {relativeTime(post.created_at)}
        </time>
        {post.edited_at && !post.deleted && (
          <span className="text-xs text-gray-400" title={formatDateTime(post.edited_at)}>
            edited
          </span>
        )}
        {isTouch && (
          <span className="ml-auto flex items-center max-md:-my-1.5 max-md:-mr-1">
            {replyButton}
            <OverflowMenu quiet label="Message actions" items={actions} />
          </span>
        )}
      </div>

      {editing ? (
        <div className="mt-1 space-y-2">
          <Textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            aria-label="Edit message"
            autoFocus
          />
          <div className="flex justify-end gap-2">
            <Button size="sm" onClick={() => { setEditing(false); setDraft(post.body_md ?? ""); }}>
              Cancel
            </Button>
            <Button size="sm" variant="primary" onClick={save} disabled={busy || draft.trim() === ""}>
              Save
            </Button>
          </div>
        </div>
      ) : (
        <div className="mt-0.5">
          <PostBody post={post} />
          {/* Only while the post lives. A tombstone that still showed its
              screenshot would have deleted the words and kept the evidence —
              the serving endpoint refuses too, so this is the visible half of
              a rule enforced in both places. */}
          {!post.deleted && <PostImages channelId={channelId} images={images} />}
          {/* Same rule for the references: a tombstone keeps no attachments. */}
          {!post.deleted && (
            <PostRefs
              refs={refs}
              channelId={channelId}
              writable={writable}
              onDetached={onDetached}
            />
          )}
        </div>
      )}

      {/* Revealed on hover and on keyboard focus (22-B feedback round, d5: "schon
          ein bisschen, geht's ev doch?"). `opacity` rather than `hidden`: the
          controls stay in the DOM and in the tab order, so 14-D trap 6 reads
          them as alpha≈0 (hidden, skipped) instead of as illegible text, and
          `focus-within` means they are reachable without a pointer at all.
          A device with no hover gets them in the line above instead. */}
      {!isTouch && (replyButton || actions.length > 0) && (
        <div className={cx("mt-1 flex items-center gap-1 flex-wrap group-focus-within:opacity-100", REVEAL_ON_HOVER)}>
          {replyButton}
          {actions.map((action) => (
            <Button
              key={action.label}
              size="sm"
              variant={action.danger ? "danger-ghost" : "ghost"}
              onClick={action.onSelect}
              disabled={action.danger && busy}
            >
              {action.label}
            </Button>
          ))}
        </div>
      )}
    </article>
  );
}

export default function ChannelStream({
  channel,
  canModerate,
  onPinPost,
}: {
  channel: Channel;
  canModerate: boolean;
  /** Hand a post to the resources panel as a pre-filled note (D133's `note`
   *  kind is exactly the "this must not scroll away" case). */
  onPinPost: (post: ChannelPost) => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const { assistantName, assistantMention } = useInstanceBranding();
  const [posts, setPosts] = useState<ChannelPost[]>([]);
  const [loading, setLoading] = useState(true);
  const [body, setBody] = useState("");
  const isTouch = useIsTouchDevice();
  const isMobile = useIsMobile();
  const [replyTo, setReplyTo] = useState<ChannelPost | null>(null);
  const [sending, setSending] = useState(false);
  const [assistantBusy, setAssistantBusy] = useState(false);
  const [assistantHint, setAssistantHint] = useState<"unconfigured" | null>(null);
  /** One image staged for the next message (FB5). The preview URL is kept
   *  alongside the file so it can be revoked — a blob URL that is only dropped
   *  leaks the whole image for the life of the tab. */
  const [image, setImage] = useState<{ file: File; url: string } | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  // One line on a phone, growing with the text up to five. The fixed two-line
  // field with its buttons underneath took 150px, and with the keyboard up the
  // messages kept 12 (MOB-MAIL).
  useLayoutEffect(() => {
    const field = composerRef.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight + 2, 142)}px`;
  }, [body]);
  /** Reply means writing: straight into the field, which on a phone is also what
   *  opens the keyboard. */
  const startReply = useCallback((post: ChannelPost) => {
    setReplyTo(post);
    composerRef.current?.focus();
  }, []);

  /* ── The unread anchor (Session RS, B.4) ────────────────────────────────
   *
   * Two values are FROZEN when the channel is opened, not one, and both before
   * `markRead` gets a chance to run below. `markRead` invalidates the channels
   * query and the badge in Layout refetches, so within a second of opening a
   * channel both `channel.last_read_at` and `channel.unread_count` describe a
   * channel with nothing unread in it. Reading either one late measures the
   * effect of looking, not what was there. */
  const sinceRef = useRef<string | null>(null);
  const unreadAtOpenRef = useRef(0);
  /** Set exactly once per channel, in the initial-load effect. Was nothing
   *  unread on open, it stays null for as long as this channel is on screen —
   *  a message that ARRIVES while somebody is watching does not earn a "New"
   *  line, it is simply the next message. */
  const [anchorId, setAnchorId] = useState<number | null>(null);
  /** How many unread messages are older than the loaded window, if any. */
  const [olderUnread, setOlderUnread] = useState(0);
  const jumpedRef = useRef(false);
  // The read mark we last sent, so an idle poll does not PUT every 20 seconds.
  const markedRef = useRef<string | null>(null);
  const cursorRef = useRef<string | null>(null);

  const channelId = channel.id;
  const writable = channel.archived_at === null;

  // Same query key the page uses for the resources panel, so react-query serves
  // both from one request rather than fetching the list twice. Screenshots come
  // back in that list like every other resource; they just render on their post
  // instead of in the panel.
  const { data: resources = [] } = useQuery<ChannelResource[]>({
    queryKey: ["channel-resources", channelId],
    queryFn: () => api.get(`/channels/${channelId}/resources`).then((r) => r.data),
  });

  const imagesByPost = useMemo(() => {
    const map = new Map<number, ChannelResource[]>();
    for (const row of resources) {
      if (row.kind !== "image" || row.post_id === null) continue;
      const list = map.get(row.post_id);
      if (list) list.push(row);
      else map.set(row.post_id, [row]);
    }
    return map;
  }, [resources]);

  /** Drop a detached row out of the shared resources cache, so the chip
   *  disappears without waiting for a refetch — the same query the panel reads,
   *  which is why it is updated in place rather than invalidated. */
  const detachResource = useCallback(
    (resourceId: number) => {
      queryClient.setQueryData<ChannelResource[]>(
        ["channel-resources", channelId],
        (current) => (current ?? []).filter((row) => row.id !== resourceId),
      );
    },
    [queryClient, channelId],
  );

  /** The mirror image of `imagesByPost` (Session RS, B.1): everything ELSE that
   *  was attached to a post. The line above has been discarding these since 22-B,
   *  which is why "Pin" at a post wrote a row nobody ever saw in the stream. */
  const refsByPost = useMemo(() => {
    const map = new Map<number, ChannelResource[]>();
    for (const row of resources) {
      if (row.kind === "image" || row.post_id === null) continue;
      const list = map.get(row.post_id);
      if (list) list.push(row);
      else map.set(row.post_id, [row]);
    }
    return map;
  }, [resources]);

  /** Move the unread marker to what we have actually rendered, and refresh the
   *  badges. Sends the SERVER's timestamp rather than "now": a client clock two
   *  minutes fast would mark unseen posts as read. */
  const markRead = useCallback(
    async (upTo: string | null) => {
      if (upTo === null || markedRef.current === upTo) return;
      markedRef.current = upTo;
      try {
        await api.put(`/channels/${channelId}/membership`, { last_read_at: upTo });
        queryClient.invalidateQueries({ queryKey: ["channels"] });
      } catch {
        // A failed read mark costs a badge that stays lit, never a message.
        markedRef.current = null;
      }
    },
    [channelId, queryClient],
  );

  // Initial load. Keyed on the channel so switching resets cursor and stream
  // together — a cursor left over from another channel would silently skip the
  // whole history of the new one.
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setPosts([]);
    setReplyTo(null);
    setAssistantHint(null);
    cursorRef.current = null;
    markedRef.current = null;
    // Freeze BEFORE the request, so nothing that happens afterwards — least of
    // all our own markRead — can move them.
    sinceRef.current = channel.last_read_at;
    unreadAtOpenRef.current = channel.unread_count;
    setAnchorId(null);
    setOlderUnread(0);
    jumpedRef.current = false;
    api
      .get<ChannelPost[]>(`/channels/${channelId}/posts`, { params: { limit: 100 } })
      .then(({ data }) => {
        if (cancelled) return;
        setPosts(data);
        // The anchor is decided ONCE, here, against the frozen mark — and
        // against the RENDERED order, because a reply folds under its root and
        // is therefore not where its timestamp would put it.
        const rendered = threadPosts(data).flatMap((t) => [t.root, ...t.replies]);
        const since = sinceRef.current;
        setAnchorId(firstUnreadPostId(rendered, since, user?.id ?? null));
        // Only the last 100 posts are loaded and there is no backwards
        // pagination, so the first unread message can be outside the window
        // entirely. It shows as a count, never as a jump to the wrong place.
        // Comparing against the LIVE unread_count would measure nothing: it is
        // 0 the moment markRead lands.
        const inWindow = unreadCountInWindow(rendered, since, user?.id ?? null);
        setOlderUnread(Math.max(0, unreadAtOpenRef.current - inWindow));
        // An EMPTY channel still needs a cursor, or the poll below would never
        // start and the first message anyone sends would only appear on a
        // reload. Nothing can exist before the channel did, so its creation
        // time is the correct "seen everything up to here".
        cursorRef.current = newestCursor(data) ?? channel.created_at;
        setLoading(false);
        // Opening a channel is reading it, even when it is empty: the PUT is
        // what lazily creates the membership row that carries mute (D132).
        void markRead(cursorRef.current);
      })
      .catch(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // Deps stay narrow ON PURPOSE. `channel.last_read_at`, `channel.unread_count`
    // and `user.id` are read inside, but adding them would re-run this effect
    // every time the channels query refetches — which markRead triggers itself,
    // seconds after opening. The stream would reload, and the frozen values
    // would be re-frozen at zero: the exact bug the freezing exists to prevent.
    // `channelId` is the only thing that should start a new stream.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [channelId, channel.created_at, markRead]);

  // The poll.
  useEffect(() => {
    if (!channelId) return;
    const timer = window.setInterval(async () => {
      if (cursorRef.current === null) return;
      try {
        const { data } = await api.get<ChannelPost[]>(`/channels/${channelId}/posts`, {
          params: { since: cursorRef.current, limit: 100 },
        });
        if (data.length === 0) return;
        setPosts((current) => mergePosts(current, data));
        cursorRef.current = newestCursor(data) ?? cursorRef.current;
        void markRead(cursorRef.current);
      } catch {
        // A dropped poll is not worth a toast — the next one is 20 seconds away.
      }
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [channelId, markRead]);

  // Keep the newest message in view when the stream grows.
  //
  // The container is scrolled directly rather than calling `scrollIntoView` on
  // a sentinel: that method scrolls EVERY scrollable ancestor, so it would drag
  // <main> along and jump the whole page on load.
  useEffect(() => {
    const box = scrollRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [posts.length]);

  // And when the box itself gets smaller: on a phone the keyboard takes half of
  // it, and the message being answered was the part that went (MOB-MAIL). Only
  // for a reader who was at the end; someone reading further up stays there.
  useEffect(() => {
    const box = scrollRef.current;
    if (!box) return;
    let height = box.clientHeight;
    const observer = new ResizeObserver(() => {
      const lost = height - box.clientHeight;
      height = box.clientHeight;
      if (lost > 0 && box.scrollHeight - box.scrollTop - height - lost < 24) {
        box.scrollTop = box.scrollHeight;
      }
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, []);

  /* Jump to the first unread message — exactly once per channel (B.4 (d)).
   *
   * ⚠️ THE ORDER OF THESE TWO EFFECTS IS PART OF THE FEATURE. The initial load
   * calls setPosts, so `posts.length` goes 0 → N and the effect ABOVE fires in
   * the same commit as this one. React runs effects in declaration order, so
   * this one is declared SECOND and hangs on `loading` rather than
   * `posts.length` — it therefore runs last and overwrites the bottom scroll,
   * instead of being overwritten by it.
   *
   * The effect above stays untouched and in force: it is what keeps new and
   * own messages in view afterwards. Replacing it would send the view back to
   * the old anchor on every poll and after every send.
   *
   * Not `scrollIntoView`: it scrolls every scrollable ancestor and would drag
   * <main> along (the comment above says so, and it still holds). The offset is
   * measured against the container's own box rather than `offsetTop`, which
   * silently means something else as soon as the divider's offsetParent is not
   * the scroller. */
  useEffect(() => {
    if (loading || jumpedRef.current || anchorId === null) return;
    const box = scrollRef.current;
    const el = box?.querySelector<HTMLElement>("[data-new-divider]");
    if (!box || !el) return;
    jumpedRef.current = true;
    box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - 24;
  }, [loading, anchorId]);

  /* ── Staging an image (FB5) ──────────────────────────────────────────────
   *
   * Two ways in, because a colleague reached for both: the paperclip, and Ctrl+V
   * with a screenshot on the clipboard. What the SERVER accepts is the list
   * below — the same three types `services/screenshots.py` allows — and it is
   * checked here as well so a rejected file says so before an upload, not
   * after one.
   *
   * A reply cannot carry an image: POST /screenshot always creates a root
   * post, so attaching one to a reply would quietly move it. Refused at the
   * point of attaching rather than at send, where the message is already
   * typed. */
  const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

  function clearImage() {
    setImage((current) => {
      if (current) URL.revokeObjectURL(current.url);
      return null;
    });
  }

  function stageImage(file: File) {
    if (!IMAGE_TYPES.includes(file.type)) {
      toast("Images must be PNG, JPEG or WebP.", "error");
      return;
    }
    if (replyTo) {
      toast("An image starts its own message. Cancel the reply first.", "error");
      return;
    }
    setImage((current) => {
      if (current) URL.revokeObjectURL(current.url);
      return { file, url: URL.createObjectURL(file) };
    });
  }

  // Revoke on unmount and on channel switch, so leaving with something staged
  // does not hold the bytes.
  useEffect(() => () => clearImage(), [channelId]);

  function absorb(incoming: ChannelPost) {
    setPosts((current) => mergePosts(current, [incoming]));
    const next = newestCursor([incoming]);
    if (next && (cursorRef.current === null || next > cursorRef.current)) {
      cursorRef.current = next;
      void markRead(next);
    }
  }

  /** A purged post leaves nothing to merge — drop it and its replies locally.
   *
   *  Unlike a soft delete there is no tombstone for the poller to deliver, so
   *  another reader's open tab keeps the text until their next full load. That
   *  is the accepted cost of actually deleting the row: a "this was purged"
   *  marker would be the very record the purge exists to remove. */
  function forget(postId: number) {
    setPosts((current) => current.filter((p) => p.id !== postId && p.parent_id !== postId));
  }

  /** The assistant, called AFTER the human's post has landed (D134).
   *
   *  Two calls rather than one so a provider outage costs an answer and not the
   *  message. The 503/502 split is carried through to the UI on purpose: one is
   *  a setting an admin can fix, the other is somebody else's outage, and
   *  showing the same words for both sends the operator to the wrong screen. */
  async function askAssistant(trigger: ChannelPost) {
    setAssistantBusy(true);
    setAssistantHint(null);
    try {
      const { data } = await api.post<ChannelPost>(`/channels/${channelId}/assistant`, {
        trigger_post_id: trigger.id,
      });
      absorb(data);
    } catch (error) {
      const status = (error as { response?: { status?: number } }).response?.status;
      if (status === 503) {
        setAssistantHint("unconfigured");
        toast("The assistant has no AI provider configured yet.", "error");
      } else if (status === 502) {
        toast("The AI provider did not answer. Your message was posted; try the assistant again.", "error");
      } else {
        toast("The assistant could not answer. Your message was posted.", "error");
      }
    } finally {
      setAssistantBusy(false);
    }
  }

  async function send() {
    const text = body.trim();
    if ((text === "" && image === null) || sending) return;
    setSending(true);
    try {
      let created: PostCreated;
      if (image) {
        // The screenshot endpoint, reused: it writes the file and the post in
        // one transaction, so an image can never end up with no message or a
        // message with no image (FB5 — a colleague’s own screenshot had nowhere to
        // go: "der streams channel erlaubt gar keine medien").
        //
        // It posts at ROOT level, which is why an image on a reply is refused
        // before it gets here rather than silently landing in the wrong place.
        const form = new FormData();
        form.append("file", image.file);
        form.append("body_md", text);
        form.append("label", (text || image.file.name).slice(0, 80));
        const { data } = await api.post<PostCreated>(
          `/channels/${channelId}/screenshot`,
          form,
        );
        created = data;
        queryClient.invalidateQueries({ queryKey: ["channel-resources", channelId] });
      } else {
        const { data } = await api.post<PostCreated>(`/channels/${channelId}/posts`, {
          body_md: text,
          parent_id: replyTo?.id ?? null,
        });
        created = data;
      }
      absorb(created.post);
      setBody("");
      clearImage();
      setReplyTo(null);
      // The RULE for what summons the assistant lives in the backend and is
      // read from the response — never re-derived here, or this client and the
      // Telegram bot would disagree about what an @mention is.
      if (created.assistant_requested) void askAssistant(created.post);
    } catch (error) {
      const status = (error as { response?: { status?: number } }).response?.status;
      const detail = (error as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(
        status === 409
          ? "This channel is archived. Re-open it to post again."
          : detail || "The message could not be sent.",
        "error",
      );
    } finally {
      setSending(false);
    }
  }

  const threads = threadPosts(posts);

  // The three parts of the composer, in one row like in every messenger. The
  // field grows with what is written.
  const field = (
    <Textarea
      ref={composerRef}
      rows={1}
      className="!min-h-[44px] !w-auto flex-1 min-w-0 !py-2.5 resize-none"
      title={isTouch ? undefined : "Enter sends, Shift and Enter makes a new line. An image can be pasted."}
      value={body}
      onChange={(e) => setBody(e.target.value)}
      onKeyDown={(e) => {
        // Not on a touch keyboard: it has no Shift+Enter, so its return key is the
        // only way to a new line, and it used to send half a message.
        if (e.key === "Enter" && !e.shiftKey && !isTouch) {
          e.preventDefault();
          void send();
        }
      }}
      // Paste an image straight into the composer. Only intercepts when the
      // clipboard actually holds one, so pasting text is untouched.
      onPaste={(e) => {
        const item = Array.from(e.clipboardData?.items ?? []).find((i) =>
          i.type.startsWith("image/"),
        );
        const file = item?.getAsFile();
        if (file) {
          e.preventDefault();
          stageImage(file);
        }
      }}
      aria-label="Write a message"
      placeholder={
        isMobile
          ? `Write, or ask ${assistantMention}`
          : `Write a message. Mention ${assistantMention} to ask the channel assistant.`
      }
    />
  );

  const imageControl = (
    <label
      className={cx(
        TOUCH_TARGET,
        "inline-flex h-11 w-11 flex-shrink-0 cursor-pointer items-center justify-center rounded-lg",
        "text-gray-600 transition-colors hover:bg-card-raised hover:text-gray-900",
        "focus-within:outline focus-within:outline-2 focus-within:outline-accent-500",
      )}
      title="Attach an image"
    >
      <Icon name="image" className="h-5 w-5" />
      <span className="sr-only">Attach an image</span>
      {/* Hidden native input behind our own label (the FilePicker pattern from
          14-C): the browser's own button carries the operating system's
          language. */}
      <input
        type="file"
        accept="image/png,image/jpeg,image/webp"
        className="sr-only"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) stageImage(file);
          e.target.value = "";  // same file twice in a row still fires
        }}
      />
    </label>
  );

  const sendButton = (
    <Button
      variant="primary"
      className="md:h-11"
      onClick={send}
      disabled={sending || (body.trim() === "" && image === null)}
    >
      Send
    </Button>
  );

  return (
    <div className="flex flex-col h-full min-h-0">
      <div ref={scrollRef} className="flex-1 min-h-0 overflow-y-auto pr-1">
        {loading ? (
          <p className="text-sm text-gray-400 py-6">Loading messages…</p>
        ) : threads.length === 0 ? (
          <EmptyState
            title="No messages in this channel yet."
            hint="Say what this channel is for; everything pinned in the panel on the right becomes context for the assistant."
          />
        ) : (
          <div className="space-y-4 py-2">
            {/* The messages that are unread AND older than the loaded window
                (B.4 (e)). The stream loads the last 100 posts and has no
                backwards pagination, so the anchor may simply not exist in the
                DOM — saying so beats jumping to the wrong place. Building the
                pagination is deliberately NOT part of this. */}
            {olderUnread > 0 && (
              <p className="text-xs text-gray-500 bg-card-raised border border-border rounded-lg px-3 py-1.5">
                {olderUnread} older unread message{olderUnread !== 1 ? "s" : ""} are not
                loaded — only the most recent 100 messages are shown.
              </p>
            )}
            {threads.map((thread) => (
              <div key={thread.root.id} className="space-y-2">
                {thread.root.id === anchorId && <NewDivider />}
                <PostItem
                  post={thread.root}
                  isReply={false}
                  canModerate={canModerate}
                  channelId={channelId}
                  writable={writable}
                  images={imagesByPost.get(thread.root.id) ?? EMPTY_IMAGES}
                  refs={refsByPost.get(thread.root.id) ?? EMPTY_IMAGES}
                  onReply={startReply}
                  onEdited={absorb}
                  onDeleted={absorb}
                  onPurged={forget}
                  onPin={onPinPost}
                  onDetached={detachResource}
                />
                {thread.replies.map((reply) => (
                  <Fragment key={reply.id}>
                  {reply.id === anchorId && <NewDivider />}
                  <PostItem
                    post={reply}
                    isReply
                    canModerate={canModerate}
                    channelId={channelId}
                    writable={writable}
                    images={imagesByPost.get(reply.id) ?? EMPTY_IMAGES}
                    refs={refsByPost.get(reply.id) ?? EMPTY_IMAGES}
                    onReply={startReply}
                    onEdited={absorb}
                    onDeleted={absorb}
                    onPurged={forget}
                    onPin={onPinPost}
                    onDetached={detachResource}
                  />
                  </Fragment>
                ))}
              </div>
            ))}
          </div>
        )}
        {assistantBusy && (
          <p className="text-sm text-accent-700 py-2" role="status">
            <span aria-hidden><Icon name="sparkles" inline /> </span>{assistantName} is thinking…
          </p>
        )}
      </div>

      {assistantHint === "unconfigured" && (
        <p className="text-xs text-gray-500 border border-border rounded-lg px-3 py-2 mt-2">
          No AI provider is set up yet. An admin can add one under{" "}
          <Link to="/settings/integrations" className="text-accent-600 underline hover:text-accent-900">
            Settings, Integrations
          </Link>
          .
        </p>
      )}

      {writable ? (
        <div className="pt-2 md:pt-3 md:mt-2 border-t border-border space-y-2 max-md:space-y-1">
          {replyTo && (
            <div className="flex items-center gap-2 text-xs text-gray-500">
              <span className="truncate">
                Replying to {replyTo.author_name ?? "(removed user)"}
              </span>
              {/* No less room below: it lay over the field there, and a tap to
                  write cancelled the reply. */}
              <Button size="sm" variant="ghost" className="max-md:-mt-2" onClick={() => setReplyTo(null)}>
                Cancel
              </Button>
            </div>
          )}
          {image && (
            <div className="flex items-start gap-3 bg-card-raised border border-border rounded-lg p-2">
              <img
                src={image.url}
                alt=""
                className="h-16 w-16 object-cover rounded border border-border flex-shrink-0"
              />
              <div className="min-w-0 flex-1">
                <p className="text-sm text-gray-700 truncate">{image.file.name}</p>
                <p className="text-xs text-gray-400">
                  {Math.max(1, Math.round(image.file.size / 1024))} KB · sent with your message
                </p>
              </div>
              <Button size="sm" variant="ghost" onClick={clearImage}>
                Remove
              </Button>
            </div>
          )}
          <div className="flex items-end gap-1.5">
            {imageControl}
            {field}
            {sendButton}
          </div>
        </div>
      ) : (
        <p className="pt-3 mt-2 border-t border-border text-xs text-gray-500">
          This channel is archived. Re-open it to post again; the conversation stays readable.
        </p>
      )}
    </div>
  );
}
