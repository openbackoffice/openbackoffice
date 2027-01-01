import { useState, type RefObject } from "react";
import { insertBlock, insertInline, markdownLink, youtubeId, youtubeMarker } from "@/lib/textInsert";
import { Badge, Button, Field, Input, Segmented, Textarea, ROW_LEAD, cx } from "@/components/ui";

export type Lang = "en" | "de";

const LABEL: Record<Lang, string> = { en: "English", de: "German" };

/** The article text in two languages (BLOG-STREAMLINE, scope sync 2026-11-19).
 *
 *  Two equal tabs instead of "Text" (English, implicitly) plus a German field
 *  hidden in the website panel. the operator writes in either; the tab he wrote
 *  first is the ORIGINAL, the other is filled by Translate. Item 292 showed
 *  why the roles have to be visible: German went into "Text", which the
 *  system treated as the English source. The save now moves such a text to
 *  the right tab by itself, and this screen says which tab is which.
 *
 *  Links: a bare address becomes a link on the site by itself; "Link" puts a
 *  `[text](address)` at the cursor for a link with words. External links open
 *  in a new tab on the site (tenant B-site build.py, external_links).
 */
export default function ArticleTextEditor({
  active,
  onActive,
  sourceLang,
  titles,
  bodies,
  onTitle,
  onBody,
  textRef,
  locked,
  onTranslate,
  translating = false,
}: {
  active: Lang;
  onActive: (lang: Lang) => void;
  sourceLang: Lang;
  titles: Record<Lang, string>;
  bodies: Record<Lang, string>;
  onTitle: (lang: Lang, value: string) => void;
  onBody: (lang: Lang, value: string) => void;
  /** The active tab's textarea, so pictures can be inserted at the cursor. */
  textRef: RefObject<HTMLTextAreaElement>;
  locked: boolean;
  /** Fill the empty tab from the original (the same call as "Translate" in
   *  the website panel). Absent: no button. */
  onTranslate?: () => void;
  translating?: boolean;
}) {
  const [linkOpen, setLinkOpen] = useState(false);
  const [linkText, setLinkText] = useState("");
  const [linkUrl, setLinkUrl] = useState("");
  const link = markdownLink(linkText, linkUrl);
  const [videoOpen, setVideoOpen] = useState(false);
  const [videoUrl, setVideoUrl] = useState("");
  const video = youtubeId(videoUrl);

  /** A YouTube video as a click-to-load player on the site (`[youtube:ID]`,
   *  its own line). A plain YouTube link stays a link: the author decides
   *  which of the two a reader gets. */
  function insertVideo() {
    if (!video) return;
    const el = textRef.current;
    const text = bodies[active];
    const out = insertBlock(text, el ? el.selectionStart : text.length, youtubeMarker(video));
    onBody(active, out.text);
    setVideoOpen(false);
    setVideoUrl("");
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(out.cursor, out.cursor);
    });
  }

  function openLink() {
    const el = textRef.current;
    // A selection becomes the link's words.
    if (el && el.selectionEnd > el.selectionStart) {
      setLinkText(bodies[active].slice(el.selectionStart, el.selectionEnd));
    }
    setLinkOpen(true);
  }

  function insertLink() {
    if (!link) return;
    const el = textRef.current;
    const text = bodies[active];
    const start = el ? el.selectionStart : text.length;
    const end = el ? el.selectionEnd : text.length;
    const out = insertInline(text, start, end, link);
    onBody(active, out.text);
    setLinkOpen(false);
    setLinkText("");
    setLinkUrl("");
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(out.cursor, out.cursor);
    });
  }

  const other: Lang = sourceLang === "en" ? "de" : "en";
  const role = (lang: Lang) =>
    bodies[lang].trim() || titles[lang].trim()
      ? lang === sourceLang
        ? "Original"
        : "Translation"
      : null;
  /** The open tab is the empty translation of a written original: offer the
   *  translation right here. Run-through: "Empty, Translate fills it" pointed
   *  at a button two cards further down, and the translated text then did
   *  not appear in this tab at all (fixed in ComposePage, serverSync). */
  const emptyTranslation = active === other && !bodies[other].trim() && Boolean(bodies[sourceLang].trim());

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented<Lang>
          value={active}
          onChange={onActive}
          ariaLabel="Article language"
          options={(["en", "de"] as Lang[]).map((lang) => ({
            value: lang,
            label: LABEL[lang],
          }))}
        />
        {role(active) && (
          <Badge tone={role(active) === "Original" ? "accent" : "neutral"}>{role(active)}</Badge>
        )}
      </div>

      {emptyTranslation && !locked && (
        <div className="flex flex-wrap items-center gap-2 rounded border border-border bg-card-raised p-2">
          <p className={cx(ROW_LEAD, "text-sm text-gray-500")}>
            The {LABEL[active]} version is empty. It is translated from the {LABEL[sourceLang]} original.
          </p>
          {onTranslate && (
            <Button size="sm" onClick={onTranslate} disabled={translating}>
              {translating ? "Translating…" : `Translate from ${LABEL[sourceLang]}`}
            </Button>
          )}
        </div>
      )}

      <Field label={`Title (${LABEL[active]})`} htmlFor={`compose-title-${active}`}>
        <Input
          id={`compose-title-${active}`}
          value={titles[active]}
          onChange={(e) => onTitle(active, e.target.value)}
          disabled={locked}
        />
      </Field>

      <Field
        label={`Text (${LABEL[active]})`}
        htmlFor={`compose-body-${active}`}
        hint="Write in either language. Addresses like https://… become links by themselves."
      >
        <Textarea
          id={`compose-body-${active}`}
          ref={textRef}
          value={bodies[active]}
          onChange={(e) => onBody(active, e.target.value)}
          rows={16}
          placeholder={
            active === sourceLang || !bodies[sourceLang].trim()
              ? "Write the article here, or press Write to draft it from the notes."
              : "Translate fills this from the other tab. You can correct it here."
          }
          disabled={locked}
        />
      </Field>

      {!locked && (
        <div className="space-y-2">
          {linkOpen ? (
            <div className="flex flex-wrap items-end gap-2 rounded border border-border bg-card-raised p-2">
              <Field label="Link text" htmlFor="compose-link-text" className="w-48">
                <Input
                  id="compose-link-text"
                  value={linkText}
                  onChange={(e) => setLinkText(e.target.value)}
                  placeholder="our reels"
                />
              </Field>
              <Field label="Address" htmlFor="compose-link-url" className="min-w-56 flex-1">
                <Input
                  id="compose-link-url"
                  value={linkUrl}
                  onChange={(e) => setLinkUrl(e.target.value)}
                  placeholder="https://www.instagram.com/…"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      insertLink();
                    }
                  }}
                />
              </Field>
              <Button size="sm" onClick={insertLink} disabled={!link}>
                Insert link
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setLinkOpen(false)}>
                Cancel
              </Button>
            </div>
          ) : videoOpen ? (
            <div className="flex flex-wrap items-end gap-2 rounded border border-border bg-card-raised p-2">
              <Field
                label="YouTube link"
                htmlFor="compose-video-url"
                className="min-w-56 flex-1"
                hint={
                  videoUrl.trim() && !video
                    ? "Not a YouTube video link (a channel page is not a video)."
                    : "Shows on the site as a player that loads on click. Insert it before translating, so both languages get it."
                }
              >
                <Input
                  id="compose-video-url"
                  value={videoUrl}
                  onChange={(e) => setVideoUrl(e.target.value)}
                  placeholder="https://www.youtube.com/watch?v=… or youtu.be/…"
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      insertVideo();
                    }
                  }}
                />
              </Field>
              <Button size="sm" onClick={insertVideo} disabled={!video}>
                Insert video
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setVideoOpen(false)}>
                Cancel
              </Button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="secondary" size="sm" onClick={openLink}>
                Link
              </Button>
              <Button variant="secondary" size="sm" onClick={() => setVideoOpen(true)}>
                Video
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
