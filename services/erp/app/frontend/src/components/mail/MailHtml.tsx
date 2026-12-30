import { useEffect, useRef } from "react";
import { api } from "@/lib/api";
import type { MailAttachment } from "@/lib/types";
import { breakableChunks } from "@/lib/mailTokens";
import { sanitizeMailHtml } from "@/components/mail/sanitize";

/* A foreign mail's HTML, in a shadow root (MOB-MAIL, 2026-12-29).
 *
 * ISOLATION. The sanitizer keeps `<style>` blocks, because a mail's layout
 * lives in them, and until now the body was injected into the page itself. So
 * every open mail restyled the whole app. The Booking.com guest message brings
 * `.hidden { display: none !important }`, which is also a Tailwind class, and
 * `a { … }`, `p { … }` and `h1 { … }` rules for everything else. A shadow root
 * ends that in both directions: the app's reset no longer flattens the mail's
 * lists and headings either.
 *
 * FIT. A mail is laid out for ~420 to 600px. Rather than make a phone reader
 * scroll sideways inside a box inside a page, the body is scaled to the width it
 * has. Long unbroken tokens get break points first (`breakableChunks`), so that
 * one URL does not decide the scale of everything around it.
 *
 * SPEED. The text shows at once and each inline image drops in when it arrives.
 * It used to wait for all of them, fetched one after another.
 *
 * LENGTH. The earlier mails a reply carries under it are folded behind one line,
 * see `foldQuotes`. */

const BASE_CSS = `
:host { display: block; contain: content; }
.scroll { overflow-x: auto; overflow-y: hidden; }
.mail { line-height: 1.5; overflow-wrap: break-word; }
.mail > :first-child { margin-top: 0; }
a { color: var(--accent); text-decoration: underline; }
img { max-width: 100% !important; height: auto; }
p { margin: 0.5rem 0; }
pre { white-space: pre-wrap; }
table { max-width: 100%; font-size: inherit; }
blockquote { margin: 0.5rem 0; padding-left: 0.75rem; border-left: 2px solid var(--border); }
details > summary {
  display: inline-block; margin: 0.75rem 0 0.25rem; padding: 0.25rem 0.75rem; cursor: pointer;
  border: 1px solid var(--border); border-radius: 999px; color: var(--fg-muted);
  font-size: 0.75rem; line-height: 1.25rem; list-style: none; user-select: none;
}
details > summary::-webkit-details-marker { display: none; }
details > summary::before { content: "Show "; }
details[open] > summary::before { content: "Hide "; }
.reflow table { width: 100% !important; min-width: 0 !important; }
.reflow td, .reflow th, .reflow div { width: auto !important; min-width: 0 !important; }
`;

/** Below this a 14px mail turns into 10px text, so the fixed column widths go
 *  first and only what is left gets scaled. */
const REFLOW_BELOW = 0.75;
/** And below this nothing is readable any more: scroll sideways instead. */
const MIN_ZOOM = 0.6;

function fit(scroll: HTMLElement, mail: HTMLElement) {
  mail.style.removeProperty("zoom");
  mail.classList.remove("reflow");
  const room = scroll.clientWidth;
  if (room === 0) return;
  let wanted = room / mail.scrollWidth;
  if (wanted < REFLOW_BELOW) {
    mail.classList.add("reflow");
    wanted = room / mail.scrollWidth;
  }
  if (wanted < 0.995) mail.style.setProperty("zoom", String(Math.max(wanted, MIN_ZOOM)));
}

function addBreakPoints(root: DocumentFragment) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const long: { node: Text; chunks: string[] }[] = [];
  while (walker.nextNode()) {
    const node = walker.currentNode as Text;
    if (node.parentElement?.tagName === "STYLE") continue;
    const chunks = breakableChunks(node.data);
    if (chunks.length > 1) long.push({ node, chunks });
  }
  for (const { node, chunks } of long) {
    node.replaceWith(
      ...chunks.flatMap((chunk, i) => (i === 0 ? [chunk] : [document.createElement("wbr"), chunk])),
    );
  }
}

/** What mail programs put where the earlier mails begin. */
const QUOTE_START = [
  ".gmail_quote_container",
  ".gmail_quote",
  "#appendonsend",
  "#divRplyFwdMsg",
  ".yahoo_quoted",
  ".protonmail_quote",
  ".moz-cite-prefix",
  "blockquote",
].join(",");

const FORWARDED = /^\W*(forwarded message|begin forwarded message|weitergeleitete nachricht|anfang der weitergeleiteten)/i;

/** Fold away the conversation a reply drags along (2026-12-30), as every mail
 *  program does: the new sentence is on top and five screens of old mail are
 *  under it. One tap brings them back. Left alone whenever the quote is the point
 *  of the mail (a forward, or nothing written above it) or answers stand between
 *  the quoted parts. */
function foldQuotes(root: DocumentFragment) {
  const start = root.querySelector(QUOTE_START);
  if (!start || !textBefore(root, start) || FORWARDED.test(start.textContent?.trim() ?? "")) return;
  if (start.querySelectorAll(":scope > blockquote").length > 1) return;
  const folded: Node[] = [start];
  // Outlook and Thunderbird mark only the line above; the quote is what follows.
  if (start.matches("#appendonsend, #divRplyFwdMsg, .moz-cite-prefix")) {
    for (let next = start.nextSibling; next; next = next.nextSibling) folded.push(next);
  }
  const details = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "earlier mails";
  start.before(details);
  details.append(summary, ...folded);
}

function textBefore(root: DocumentFragment, end: Element): boolean {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (end.contains(node) || end.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) return false;
    if (node.parentElement?.tagName !== "STYLE" && /\S{2,}/.test(node.textContent ?? "")) return true;
  }
  return false;
}

/** Take the `cid:` references out before the browser tries to load them, and
 *  return the elements waiting for each one. */
function detachInlineImages(root: DocumentFragment): Map<string, { el: Element; attr: string }[]> {
  const waiting = new Map<string, { el: Element; attr: string }[]>();
  for (const attr of ["src", "background"]) {
    root.querySelectorAll(`[${attr}^="cid:"]`).forEach((el) => {
      const id = el.getAttribute(attr)!.slice("cid:".length);
      el.removeAttribute(attr);
      waiting.set(id, [...(waiting.get(id) ?? []), { el, attr }]);
    });
  }
  return waiting;
}

export default function MailHtml({
  html,
  attachments,
  fold = false,
  className,
}: {
  html: string;
  attachments: MailAttachment[];
  /** Fold the earlier mails under a reply. Not for a forward. */
  fold?: boolean;
  className?: string;
}) {
  const host = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const root = el.shadowRoot ?? el.attachShadow({ mode: "open" });

    // Sanitized first, always. Nothing below adds markup from the mail.
    const template = document.createElement("template");
    template.innerHTML = sanitizeMailHtml(html);
    if (fold) foldQuotes(template.content);
    addBreakPoints(template.content);
    const waiting = detachInlineImages(template.content);

    const base = document.createElement("style");
    base.textContent = BASE_CSS;
    const scroll = document.createElement("div");
    scroll.className = "scroll";
    const mail = document.createElement("div");
    mail.className = "mail";
    mail.append(template.content);
    scroll.append(mail);
    root.replaceChildren(base, scroll);

    const refit = () => fit(scroll, mail);
    refit();
    // Width only. The fit changes the height, and answering that would loop.
    let lastWidth = scroll.clientWidth;
    const observer = new ResizeObserver(() => {
      if (scroll.clientWidth === lastWidth) return;
      lastWidth = scroll.clientWidth;
      refit();
    });
    observer.observe(el);
    // `load` does not bubble, but it can be captured.
    mail.addEventListener("load", refit, true);
    mail.addEventListener("toggle", refit, true);

    let cancelled = false;
    const urls: string[] = [];
    for (const [id, targets] of waiting) {
      const att = attachments.find((a) => a.content_id === id);
      if (!att) continue;
      api
        .get(`/mail/attachments/${att.id}/download`, { responseType: "blob" })
        .then(({ data }) => {
          if (cancelled) return;
          const url = URL.createObjectURL(data);
          urls.push(url);
          targets.forEach((t) => t.el.setAttribute(t.attr, url));
        })
        // The picture stays missing. The mail around it is what matters.
        .catch(() => {});
    }

    return () => {
      cancelled = true;
      observer.disconnect();
      mail.removeEventListener("load", refit, true);
      mail.removeEventListener("toggle", refit, true);
      urls.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [html, attachments, fold]);

  return <div ref={host} className={className} data-mail-body />;
}
