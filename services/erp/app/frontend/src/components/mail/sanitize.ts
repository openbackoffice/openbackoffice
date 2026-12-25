import DOMPurify from "dompurify";
import { api } from "@/lib/api";
import type { MailAttachment } from "@/lib/types";
import { isInlineReferenced } from "@/lib/mailFormat";

// SECURITY (S7 handoff #1): body_html of foreign mails is NEVER rendered raw.
// DOMPurify strips scripts/handlers/dangerous URIs; on top of that every link
// gets target=_blank + rel=noopener so a mail can't navigate the app tab.
// READABILITY (found by the screen audit in Session 18, live since 14-D added
// the light/dark themes): a sender's inline `color` is written for THEIR
// background, not ours. Outlook stamps `color:black` on every span of a
// signature as boilerplate — on our dark card that renders black on #1b1e24,
// measured at 1.26:1, which is invisible rather than merely low-contrast. It
// was the operator’s own signature in the test inbox.
//
// So colour declarations are dropped and the body inherits the theme's text
// colour. Layout, weight, links, tables and images are untouched, because those
// are what an HTML mail actually needs to survive. The alternative considered
// was rendering the body on a permanent white "paper" surface the way desktop
// mail clients do, which preserves a sender's palette exactly; it was not taken
// because a bright block inside a dark app is a bigger change than the problem,
// and business mail almost never colours text on purpose.
const COLOUR_DECL = /(^|;)\s*(color|background-color|background)\s*:[^;]*/gi;

function stripColours(style: string): string {
  return style.replace(COLOUR_DECL, "$1").replace(/^;+|;+$/g, "").trim();
}

DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
  const style = node.getAttribute?.("style");
  if (style) {
    const cleaned = stripColours(style);
    if (cleaned) node.setAttribute("style", cleaned);
    else node.removeAttribute("style");
  }
  // Presentational HTML attributes say the same thing in an older dialect.
  node.removeAttribute?.("bgcolor");
  if (node.tagName === "FONT") node.removeAttribute("color");
});

export function sanitizeMailHtml(html: string): string {
  // cid: is in DOMPurify's default URI allowlist, so inline-image references
  // survive sanitization and get resolved to blob URLs afterwards.
  return DOMPurify.sanitize(html, { FORBID_TAGS: ["form", "input", "button", "iframe"] });
}

/**
 * Resolve `cid:<content_id>` references in ALREADY-SANITIZED html to blob
 * URLs fetched through the authenticated attachment endpoint (an <img src>
 * cannot carry the JWT). Replacing after sanitization is safe — only exact
 * cid tokens are swapped for URLs we created ourselves.
 * Returns the html plus the object URLs to revoke on unmount.
 */
export async function resolveInlineImages(
  sanitizedHtml: string,
  attachments: MailAttachment[],
): Promise<{ html: string; objectUrls: string[] }> {
  const inline = attachments.filter((a) => isInlineReferenced(a, sanitizedHtml));
  const objectUrls: string[] = [];
  let html = sanitizedHtml;
  for (const att of inline) {
    try {
      const { data } = await api.get(`/mail/attachments/${att.id}/download`, { responseType: "blob" });
      const url = URL.createObjectURL(data);
      objectUrls.push(url);
      html = html.split(`cid:${att.content_id}`).join(url);
    } catch {
      // Image stays broken — better than blocking the whole mail body.
    }
  }
  return { html, objectUrls };
}
