/* Labels and deep links for the things a channel points at (Session 22-B).
 *
 * Two kinds of reference share this file because they share a vocabulary: the
 * channel's own context ANCHOR (D131 — "this channel is about that booking")
 * and a pinned ENTITY resource (D133). Both name an ERP row by type and id.
 *
 * Neither of them resolves the row. The label a resource shows is the snapshot
 * stored when it was pinned; the anchor shows its type and id. That is the
 * whole point of D133: resolving on read would mean reading another module's
 * rows on behalf of a user who may not hold that module — the D63 leak one
 * layer down. The deep link still works, and if the reader lacks the right, the
 * destination refuses them. Being refused at the door is fine; being handed the
 * name at the door is not.
 */
import type { ChannelContextType, ResourceEntityType } from "@/lib/types";
import { appLocale, businessTimeZone } from "@/lib/regional";

type EntityType = ChannelContextType | ResourceEntityType;

const ENTITY_LABELS: Record<EntityType, string> = {
  booking: "Booking",
  property: "Property",
  project: "Project",
  invoice: "Invoice",
  incoming_invoice: "Supplier bill",
  person: "Contact",
  company: "Company",
  task: "Task",
};

export function entityLabel(type: string): string {
  return ENTITY_LABELS[type as EntityType] ?? type;
}

/** Where clicking a reference takes you, or null when this app has no screen
 *  for it. A task has no route of its own since the 2026-07-14 consolidation,
 *  so it lands on the board, which is now the one screen that shows every task
 *  as an addressable card. */
export function entityHref(type: string, id: number): string | null {
  switch (type) {
    case "booking":
      return `/rentals/bookings/${id}`;
    case "property":
      return `/rentals/${id}`;
    case "project":
      return `/board?project=${id}`;
    case "invoice":
      return `/finance/invoices/${id}`;
    case "incoming_invoice":
      return `/finance/incoming/${id}`;
    case "person":
      return `/contacts/persons/${id}`;
    case "company":
      return `/contacts/companies/${id}`;
    case "task":
      return "/board";
    case "mail":
      return `/mail?mail=${id}`;
    default:
      return null;
  }
}

/** Deep link to a knowledge-base file. `path` is a corpus-relative path with
 *  slashes, so it has to be encoded as a whole rather than per segment. */
export function kbHref(path: string): string {
  return `/knowledge?file=${encodeURIComponent(path)}`;
}

/** A relative "3 min ago" for the stream, falling back to a date once a post is
 *  older than a week. Chat reads by recency; a wall of identical timestamps
 *  does not tell you which message is the one that just arrived. */
export function relativeTime(iso: string, now: Date = new Date()): string {
  const then = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : `${iso}Z`);
  const seconds = Math.round((now.getTime() - then.getTime()) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days} d ago`;
  return then.toLocaleDateString(appLocale(), {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: businessTimeZone(),
  });
}

/** The polling cursor: the newest instant this client has already seen.
 *
 *  It has to consider `edited_at` as well as `created_at`, because `?since=`
 *  returns rows created after the cursor OR edited after it (D136). A cursor
 *  built from creation alone would re-fetch every edited post on every poll,
 *  forever.
 *
 *  The value is a string the SERVER produced and is handed straight back. That
 *  is deliberate: deriving it from the browser's clock would drift against the
 *  database and silently skip or repeat posts. Naive UTC strings of the same
 *  shape compare correctly with `>`, and a longer fractional part sorts after
 *  its own prefix, which is the right answer.
 */
export function newestCursor(
  posts: { created_at: string; edited_at: string | null }[],
): string | null {
  let cursor: string | null = null;
  for (const post of posts) {
    for (const stamp of [post.created_at, post.edited_at]) {
      if (stamp && (cursor === null || stamp > cursor)) cursor = stamp;
    }
  }
  return cursor;
}
