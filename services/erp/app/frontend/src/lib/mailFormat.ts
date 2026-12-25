import { businessDay, businessTimeZone, parseApi } from "@/lib/datetime";
import type { MailAttachment, MailListItem } from "@/lib/types";

/** Whether the body embeds this attachment as an inline `cid:` image. */
export function isInlineReferenced(att: MailAttachment, bodyHtml: string | null): boolean {
  return Boolean(att.content_id && bodyHtml && bodyHtml.includes(`cid:${att.content_id}`));
}

/**
 * The attachments a person should be OFFERED, which is not the same set the
 * body needs (FB10 Teil 2).
 *
 * Inline images are stored deliberately — without them the HTML keeps dead
 * cid: references — but listing them as attachments is noise that hides the
 * real thing. Measured on production: the operator’s mail to a supplier showed one
 * attachment chip and it was his Outlook signature logo, which read as "the
 * module lost my PDF"; a newsletter in the same mailbox contributed thirteen
 * layout GIFs. Zero-byte parts go too: the backend stopped creating them, and
 * the ones already stored download to nothing.
 *
 * Being REFERENCED is the whole test — an image carrying a Content-ID the body
 * never uses is a real attachment and keeps its chip.
 *
 * Lives here rather than next to the sanitizer so it can be tested without a
 * DOM: this file is pure, `sanitize.ts` pulls in DOMPurify.
 */
export function visibleAttachments(
  attachments: MailAttachment[],
  bodyHtml: string | null,
): MailAttachment[] {
  return attachments.filter((a) => a.size_bytes > 0 && !isInlineReferenced(a, bodyHtml));
}

// A function, not a constant: the zone is the installation's (NI-2 b2) and is
// only known after main.tsx has loaded it, well after this module is imported.
const tz = () => ({ timeZone: businessTimeZone() });

/** Inbox-style date: time for today, weekday for this week, date otherwise.
 *
 *  "Today" is a business day too — comparing raw Date objects put a mail that
 *  arrived at 01:00 in the town under yesterday's weekday. */
export function formatMailDate(iso: string): string {
  const d = parseApi(iso);
  const sameDay = businessDay(iso) === businessDay(new Date().toISOString());
  if (sameDay) return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", ...tz() });
  const days = (Date.now() - d.getTime()) / 86_400_000;
  if (days < 6) return d.toLocaleDateString([], { weekday: "short", ...tz() });
  return d.toLocaleDateString([], { day: "2-digit", month: "short", year: "numeric", ...tz() });
}

export function formatMailDateTime(iso: string): string {
  return parseApi(iso).toLocaleString([], {
    day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", ...tz(),
  });
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function senderLabel(mail: Pick<MailListItem, "from_name" | "from_addr">): string {
  return mail.from_name?.trim() || mail.from_addr;
}

/** "tenant B" → "tenant B" — signature preview branding without a config round-trip. */
export function brandFromAccountKey(key: string): string {
  return key ? key.charAt(0).toUpperCase() + key.slice(1) : key;
}

export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/** AI drafts arrive as plain text (D27) — blank lines become paragraphs. */
export function textToEditorHtml(text: string): string {
  return text
    .split(/\n{2,}/)
    .map((para) => `<p>${escapeHtml(para.trim()).replace(/\n/g, "<br>")}</p>`)
    .join("");
}
