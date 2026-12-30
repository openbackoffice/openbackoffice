import DOMPurify from "dompurify";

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

// The same declarations inside a `<style>` block. Missing until MOB-MAIL: the
// inline half was stripped while `h1 { color: black }` from the same mail stayed
// and painted black headings on the dark card.
const COLOUR_RULE = /([;{\s])(color|background-color|background)\s*:[^;}]*/gi;

function stripColours(style: string): string {
  return style.replace(COLOUR_DECL, "$1").replace(/^;+|;+$/g, "").trim();
}

DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("target", "_blank");
    node.setAttribute("rel", "noopener noreferrer");
  }
  if (node.tagName === "STYLE") {
    node.textContent = (node.textContent ?? "").replace(COLOUR_RULE, "$1");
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
  // survive sanitization; `MailHtml` resolves them to blob URLs afterwards.
  return DOMPurify.sanitize(html, { FORBID_TAGS: ["form", "input", "button", "iframe"] });
}
