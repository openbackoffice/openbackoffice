import type { MailDetail } from "@/lib/types";
import { escapeHtml, formatMailDateTime, senderLabel } from "@/lib/mailFormat";

type QuotedMail = Pick<
  MailDetail,
  "from_addr" | "from_name" | "received_at" | "subject" | "body_text" | "body_html" | "to_addrs" | "cc_addrs"
>;

// The quoted original that a forward and a reply open with. Both go the same
// way: the quote is built here, seeded into the editor's body, and the body the
// user sees in the editor is the body that is sent (the server only appends the
// signature). That is what makes the composer a true preview.

/** The original's body as editor HTML.
 *
 *  Bug from production (the operator, 2026-11-30): a forward carried the header lines
 *  and the attachments but not the text. The quote used `body_text` only, and a
 *  mail that arrives as HTML alone (most newsletters, many webmail and Outlook
 *  senders) has none, so the blockquote ended after "Subject:".
 *
 *  The HTML part now wins whenever there is one, passed through the same
 *  sanitizer the reading pane uses: a foreign mail's HTML is never put into
 *  the app raw (S7 handoff #1). The editor then keeps what its schema knows
 *  (paragraphs, line breaks, links, lists, bold and italic, headings, and
 *  blockquotes, nested ones included, which is how an earlier quote chain in
 *  the original survives a reply) and turns the rest into plain paragraphs;
 *  images and table layout do not survive. `sanitize` is a parameter so this
 *  stays testable without a DOM.
 */
function quotedBody(mail: QuotedMail, sanitize: (html: string) => string): string {
  if (mail.body_html?.trim()) return sanitize(mail.body_html);
  if (mail.body_text) return `<p>${escapeHtml(mail.body_text).replace(/\n/g, "<br>")}</p>`;
  return "";
}

function addressLine(addrs: string[]): string {
  return escapeHtml(addrs.join(", "));
}

export function forwardQuoteHtml(mail: QuotedMail, sanitize: (html: string) => string): string {
  const header =
    `<p>---------- Forwarded message ----------<br>` +
    `From: ${escapeHtml(senderLabel(mail))} &lt;${escapeHtml(mail.from_addr)}&gt;<br>` +
    `Date: ${formatMailDateTime(mail.received_at)}<br>` +
    `Subject: ${escapeHtml(mail.subject ?? "(no subject)")}</p>`;
  return `<p><br></p><blockquote>${header}${quotedBody(mail, sanitize)}</blockquote>`;
}

/** The quoted original under a reply (and a reply-all).
 *
 *  Bug from production (the operator, 2026-12-07): a reply went out with the user's
 *  text alone, the original was not under it. Forward had the same bug and was
 *  fixed by seeding a quote into the body; the reply now goes the same way.
 *  The header block follows Outlook's "From / Sent / To / Subject", with a Cc
 *  line only when the original had one.
 */
export function replyQuoteHtml(mail: QuotedMail, sanitize: (html: string) => string): string {
  const lines = [
    `From: ${escapeHtml(senderLabel(mail))} &lt;${escapeHtml(mail.from_addr)}&gt;`,
    `Sent: ${formatMailDateTime(mail.received_at)}`,
    `To: ${addressLine(mail.to_addrs)}`,
  ];
  if (mail.cc_addrs.length > 0) lines.push(`Cc: ${addressLine(mail.cc_addrs)}`);
  lines.push(`Subject: ${escapeHtml(mail.subject ?? "(no subject)")}`);
  return `<p><br></p><blockquote><p>${lines.join("<br>")}</p>${quotedBody(mail, sanitize)}</blockquote>`;
}
