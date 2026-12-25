import type { ChannelPost } from "@/lib/types";

/**
 * Where the "New" divider goes in a channel stream (Session RS, B.4).
 *
 * Deliberately a pure function in its own file, with no React import: the rule
 * is testable that way, and it is the half of B.4 that is easy to get subtly
 * wrong.
 *
 * ⚠️ IT RETURNS A POST ID, NEVER AN INDEX. The rendered order is not stable:
 * `threadPosts` folds replies under their root, so a reply to an OLD post
 * lands in the middle of the list rather than at the end — and the moment one
 * arrives, every index after it points at a different post. An id survives
 * that; a position does not. This is also exactly the operator’s symptom ("muss erst
 * noch bisschen scrollen"): the new message was never at the bottom.
 *
 * Two exclusions, and they are not a matter of taste — they are the same two
 * the SERVER applies when it counts unread (`_unread_counts` in
 * `api/v1/collaboration.py` excludes deleted posts and the reader's own). If
 * the client used a different rule, the divider and the badge would disagree,
 * and the "N older unread messages" line in the stream compares one against
 * the other.
 *
 * A post by the ASSISTANT counts as unread, because the server counts it.
 */
export function firstUnreadPostId(
  /** The posts in the order they are RENDERED (roots with their replies folded
   *  underneath), not the order they were created. */
  rendered: ChannelPost[],
  /** `channel.last_read_at` as it was when the channel was opened. Must be the
   *  FROZEN value: `markRead` fires on open, so the live one is already "now"
   *  by the time anybody looks at it. Null means nothing has been read. */
  since: string | null,
  currentUserId: number | null,
): number | null {
  for (const post of rendered) {
    if (!isUnread(post, since, currentUserId)) continue;
    return post.id;
  }
  return null;
}

/** How many of the LOADED posts are unread, by the same rule.
 *
 *  Used against the frozen `unread_count` to notice that the first unread
 *  message is older than the loaded window (B.4 (e)) — the stream loads the
 *  last 100 posts and has no backwards pagination, so the anchor can simply
 *  not be in the DOM. */
export function unreadCountInWindow(
  rendered: ChannelPost[],
  since: string | null,
  currentUserId: number | null,
): number {
  let count = 0;
  for (const post of rendered) if (isUnread(post, since, currentUserId)) count += 1;
  return count;
}

function isUnread(
  post: ChannelPost,
  since: string | null,
  currentUserId: number | null,
): boolean {
  // A tombstone is not something anyone can read.
  if (post.deleted) return false;
  // Your own message is not news to you.
  if (post.author_kind === "user" && post.author_user_id !== null
      && post.author_user_id === currentUserId) return false;
  if (since === null) return true;
  // Both sides are the server's own ISO strings, so a lexical compare is the
  // right one and needs no Date parsing (which would guess at the timezone of
  // a naive stamp — the mistake `relativeTime` had to fix separately).
  return post.created_at > since;
}
