import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

// Real Markdown rendering for CRM notes (decision 2026-07-10, Optimierungsrunde
// CRM — the notes feed the later AI integration, so structure must survive).
// No @tailwindcss/typography plugin in the project, so map elements manually.
//
// ⚠️ THIS COMPONENT RENDERS FIVE SCREENS, not just the stream:
//   collaboration/ChannelStream · collaboration/ResourcePanel ·
//   knowledge/KbFilePreview · contact/SuggestionInbox · contact/HistorySection
// Every element the map does not cover renders unstyled on all five, which is
// why `remark-gfm` (Session RS, B.2) arrives together with the table, del,
// task-list and footnote entries below — it brings all of those in, not only
// the autolinks it was added for.
//
// SANITISING IS UNCHANGED, and that was checked rather than assumed: this
// component never renders raw HTML, because `rehype-raw` is not installed, and
// remark-gfm adds no HTML capability. dompurify lives exclusively in the mail
// path (components/mail/sanitize.ts). **Do not install `rehype-raw`** — it is
// the single change that would turn this into an XSS surface.
/** Prefix used for resolved [[wikilinks]] (Session 19).
 *
 *  They cannot be a custom URL scheme: react-markdown sanitises hrefs and drops
 *  anything that is not http/https/mailto/tel or relative. A hash link survives
 *  that, and `onWikilink` turns it into a button so it never opens a tab. */
export const WIKILINK_HREF_PREFIX = "#kb-";

export default function Markdown({
  children,
  onWikilink,
}: {
  children: string;
  /** Called with the KB path when a resolved [[wikilink]] is clicked. */
  onWikilink?: (path: string) => void;
}) {
  return (
    <ReactMarkdown
      // Autolinks are what this was added for (a bare URL in a stream message
      // was plain text). Tables, strikethrough, task lists and footnotes come
      // with it whether or not anyone asked, hence the extra map entries.
      remarkPlugins={[remarkGfm]}
      components={{
        p: (props) => <p className="text-gray-800 mb-1.5 last:mb-0" {...props} />,
        a: ({ href, children: linkChildren, ...props }) => {
          if (onWikilink && href?.startsWith(WIKILINK_HREF_PREFIX)) {
            const path = decodeURIComponent(href.slice(WIKILINK_HREF_PREFIX.length));
            return (
              <button
                type="button"
                onClick={() => onWikilink(path)}
                title={path}
                className="text-accent-600 underline hover:text-accent-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500 rounded"
              >
                {linkChildren}
              </button>
            );
          }
          // A hash link is IN-PAGE navigation, and since remark-gfm arrived
          // this component emits two of them per footnote
          // (`#user-content-fn-1` ↔ `#user-content-fnref-1`). Sending those to
          // a new tab opened a second copy of the same screen instead of
          // jumping to the note — found by rendering the component with a
          // footnote in it (Session RS, B.2).
          const inPage = href?.startsWith("#") ?? false;
          return (
            <a
              href={href}
              className="text-accent-600 underline hover:text-accent-900"
              target={inPage ? undefined : "_blank"}
              rel={inPage ? undefined : "noopener noreferrer"}
              {...props}
            >
              {linkChildren}
            </a>
          );
        },
        ul: (props) => <ul className="list-disc pl-5 mb-1.5 space-y-0.5" {...props} />,
        ol: (props) => <ol className="list-decimal pl-5 mb-1.5 space-y-0.5" {...props} />,
        li: (props) => <li className="text-gray-800" {...props} />,
        h1: (props) => <p className="font-semibold text-gray-900 mb-1" {...props} />,
        h2: (props) => <p className="font-semibold text-gray-900 mb-1" {...props} />,
        h3: (props) => <p className="font-semibold text-gray-900 mb-1" {...props} />,
        strong: (props) => <strong className="font-semibold text-gray-900" {...props} />,
        // No size class: inline code inherits the surrounding size, so it can
        // never fall under the 12px floor. An arbitrary 0.85em size did exactly
        // that inside 14px body copy (11.9px) and was the last one left in the
        // tree after 14-A.
        code: (props) => (
          <code className="bg-gray-100 rounded px-1 py-0.5 font-mono" {...props} />
        ),
        // Space-aligned columns (common in OCR'd invoices) parse as code blocks —
        // wrap them instead of forcing a horizontal scrollbar on the container.
        pre: (props) => (
          <pre className="bg-gray-50 rounded p-2 text-xs font-mono whitespace-pre-wrap break-words mb-1.5" {...props} />
        ),
        blockquote: (props) => (
          <blockquote className="border-l-2 border-gray-300 pl-2 text-gray-500 italic mb-1.5" {...props} />
        ),

        // ── What remark-gfm brings in (Session RS) ──────────────────────
        //
        // The table scrolls INSIDE its own box rather than widening the
        // container: a pasted price table is exactly the kind of content that
        // otherwise makes a whole screen scroll sideways, and three of the five
        // consumers are narrow columns.
        table: (props) => (
          <div className="overflow-x-auto mb-1.5">
            <table className="w-full text-sm border-collapse" {...props} />
          </div>
        ),
        thead: (props) => <thead className="border-b border-border" {...props} />,
        tbody: (props) => <tbody className="divide-y divide-border" {...props} />,
        tr: (props) => <tr {...props} />,
        th: (props) => (
          <th className="text-left font-semibold text-gray-900 px-2 py-1 align-top" {...props} />
        ),
        td: (props) => <td className="text-gray-800 px-2 py-1 align-top" {...props} />,
        del: (props) => <del className="text-gray-500 line-through" {...props} />,
        // Task lists. GFM renders the box as a DISABLED checkbox inside the
        // <li>, so it is the one <input> this component can produce — it is not
        // interactive and must not look like it is.
        input: ({ type, ...props }) =>
          type === "checkbox" ? (
            <input
              type="checkbox"
              disabled
              readOnly
              className="mr-1.5 align-middle accent-accent-500 cursor-default"
              {...props}
            />
          ) : null,
        // Footnotes: the marker in the text, and the section GFM appends at the
        // end. Without these the section rendered as an unstyled heading plus a
        // bare ordered list on all five screens.
        sup: (props) => <sup className="text-xs text-accent-600" {...props} />,
        section: ({ className, ...props }) =>
          className?.includes("footnotes") ? (
            <section
              className="mt-2 pt-2 border-t border-border text-xs text-gray-500"
              {...props}
            />
          ) : (
            <section className={className} {...props} />
          ),
      }}
    >
      {children}
    </ReactMarkdown>
  );
}
