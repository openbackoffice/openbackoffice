import { businessDay, businessTimeZone, formatDateTime, formatDayShort, formatTime, parseApi } from "@/lib/datetime";
import { appLocale } from "@/lib/regional";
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

/** Inbox-style date: time for today, weekday for this week, date otherwise.
 *
 *  "Today" is a business day too — comparing raw Date objects put a mail that
 *  arrived at 01:00 in the town under yesterday's weekday. */
export function formatMailDate(iso: string): string {
  if (businessDay(iso) === businessDay(new Date().toISOString())) return formatTime(iso);
  const d = parseApi(iso);
  const days = (Date.now() - d.getTime()) / 86_400_000;
  if (days >= 0 && days < 6) {
    return d.toLocaleDateString(appLocale(), { weekday: "short", timeZone: businessTimeZone() });
  }
  return formatDayShort(iso);
}

export function formatMailDateTime(iso: string): string {
  return formatDateTime(iso);
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Who a line in the list is about. Under Sent the sender is always one of us,
 *  so the recipient is the news there. */
export function rowLabel(
  mail: Pick<MailListItem, "from_name" | "from_addr" | "to_addrs" | "imap_folder">,
): string {
  if (mail.imap_folder === "Sent" && mail.to_addrs.length > 0) return `To ${mail.to_addrs.join(", ")}`;
  return senderLabel(mail);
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
